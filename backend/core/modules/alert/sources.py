"""上游接入来源（alert_source）管理服务（M4-56）。

用途：登记「谁会把告警/数据推给我们」——上游系统、监控平台、探针等。
每个来源一条 Bearer Token，上游调用 `POST /api/v1/ingest/alerts` 时必须携带，
服务端用 `AlertService.authenticate_source` 明文比对（M0 口径）。

与「数据源」的区别：
- 数据源：平台**主动出去取**（连数据库、调 HTTP 接口）；
- 接入来源：外部**主动推进来**（Webhook / 推送），这里只管身份与限额。
"""

from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import select, text

from backend.core.modules.alert.models import AlertSource
from backend.core.modules.audit.service import AuditRecorder
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

SOURCE_TYPES = ("WEBHOOK", "POLLING", "PROBE", "MONITOR_ADAPTER")
SOURCE_STATUSES = ("ACTIVE", "DISABLED")


def _mask(token: str | None) -> str:
    if not token:
        return ""
    if len(token) <= 8:
        return "*" * len(token)
    return f"{token[:4]}…{token[-4:]}"


def _new_token() -> str:
    # 长度 ≤128，满足 alert_source.source_token 列宽
    return f"als_{secrets.token_urlsafe(24)}"


class AlertSourceService:
    """alert_source 的增删改查与令牌轮换。"""

    def list_sources(self, session: Any) -> list[dict]:
        rows = session.execute(text(
            "SELECT s.source_id, s.public_id, s.code, s.name, s.source_type, s.status, "
            "       s.rate_limit_per_min, s.revision, s.source_token, "
            "       s.created_at, s.updated_at, "
            "       (SELECT max(r.received_at) FROM public.alert_receive_log r "
            "         WHERE r.source_id = s.source_id) AS last_receive_at, "
            "       (SELECT count(*) FROM public.alert_receive_log r "
            "         WHERE r.source_id = s.source_id "
            "           AND r.received_at > now() - interval '24 hours') AS received_24h, "
            "       (SELECT count(*) FROM public.alert_episode e "
            "         WHERE e.source_id = s.source_id AND e.status = 'OPEN') AS open_episodes "
            "  FROM public.alert_source s ORDER BY s.source_id"
        )).mappings().all()
        return [self._view(dict(r)) for r in rows]

    def get_source(self, session: Any, source_id: int) -> dict:
        row = session.execute(text(
            "SELECT source_id, public_id, code, name, source_type, status, "
            "       rate_limit_per_min, revision, source_token, created_at, updated_at "
            "  FROM public.alert_source WHERE source_id = :id"
        ), {"id": source_id}).mappings().first()
        if row is None:
            raise ApiError("COMMON-0404", message="接入来源不存在")
        return self._view(dict(row))

    def create_source(self, session: Any, *, code: str, name: str, source_type: str,
                      rate_limit_per_min: int = 1000, operator: str = "api") -> dict:
        code = (code or "").strip()
        name = (name or "").strip()
        if not code or not name:
            raise ApiError("COMMON-0422", message="来源编码与名称必填")
        if source_type not in SOURCE_TYPES:
            raise ApiError("COMMON-0422", message=f"来源类型只能是 {'/'.join(SOURCE_TYPES)}")
        exists = session.execute(
            select(AlertSource.source_id).where(AlertSource.code == code)
        ).scalar_one_or_none()
        if exists is not None:
            raise ApiError("COMMON-0409", message=f"来源编码 {code} 已存在")
        token = _new_token()
        src = AlertSource(
            public_id=new_public_id(),
            code=code,
            name=name,
            source_type=source_type,
            auth_type="CREDENTIAL",
            source_token=token,
            status="ACTIVE",
            rate_limit_per_min=max(1, int(rate_limit_per_min)),
            created_by=operator,
            updated_by=operator,
        )
        session.add(src)
        session.flush()
        AuditRecorder.record(
            session, event_code="ALERT_SOURCE_CREATE",
            object_type="alert_source", object_id=str(src.source_id),
            detail={"code": code, "name": name, "source_type": source_type},
            created_by=operator,
        )
        view = self._view({
            "source_id": src.source_id, "public_id": src.public_id, "code": src.code,
            "name": src.name, "source_type": src.source_type, "status": src.status,
            "rate_limit_per_min": src.rate_limit_per_min, "revision": src.revision,
            "source_token": token, "created_at": src.created_at, "updated_at": src.updated_at,
        })
        view["token"] = token  # 仅创建时明文返回一次
        return view

    def update_source(self, session: Any, source_id: int, *, expected_revision: int,
                      patch: dict, operator: str = "api") -> dict:
        src = session.get(AlertSource, source_id)
        if src is None:
            raise ApiError("COMMON-0404", message="接入来源不存在")
        if int(src.revision) != int(expected_revision):
            raise ApiError("COMMON-0409", message="他人已更新，请刷新后重试")
        if "name" in patch and patch["name"]:
            src.name = str(patch["name"]).strip()[:128]
        if "status" in patch:
            status = str(patch["status"]).upper()
            if status not in SOURCE_STATUSES:
                raise ApiError("COMMON-0422", message=f"状态只能是 {'/'.join(SOURCE_STATUSES)}")
            src.status = status
        if "rate_limit_per_min" in patch:
            src.rate_limit_per_min = max(1, int(patch["rate_limit_per_min"]))
        src.revision = int(src.revision) + 1
        src.updated_at = utcnow()
        src.updated_by = operator
        session.flush()
        AuditRecorder.record(
            session, event_code="ALERT_SOURCE_UPDATE",
            object_type="alert_source", object_id=str(source_id),
            detail={k: v for k, v in patch.items()}, created_by=operator,
        )
        return self.get_source(session, source_id)

    def rotate_token(self, session: Any, source_id: int, *, operator: str = "api") -> dict:
        src = session.get(AlertSource, source_id)
        if src is None:
            raise ApiError("COMMON-0404", message="接入来源不存在")
        token = _new_token()
        src.source_token = token
        src.revision = int(src.revision) + 1
        src.updated_at = utcnow()
        src.updated_by = operator
        session.flush()
        AuditRecorder.record(
            session, event_code="ALERT_SOURCE_ROTATE_TOKEN",
            object_type="alert_source", object_id=str(source_id),
            detail={"code": src.code}, created_by=operator,
        )
        view = self.get_source(session, source_id)
        view["token"] = token
        return view

    def delete_source(self, session: Any, source_id: int, *, operator: str = "api") -> None:
        src = session.get(AlertSource, source_id)
        if src is None:
            raise ApiError("COMMON-0404", message="接入来源不存在")
        episodes = session.execute(text(
            "SELECT count(*) FROM public.alert_episode WHERE source_id = :id"
        ), {"id": source_id}).scalar() or 0
        if int(episodes) > 0:
            raise ApiError(
                "COMMON-0409",
                message="该来源已有事件记录，请先停用；删除只用于登记错误的来源",
            )
        session.delete(src)
        session.flush()
        AuditRecorder.record(
            session, event_code="ALERT_SOURCE_DELETE",
            object_type="alert_source", object_id=str(source_id),
            detail={"code": src.code, "name": src.name}, created_by=operator,
        )

    @staticmethod
    def _view(row: dict) -> dict:
        return {
            "source_id": row.get("source_id"),
            "public_id": row.get("public_id"),
            "code": row.get("code"),
            "name": row.get("name"),
            "source_type": row.get("source_type"),
            "status": row.get("status"),
            "rate_limit_per_min": row.get("rate_limit_per_min"),
            "revision": row.get("revision"),
            "token_masked": _mask(row.get("source_token")),
            "last_receive_at": row.get("last_receive_at"),
            "received_24h": int(row.get("received_24h") or 0),
            "open_episodes": int(row.get("open_episodes") or 0),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "ingest_path": "/api/v1/ingest/alerts",
        }
