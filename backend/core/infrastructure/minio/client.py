"""MinIO 对象存储客户端（02 §6.3 大对象存储；bucket ops-artifacts）。

出站说明：MinIO 为平台内网存储（OPS_MINIO_* 配置的内网直连端点），经 minio SDK
本地/内网调用，不经 EgressGuard（EgressGuard 管控平台主动外呼外部系统的出站，
内网对象存储写不在其管控面；egress_purpose 白名单无需登记）。所有调用带超时，
失败上抛由调用方决定降级（编排器：>8KB 大对象写失败 → 回退内联 + unavailable 登记不适用，
直接抛出置 FAILED）。
"""

from __future__ import annotations

import io
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_BLOB_LIMIT = 8 * 1024  # 超过 8KB 内联阈值 → 存 MinIO（任务卡 DG-03）


def _minio_config() -> tuple[str, str, str, str]:
    """读 MinIO 连接配置（env 直读，兼容 get_settings 已被 lru_cache 固化的场景）。"""
    from backend.settings import get_settings

    cfg = get_settings()
    endpoint = os.environ.get("OPS_MINIO_ENDPOINT") or cfg.minio_endpoint or ""
    access = os.environ.get("OPS_MINIO_ACCESS_KEY") or cfg.minio_access_key or ""
    secret = os.environ.get("OPS_MINIO_SECRET_KEY") or cfg.minio_secret_key or ""
    bucket = os.environ.get("OPS_MINIO_BUCKET") or cfg.minio_bucket or "ops-artifacts"
    return endpoint, access, secret, bucket


class ArtifactStore:
    """MinIO 薄封装（put/get/exists；bucket 不存在自动创建）。

    bucket 缺省取 `OPS_MINIO_BUCKET`（默认 ops-artifacts）；知识库原件传
    `ORIGINALS_BUCKET`（ops-originals）与运行大对象隔离。
    """

    def __init__(self, bucket: str | None = None) -> None:
        endpoint, access, secret, self.bucket = _minio_config()
        self.bucket = bucket or self.bucket
        if not endpoint:
            raise RuntimeError("OPS_MINIO_ENDPOINT 未配置，无法写入对象存储")
        from minio import Minio

        if not endpoint.startswith(("http://", "https://")):
            endpoint = f"http://{endpoint}"
        secure = endpoint.startswith("https://")
        host = endpoint.split("://", 1)[1]
        self._client: Any = Minio(host, access_key=access, secret_key=secret,
                                  secure=secure)

    def ensure_bucket(self) -> None:
        if not self._client.bucket_exists(self.bucket):
            self._client.make_bucket(self.bucket)

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/json") -> str:
        self.ensure_bucket()
        self._client.put_object(self.bucket, key, io.BytesIO(data), len(data),
                                content_type=content_type)
        return key

    def get_bytes(self, key: str) -> bytes:
        resp = self._client.get_object(self.bucket, key)
        try:
            return resp.read()
        finally:
            resp.close()
            resp.release_conn()

    def exists(self, key: str) -> bool:
        from minio.error import S3Error

        try:
            self._client.stat_object(self.bucket, key)
            return True
        except S3Error:
            return False

    def remove_object(self, key: str) -> None:
        """尽力删除对象（失败仅告警，不掩盖主流程异常）。"""
        try:
            self._client.remove_object(self.bucket, key)
        except Exception:  # noqa: BLE001
            logger.warning("remove artifact object failed key=%s", key, exc_info=True)

    def remove_object_strict(self, key: str) -> None:
        """严格删除对象：失败上抛，供到期清理任务决定是否保留 DB 记录重试。"""
        self._client.remove_object(self.bucket, key)

    def presigned_get_url(self, key: str, expires_seconds: int = 300) -> str:
        """生成短时临时下载签名 URL（不公开 bucket；仅持签名可读）。"""
        from datetime import timedelta

        ttl = max(30, min(int(expires_seconds), 3600))
        return str(self._client.presigned_get_object(
            self.bucket, key, expires=timedelta(seconds=ttl)))


def blob_key_for(run_public_id: str, seq: str) -> str:
    """不可变对象键（02 §6.3）：{analysis_run_public_id}/{seq}。"""
    return f"analysis-run/{run_public_id}/{seq}"


ORIGINALS_BUCKET = "ops-originals"   # 知识库原件桶（06 §8.2）


def read_original(key: str) -> bytes:
    """读知识库原件：优先原件桶，兼容早期误落在默认桶的历史对象。"""
    try:
        return ArtifactStore(ORIGINALS_BUCKET).get_bytes(key)
    except Exception:  # noqa: BLE001 —— 老对象在默认桶，再试一次
        return ArtifactStore().get_bytes(key)
