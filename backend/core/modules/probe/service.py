"""business/probe：探针接入与状态机 Service（M1-AL-06/07；03 §10、04 §10、07 §2.5）。

- 注册（AL-06）：管理员登记待注册探针签发一次性 register_token（可空激活键，
  未消费非 NULL）→ 探针携凭证注册 → 原子消费（UPDATE ... WHERE consumed_at IS NULL
  AND revoked_at IS NULL，0 行 → PROBE-1002）→ 下发 identity_secret（AES-256-GCM
  密文落库，复用 identity credential cipher 机制）→ PENDING_REGISTER→ACTIVE。
- 心跳：探针身份（identity_secret Bearer）校验；时钟偏差 > clock_skew_s（默认
  120s）→ 423 PROBE-1003 提示校时；更新 last_heartbeat_at、dropped_count 累计、
  连续 miss 清零；OFFLINE 迟滞恢复：连续 2 个正常心跳才转 ACTIVE（04 §10）。
- 上报/补传：逐条 (probe_id, seq) 去重（SAVEPOINT 撞键 → DUPLICATE，06 §1.1 R2）；
  ALERT/RECOVERY 经 AlertService 公开接口转标准告警（source=probe:{public_id}，
  进程内调用不走 HTTP，03 §10.3）；backfill 按 seq 升序校验（PROBE-1005），
  per-item verdict FIRST/DUPLICATE（与 probe/ywprobe/client.py verdicts 对齐）。
- 状态机（AL-07）：beat probe.offline_scan —— ACTIVE 连续 3 个 report_period_s
  无心跳 → OFFLINE（offline_since）；EXPIRED→PENDING_REGISTER（管理员重签）；
  ACTIVE/OFFLINE→REVOKED（吊销，凭证同事务置 revoked_at）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from backend.core.modules.asset.service import AssetService
from backend.core.modules.audit.service import record, record_standalone
from backend.core.modules.identity.service import IdentityService, decrypt_secret, encrypt_secret
from backend.core.modules.probe.models import (
    Probe,
    ProbeCredential,
    ProbeReport,
    ProbeUpgradeHistory,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import current_session, transactional

logger = logging.getLogger(__name__)

# 04 §10 状态枚举
ST_PENDING = "PENDING_REGISTER"
ST_ACTIVE = "ACTIVE"
ST_OFFLINE = "OFFLINE"
ST_UPGRADING = "UPGRADING"
ST_EXPIRED = "EXPIRED"
ST_REVOKED = "REVOKED"

# 上报种类（06 §11.3）
KIND_METRIC = "METRIC"
KIND_ALERT = "ALERT"
KIND_RECOVERY = "RECOVERY"
KIND_HEARTBEAT = "HEARTBEAT"

VERDICT_FIRST = "FIRST"
VERDICT_DUPLICATE = "DUPLICATE"

# 04 §10 守卫参数
OFFLINE_MISSED_PERIODS = 3      # 连续 3 个报告周期无心跳 → OFFLINE
RECOVER_OK_PERIODS = 2          # OFFLINE 恢复需连续 2 个正常心跳
REGISTER_TOKEN_TTL_S = 86400    # 一次性注册凭证默认有效期（24h）
REGISTER_TOKEN_TTL_MIN_S = 300      # 一次性凭证最短 5 分钟
REGISTER_TOKEN_TTL_MAX_S = 2592000  # 一次性凭证最长 30 天
INTERVAL_MIN_S = 10             # 采集/心跳周期下限（准实时）
INTERVAL_MAX_S = 3600           # 采集/心跳周期上限（1 小时）

# 审计事件码
EVT_PROBE_CREATED = "probe_register_token_issue"
EVT_PROBE_REGISTERED = "probe_registered"
EVT_PROBE_RESIGN = "probe_register_token_resign"
EVT_PROBE_REVOKED = "probe_revoked"
EVT_PROBE_OFFLINE = "probe_offline"
EVT_PROBE_RECOVERED = "probe_recovered"
EVT_PROBE_EXPIRED = "probe_credential_expired"
EVT_PROBE_UPGRADE_STARTED = "probe_upgrade_started"
EVT_PROBE_UPGRADE_FINISHED = "probe_upgrade_finished"
EVT_PROBE_DELETED = "probe_deleted"
EVT_PROBE_CONFIG_UPDATED = "probe_config_updated"

# M4-24：心跳快照白名单（探针端 collector.collect_snapshot 的子集；未知字段一律丢弃）
SNAPSHOT_TEXT_KEYS = ("host", "disk_path", "environment")
SNAPSHOT_NUMERIC_KEYS = (
    "cpu_percent", "mem_percent", "disk_percent", "disk_inode_percent", "load_1m",
    "net_sent_bytes", "net_recv_bytes", "net_err_total", "net_drop_total",
)
MAX_SNAPSHOT_PROCESSES = 50
MAX_REPORT_PAGE_SIZE = 200

UPGRADE_ACTIONS = ("UPGRADE", "ROLLBACK")
UPGRADE_RESULTS = ("SUCCEEDED", "FAILED_ROLLBACK")
UPGRADE_PENDING = "PENDING"
PROBE_ARCHES = ("x86_64", "aarch64")

# SSH 部署凭据（加密存 credential 表）：吊销时自动卸载、重装时复用，ref 由探针 ID 派生
DEPLOY_CRED_PREFIX = "probe-deploy:"


def _deploy_ref(probe_id: int) -> str:
    return f"{DEPLOY_CRED_PREFIX}{int(probe_id)}"


class _AlertSourceView:
    """AlertService.receive_batch 所需的最小来源视图（探针进程内通道，无背压约束）。"""

    def __init__(self, source_id: int, code: str) -> None:
        self.source_id = source_id
        self.code = code
        self.bp_batch_max = 500
        self.rate_limit_per_min = 10000


def _current() -> Any:
    session = current_session()
    if session is None:
        raise RuntimeError("ProbeService 需在 @transactional 上下文中调用")
    return session


def _clamp_interval(value: Any, field: str) -> int:
    """采集/心跳周期校验并取整（10s ~ 1h，防止把探针逼成忙轮询）。"""
    try:
        val = int(value)
    except (TypeError, ValueError):
        raise ApiError("COMMON-0422", details={"field": field, "reason": "not_int"}) from None
    if val < INTERVAL_MIN_S or val > INTERVAL_MAX_S:
        raise ApiError("COMMON-0422", details={
            "field": field, "min": INTERVAL_MIN_S, "max": INTERVAL_MAX_S})
    return val


def _clamp_token_ttl(value: Any) -> int:
    """一次性注册凭证有效期（5 分钟 ~ 30 天，缺省 24 小时）。"""
    if value is None:
        return REGISTER_TOKEN_TTL_S
    try:
        val = int(value)
    except (TypeError, ValueError):
        raise ApiError("COMMON-0422", details={
            "field": "token_ttl_s", "reason": "not_int"}) from None
    if val < REGISTER_TOKEN_TTL_MIN_S or val > REGISTER_TOKEN_TTL_MAX_S:
        raise ApiError("COMMON-0422", details={
            "field": "token_ttl_s",
            "min": REGISTER_TOKEN_TTL_MIN_S, "max": REGISTER_TOKEN_TTL_MAX_S})
    return val


def _parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _clean_snapshot(raw: Any) -> dict | None:
    """心跳/上报里的采集快照 → 白名单字段（防止任意大 JSON 落库；未知字段丢弃）。"""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key in SNAPSHOT_TEXT_KEYS:
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()[:128]
    for key in SNAPSHOT_NUMERIC_KEYS:
        val = raw.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out[key] = val
    processes = raw.get("process_alive")
    if isinstance(processes, dict):
        cleaned = {
            str(name)[:64]: bool(alive)
            for name, alive in list(processes.items())[:MAX_SNAPSHOT_PROCESSES]
        }
        if cleaned:
            out["process_alive"] = cleaned
    return out or None


class ProbeService:
    """探针登记/注册/心跳/上报/补传/吊销/离线扫描（Router 只做校验 + 本 Service）。"""

    # ------------------------------------------------------------------ 管理端

    @transactional()
    def create_probe(
        self, name: str, *, host_ip: str | None = None,
        report_period_s: int = 60, heartbeat_period_s: int = 30,
        collect_items: dict | None = None,
        install_dir: str | None = None, collect_dir: str | None = None,
        arch: str | None = None, token_ttl_s: int | None = None,
        operator: str = "system",
    ) -> dict:
        """登记待注册探针并签发一次性 register_token（07 §2.5 管理端）。

        token_ttl_s 可选：一次性注册凭证有效期（秒），缺省 24 小时。
        """
        session = _current()
        now = utcnow()
        if arch is not None:
            arch = arch.strip().lower()
            if arch not in PROBE_ARCHES:
                raise ApiError("COMMON-0422", details={
                    "field": "arch", "allowed": list(PROBE_ARCHES)})
        probe = Probe(
            public_id=new_public_id(),
            name=name[:128],
            host_ip=host_ip,
            arch=arch,
            install_dir=install_dir,
            collect_dir=collect_dir,
            collect_items_json=collect_items,
            report_period_s=_clamp_interval(report_period_s, "report_period_s"),
            heartbeat_period_s=_clamp_interval(heartbeat_period_s, "heartbeat_period_s"),
            status=ST_PENDING,
            created_by=operator,
            updated_by=operator,
        )
        session.add(probe)
        session.flush()
        token = self._issue_register_token(session, probe, now, operator, ttl_s=token_ttl_s)
        return {
            "probe_id": int(probe.probe_id),
            "public_id": probe.public_id,
            "status": probe.status,
            "register_token": token,
            "expires_at": probe_credential_row(session, int(probe.probe_id)).expires_at,
        }

    # ------------------------------------------------------ 批量部署（M4-01）

    def batch_install(self, items: list[dict], operator: str = "system") -> dict:
        """批量登记探针并签发一次性凭证；逐项独立事务，单项失败不阻断其它项。

        返回每项的注册令牌与安装命令（安装脚本 + `ywprobe --register`）。
        远程执行仍由运维经受控通道完成；本方法只做平台侧编排与留痕。
        """
        results: list[dict] = []
        for index, item in enumerate(items):
            try:
                created = self.create_probe(
                    str(item.get("name") or "")[:128],
                    host_ip=item.get("host_ip"),
                    report_period_s=int(item.get("report_period_s") or 60),
                    heartbeat_period_s=int(item.get("heartbeat_period_s") or 30),
                    collect_items=item.get("collect_items"),
                    install_dir=item.get("install_dir"),
                    collect_dir=item.get("collect_dir"),
                    arch=item.get("arch"),
                    token_ttl_s=item.get("token_ttl_s"),
                    operator=operator,
                )
                created["ok"] = True
                created["install_command"] = self._install_command(
                    created["register_token"], item.get("arch"))
            except ApiError as exc:
                results.append({
                    "ok": False, "index": index, "name": item.get("name"),
                    "error": {"code": exc.code, "message": exc.message,
                              "details": exc.details},
                })
            else:
                results.append(created)
        created_n = sum(1 for r in results if r.get("ok"))
        return {"requested": len(items), "created": created_n,
                "failed": len(items) - created_n, "results": results}

    @staticmethod
    def _install_command(token: str, arch: str | None) -> str:
        """生成单机安装命令（非 root 安装 + 专用用户注册）。"""
        import shlex

        target = f"ywprobe-{arch}" if arch else "ywprobe-$(uname -m)"
        return (
            f"bash packaging/install.sh --binary ../dist/{target} && "
            f"printf '%s\\n' {shlex.quote(token)} | "
            "sudo -u ywprobe ywprobe --register"
        )

    # ---------------------------------------------------- 升级/回滚（M4-01）

    @transactional()
    def start_upgrade(
        self, probe_id: int, *, to_version: str, action: str = "UPGRADE",
        approval_id: int | None = None, artifact_url: str | None = None,
        sha256: str | None = None, operator: str = "system",
    ) -> dict:
        """下发升级/回滚（ACTIVE→UPGRADING），返回待回调历史行。

        两阶段：本方法只记录 PENDING；探针执行后经 `complete_upgrade` 回调
        SUCCEEDED / FAILED_ROLLBACK，状态回到 ACTIVE（04 §10）。
        """
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        action = (action or "UPGRADE").upper()
        to_version = (to_version or "").strip()
        if action not in UPGRADE_ACTIONS:
            raise ApiError("COMMON-0422", details={
                "field": "action", "allowed": list(UPGRADE_ACTIONS)})
        if not to_version:
            raise ApiError("COMMON-0422", details={"field": "to_version"})
        if probe.status != ST_ACTIVE:
            raise ApiError("PROBE-1001", details={
                "reason": f"upgrade_not_allowed_status:{probe.status}"})
        if probe.agent_version == to_version:
            raise ApiError("COMMON-0409", details={
                "resource": "probe", "reason": "same_version",
                "probe_id": probe_id, "version": to_version})

        now = utcnow()
        history = ProbeUpgradeHistory(
            probe_id=probe_id,
            from_version=probe.agent_version,
            to_version=to_version[:64],
            action=action,
            operator=operator[:128],
            approval_id=approval_id,
            status=UPGRADE_PENDING,
            detail_json={
                "artifact_url": artifact_url, "sha256": sha256,
                "requested_at": now.isoformat(),
            },
            created_by=operator,
        )
        session.add(history)
        session.flush()
        from_status = probe.status
        probe.status = ST_UPGRADING
        probe.revision = int(probe.revision) + 1
        probe.updated_at = now
        probe.updated_by = operator
        record(
            session,
            event_code=EVT_PROBE_UPGRADE_STARTED,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe_upgrade_history",
            object_id=str(history.upgrade_id),
            detail={"operator": operator, "action": action,
                    "from_status": from_status, "to_status": ST_UPGRADING,
                    "from_version": history.from_version,
                    "to_version": history.to_version,
                    "approval_id": approval_id},
            created_by=operator,
        )
        return self._upgrade_view(history)

    @transactional()
    def complete_upgrade(
        self, probe_id: int, token: str, *, upgrade_id: int, result: str,
        agent_version: str | None = None, detail: dict | None = None,
    ) -> dict:
        """探针回调升级结果（身份校验）：PENDING→SUCCEEDED/FAILED_ROLLBACK。"""
        session = _current()
        probe, _cred = self.authenticate(session, probe_id, token)
        history = session.get(ProbeUpgradeHistory, int(upgrade_id))
        if history is None or int(history.probe_id) != int(probe_id):
            raise ApiError("COMMON-0404", details={
                "resource": "probe_upgrade_history", "upgrade_id": upgrade_id})
        if history.status != UPGRADE_PENDING:
            raise ApiError("COMMON-1409", details={
                "resource": "probe_upgrade_history", "upgrade_id": upgrade_id,
                "status": history.status})
        result = (result or "").upper()
        if result not in UPGRADE_RESULTS:
            raise ApiError("COMMON-0422", details={
                "field": "result", "allowed": list(UPGRADE_RESULTS)})

        now = utcnow()
        history.result = result
        history.status = result
        history.detail_json = {
            **(history.detail_json or {}),
            "reported_at": now.isoformat(),
            "agent_version": agent_version,
            "detail": detail,
        }
        if result == "SUCCEEDED":
            if agent_version:
                probe.agent_version = agent_version[:64]
            elif history.to_version:
                probe.agent_version = history.to_version
        # FAILED_ROLLBACK：保留原版本（from_version），仅恢复状态
        probe.status = ST_ACTIVE
        probe.revision = int(probe.revision) + 1
        probe.updated_at = now
        probe.updated_by = "probe"
        record(
            session,
            event_code=EVT_PROBE_UPGRADE_FINISHED,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe_upgrade_history",
            object_id=str(history.upgrade_id),
            detail={"result": result, "action": history.action,
                    "agent_version": probe.agent_version,
                    "to_status": ST_ACTIVE},
            created_by="probe",
        )
        return self._upgrade_view(history)

    @transactional()
    def list_upgrades(self, probe_id: int) -> list[dict]:
        """升级/回滚历史（新记录在前）。"""
        session = _current()
        self._probe_or_404(session, probe_id)
        rows = session.execute(
            select(ProbeUpgradeHistory)
            .where(ProbeUpgradeHistory.probe_id == int(probe_id))
            .order_by(ProbeUpgradeHistory.upgrade_id.desc())
        ).scalars().all()
        return [self._upgrade_view(r) for r in rows]

    def batch_upgrade(self, probe_ids: list[int], *, to_version: str,
                      action: str = "UPGRADE", approval_id: int | None = None,
                      artifact_url: str | None = None, sha256: str | None = None,
                      operator: str = "system") -> dict:
        """批量升级/回滚；逐探针独立事务，返回成功与失败清单。"""
        results: list[dict] = []
        for probe_id in probe_ids:
            try:
                row = self.start_upgrade(
                    int(probe_id), to_version=to_version, action=action,
                    approval_id=approval_id, artifact_url=artifact_url,
                    sha256=sha256, operator=operator)
            except ApiError as exc:
                results.append({"ok": False, "probe_id": int(probe_id),
                                "error": {"code": exc.code, "message": exc.message,
                                          "details": exc.details}})
            else:
                results.append({"ok": True, **row})
        started = sum(1 for r in results if r.get("ok"))
        return {"requested": len(probe_ids), "started": started,
                "failed": len(probe_ids) - started, "results": results}

    @transactional()
    def rollback_probe(self, probe_id: int, *, to_version: str | None = None,
                       approval_id: int | None = None, operator: str = "system") -> dict:
        """回滚到指定版本；未指定时取最近一次成功升级的 from_version。"""
        session = _current()
        if not to_version:
            last = session.execute(
                select(ProbeUpgradeHistory)
                .where(
                    ProbeUpgradeHistory.probe_id == int(probe_id),
                    ProbeUpgradeHistory.action == "UPGRADE",
                    ProbeUpgradeHistory.status == "SUCCEEDED",
                    ProbeUpgradeHistory.from_version.is_not(None),
                )
                .order_by(ProbeUpgradeHistory.upgrade_id.desc())
            ).scalars().first()
            if last is None or not last.from_version:
                raise ApiError("COMMON-0404", details={
                    "resource": "probe_upgrade_history",
                    "reason": "no_previous_version", "probe_id": probe_id})
            to_version = last.from_version
        return self.start_upgrade(
            probe_id, to_version=to_version, action="ROLLBACK",
            approval_id=approval_id, operator=operator)

    @staticmethod
    def _upgrade_view(row: ProbeUpgradeHistory) -> dict:
        return {
            "upgrade_id": int(row.upgrade_id),
            "probe_id": int(row.probe_id),
            "action": row.action,
            "from_version": row.from_version,
            "to_version": row.to_version,
            "status": row.status,
            "result": row.result,
            "operator": row.operator,
            "approval_id": row.approval_id,
            "detail": row.detail_json or {},
            "created_at": row.created_at,
        }

    @staticmethod
    def _issue_register_token(
        session: Any, probe: Probe, now: datetime, operator: str,
        ttl_s: int | None = None,
    ) -> str:
        """签发一次性凭证（可空激活键：未消费时非 NULL，消费/吊销/重签置 NULL）。"""
        token = secrets.token_urlsafe(32)
        expires = now + timedelta(seconds=_clamp_token_ttl(ttl_s))
        cred = ProbeCredential(
            probe_id=int(probe.probe_id),
            register_token=token,
            register_token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            expires_at=expires,
            created_by=operator,
            updated_by=operator,
        )
        session.add(cred)
        session.flush()
        record(
            session,
            event_code=EVT_PROBE_CREATED,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe_credential",
            object_id=str(cred.credential_id),
            detail={"operator": operator, "expires_at": expires.isoformat()},
            created_by=operator,
        )
        return token

    @transactional()
    def resign_token(
        self, probe_id: int, operator: str = "system",
        token_ttl_s: int | None = None,
    ) -> dict:
        """管理员重签（EXPIRED→PENDING_REGISTER，04 §10；旧未消费凭证作废）。"""
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        if probe.status not in (ST_PENDING, ST_EXPIRED):
            raise ApiError("PROBE-1001", details={"reason": f"resign_not_allowed_status:{probe.status}"})
        # 旧未消费凭证作废：激活键置 NULL + revoked_at（同事务，06 §1.1 R1）
        session.execute(
            update(ProbeCredential)
            .where(
                ProbeCredential.probe_id == probe_id,
                ProbeCredential.consumed_at.is_(None),
                ProbeCredential.revoked_at.is_(None),
            )
            .values(revoked_at=utcnow(), register_token=None, updated_at=utcnow(), updated_by=operator)
        )
        now = utcnow()
        from_status = probe.status
        probe.status = ST_PENDING
        probe.updated_at = now
        probe.updated_by = operator
        token = self._issue_register_token(
            session, probe, now, operator, ttl_s=token_ttl_s)
        record(
            session,
            event_code=EVT_PROBE_RESIGN,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe",
            object_id=str(probe_id),
            detail={"operator": operator, "from_status": from_status, "to_status": ST_PENDING},
            created_by=operator,
        )
        cred = probe_credential_row(session, probe_id)
        return {
            "probe_id": probe_id, "public_id": probe.public_id, "status": probe.status,
            "register_token": token, "expires_at": cred.expires_at,
        }

    @transactional()
    def revoke(self, probe_id: int, operator: str = "system") -> None:
        """吊销（04 §10：ACTIVE/OFFLINE→REVOKED；凭证同事务置 REVOKED）。"""
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        if probe.status == ST_REVOKED:
            return
        now = utcnow()
        from_status = probe.status
        session.execute(
            update(ProbeCredential)
            .where(
                ProbeCredential.probe_id == probe_id,
                ProbeCredential.revoked_at.is_(None),
            )
            .values(revoked_at=now, register_token=None, updated_at=now, updated_by=operator)
        )
        probe.status = ST_REVOKED
        probe.updated_at = now
        probe.updated_by = operator
        record(
            session,
            event_code=EVT_PROBE_REVOKED,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe",
            object_id=str(probe_id),
            detail={"operator": operator, "from_status": from_status},
            created_by=operator,
        )

    # ------------------------------------------- 部署凭据 / 重装 / 吊销即卸载 ----

    @transactional()
    def _find_probe_by_host(self, host: str) -> dict | None:
        """按服务器 IP 找未吊销的探针（SSH 直装复用同一记录，避免重复登记）。"""
        session = _current()
        probe = session.execute(
            select(Probe)
            .where(Probe.host_ip == host, Probe.status != ST_REVOKED)
            .order_by(Probe.probe_id.desc())
        ).scalars().first()
        if probe is None:
            return None
        return self._view(
            probe, has_deploy=bool(self._deploy_refs(session, [int(probe.probe_id)])))

    @transactional()
    def save_deploy_credential(
        self, probe_id: int, payload: dict, operator: str = "system",
    ) -> None:
        """公开入口：加密保存 SSH 部署凭据（直装成功后调用，供卸载/重装复用）。"""
        self._save_deploy_credential(_current(), probe_id, payload, operator)

    @staticmethod
    def _deploy_refs(session: Any, probe_ids: list[int]) -> set[str]:
        """一次查出这批探针是否已保存 SSH 部署凭据（避免列表 N+1）。"""
        if not probe_ids:
            return set()
        from backend.core.modules.identity.models import Credential

        refs = [_deploy_ref(pid) for pid in probe_ids]
        rows = session.execute(
            select(Credential.ref_key).where(Credential.ref_key.in_(refs))
        ).scalars().all()
        return set(rows)

    @staticmethod
    def _save_deploy_credential(
        session: Any, probe_id: int, payload: dict, operator: str,
    ) -> None:
        """SSH 部署凭据加密落 credential 表；同一探针只保留一份（轮换密文）。"""
        from backend.core.modules.identity.models import Credential

        ref = _deploy_ref(probe_id)
        secret = json.dumps(payload, ensure_ascii=False)
        row = session.execute(
            select(Credential).where(Credential.ref_key == ref)
        ).scalar_one_or_none()
        if row is None:
            session.add(Credential(
                cred_type="SSH",
                name=f"探针 {probe_id} 部署凭据"[:128],
                cipher_text=encrypt_secret(secret),
                key_version=1,
                ref_key=ref,
                rotated_at=utcnow(),
                owner_module="probe",
                created_by=operator,
                updated_by=operator,
            ))
        else:
            row.cipher_text = encrypt_secret(secret)
            row.key_version = 1
            row.rotated_at = utcnow()
            row.updated_at = utcnow()
            row.updated_by = operator
        session.flush()

    @transactional()
    def _load_deploy_credential(self, probe_id: int) -> dict | None:
        """解密已保存的部署凭据（仅在内存使用，不写日志）。"""
        from backend.core.modules.identity.models import Credential

        session = _current()
        row = session.execute(
            select(Credential).where(Credential.ref_key == _deploy_ref(probe_id))
        ).scalar_one_or_none()
        if row is None:
            return None
        try:
            data = json.loads(decrypt_secret(bytes(row.cipher_text)))
        except (ApiError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @transactional()
    def _delete_deploy_credential(self, probe_id: int) -> None:
        from backend.core.modules.identity.models import Credential

        session = _current()
        row = session.execute(
            select(Credential).where(Credential.ref_key == _deploy_ref(probe_id))
        ).scalar_one_or_none()
        if row is not None:
            session.delete(row)
            session.flush()

    @transactional()
    def _read_target(self, probe_id: int) -> dict:
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        return {
            "probe_id": int(probe.probe_id), "public_id": probe.public_id,
            "host": probe.host_ip, "arch": probe.arch or "x86_64",
            "status": probe.status,
        }

    def revoke_with_uninstall(
        self, probe_id: int, *, uninstall: bool = True,
        port: int = 22, username: str = "root", password: str | None = None,
        private_key: str | None = None, passphrase: str | None = None,
        sudo_password: str | None = None, allow_unknown_host_key: bool = False,
        operator: str = "system",
    ) -> dict:
        """吊销平台身份，并按已保存/本次提供的 SSH 凭据卸载服务器上的探针。

        吊销与 SSH 卸载分离：先无条件吊销（立即切断访问），再尽力卸载；
        卸载失败不影响吊销结果，返回 stage/message 供页面提示。
        """
        target_info = self._read_target(probe_id)
        self.revoke(probe_id, operator)
        out: dict[str, Any] = {"revoked": True, "uninstall": None}
        if not uninstall:
            return out

        payload: dict[str, Any] | None = None
        if password or private_key:
            payload = {
                "host": target_info.get("host"), "port": int(port or 22),
                "username": username, "password": password,
                "private_key": private_key, "passphrase": passphrase,
                "sudo_password": sudo_password,
                "allow_unknown_host_key": bool(allow_unknown_host_key),
            }
        else:
            payload = self._load_deploy_credential(probe_id)
        host = str((payload or {}).get("host") or target_info.get("host") or "").strip()
        if not host:
            out["uninstall"] = {"ok": False, "stage": "credential",
                                "message": "探针未记录服务器地址，平台无法自动卸载"}
            return out
        if not payload or not (payload.get("password") or payload.get("private_key")):
            out["uninstall"] = {
                "ok": False, "stage": "credential",
                "message": "该探针未保存部署凭据，且本次未提供 SSH 密码/私钥；"
                           "平台无法登录服务器卸载（可勾选“保存部署凭据”后重装一次）",
            }
            return out

        from backend.core.modules.probe.remote_install import RemoteTarget, uninstall_one

        target = RemoteTarget(
            probe_id=probe_id, public_id=str(target_info["public_id"]), host=host,
            port=int(payload.get("port") or port),
            username=str(payload.get("username") or username),
            password=payload.get("password"), private_key=payload.get("private_key"),
            passphrase=payload.get("passphrase"), sudo_password=payload.get("sudo_password"),
            allow_unknown_host_key=bool(payload.get(
                "allow_unknown_host_key", allow_unknown_host_key)),
            timeout_s=60,
        )
        result = uninstall_one(target)
        out["uninstall"] = result
        if result.get("ok"):
            self._delete_deploy_credential(probe_id)
        try:
            record_standalone(
                event_code="probe_uninstall",
                subject_type="PROBE",
                object_type="probe",
                object_id=str(probe_id),
                result="SUCCESS" if result.get("ok") else "FAILED",
                detail={"operator": operator, "host": host,
                        "stage": result.get("stage"),
                        "message": result.get("message")},
                created_by=operator,
            )
        except Exception:  # noqa: BLE001 —— 审计失败不影响卸载结果
            logger.warning("probe uninstall audit write failed", exc_info=True)
        return out

    @transactional()
    def _prepare_reinstall(
        self, probe_id: int, *, host: str | None, port: int, username: str,
        password: str | None, private_key: str | None, passphrase: str | None,
        sudo_password: str | None, allow_unknown_host_key: bool,
        save_credential: bool, arch: str | None,
        platform_base_url: str, operator: str,
    ) -> dict:
        """重装前置（同事务）：复用探针记录、签发新一次性令牌、按需保存部署凭据。

        不修改探针状态：旧进程在安装失败时仍可继续心跳，注册成功后由 register
        统一转 ACTIVE。
        """
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        if probe.status == ST_REVOKED:
            raise ApiError("PROBE-1001", details={
                "reason": "reinstall_not_allowed_status:REVOKED"})
        from backend.core.modules.probe.remote_install import validate_host

        target_host = validate_host(str(host or probe.host_ip or ""))
        base = (platform_base_url or "").strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ApiError("COMMON-0422", details={
                "field": "platform_base_url", "reason": "must_start_with_http"})
        if arch:
            arch = arch.strip().lower()
            if arch not in PROBE_ARCHES:
                raise ApiError("COMMON-0422", details={
                    "field": "arch", "allowed": list(PROBE_ARCHES)})

        now = utcnow()
        session.execute(
            update(ProbeCredential)
            .where(
                ProbeCredential.probe_id == probe_id,
                ProbeCredential.consumed_at.is_(None),
                ProbeCredential.revoked_at.is_(None),
            )
            .values(revoked_at=now, register_token=None,
                    updated_at=now, updated_by=operator)
        )
        token = self._issue_register_token(session, probe, now, operator)
        if arch:
            probe.arch = arch
        probe.host_ip = target_host
        probe.updated_at = now
        probe.updated_by = operator
        if save_credential and (password or private_key):
            self._save_deploy_credential(session, probe_id, {
                "host": target_host, "port": int(port or 22),
                "username": username, "password": password,
                "private_key": private_key, "passphrase": passphrase,
                "sudo_password": sudo_password,
                "allow_unknown_host_key": bool(allow_unknown_host_key),
            }, operator)
        return {
            "probe_id": probe_id, "public_id": probe.public_id,
            "host": target_host, "arch": str(probe.arch or "x86_64"), "token": token,
        }

    def reinstall(
        self, probe_id: int, *, platform_base_url: str, host: str | None = None,
        port: int = 22, username: str = "root", password: str | None = None,
        private_key: str | None = None, passphrase: str | None = None,
        sudo_password: str | None = None, allow_unknown_host_key: bool = False,
        save_credential: bool = True, selftest: bool = True, arch: str | None = None,
        environment: str = "prod", operator: str = "system",
    ) -> dict:
        """一键重装到服务器：复用探针记录 → 上传当前部署包 → 注册 → 重启 → 采集自检。

        与「Ssh 直装」的区别：不新建探针记录，同一台服务器始终一条记录。
        """
        prep = self._prepare_reinstall(
            probe_id, host=host, port=port, username=username, password=password,
            private_key=private_key, passphrase=passphrase,
            sudo_password=sudo_password,
            allow_unknown_host_key=allow_unknown_host_key,
            save_credential=save_credential, arch=arch,
            platform_base_url=platform_base_url, operator=operator,
        )
        from backend.core.modules.probe import bundle as bundle_mod
        from backend.core.modules.probe.remote_install import RemoteTarget, install_one

        bundle = bundle_mod.build_bundle(bundle_mod.BundleSpec(
            arch=prep["arch"], platform_base_url=platform_base_url,
            environment=environment or "prod"))
        target = RemoteTarget(
            probe_id=int(prep["probe_id"]), public_id=str(prep["public_id"]),
            host=str(prep["host"]), port=int(port or 22), username=username,
            password=password, private_key=private_key, passphrase=passphrase,
            sudo_password=sudo_password,
            allow_unknown_host_key=bool(allow_unknown_host_key),
            timeout_s=180, token=str(prep["token"]), arch=str(prep["arch"]),
            platform_base_url=platform_base_url, environment=environment or "prod",
            overwrite_config=True,
        )
        result = install_one(target, bundle, selftest=selftest)
        try:
            record_standalone(
                event_code="probe_reinstall",
                subject_type="PROBE",
                object_type="probe",
                object_id=str(probe_id),
                result="SUCCESS" if result.get("ok") else "FAILED",
                detail={"operator": operator, "host": prep["host"],
                        "stage": result.get("stage"),
                        "message": result.get("message")},
                created_by=operator,
            )
        except Exception:  # noqa: BLE001 —— 审计失败不影响安装结果
            logger.warning("probe reinstall audit write failed", exc_info=True)
        return result

    @transactional()
    def update_config(
        self, probe_id: int, *, report_period_s: int | None = None,
        heartbeat_period_s: int | None = None, operator: str = "system",
    ) -> dict:
        """修改采集/心跳周期（准实时）；下一次心跳把新周期下发给探针热更新。

        只允许改未吊销的探针；已删除/吊销的记录保持只读，避免下发到已失联的进程。
        """
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        if probe.status == ST_REVOKED:
            raise ApiError("PROBE-1001", details={
                "reason": f"config_not_allowed_status:{probe.status}"})
        old = {
            "report_period_s": int(probe.report_period_s or 60),
            "heartbeat_period_s": int(probe.heartbeat_period_s or 30),
        }
        changed: dict[str, int] = {}
        if report_period_s is not None:
            val = _clamp_interval(report_period_s, "report_period_s")
            if val != old["report_period_s"]:
                changed["report_period_s"] = val
        if heartbeat_period_s is not None:
            val = _clamp_interval(heartbeat_period_s, "heartbeat_period_s")
            if val != old["heartbeat_period_s"]:
                changed["heartbeat_period_s"] = val
        if not changed:
            return self._view(probe, has_deploy=bool(self._deploy_refs(session, [probe_id])))

        now = utcnow()
        for key, val in changed.items():
            setattr(probe, key, val)
        probe.revision = int(probe.revision or 0) + 1
        probe.updated_at = now
        probe.updated_by = operator
        record(
            session,
            event_code=EVT_PROBE_CONFIG_UPDATED,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe",
            object_id=str(probe_id),
            detail={"operator": operator, "from": old, "to": {
                "report_period_s": int(probe.report_period_s or 60),
                "heartbeat_period_s": int(probe.heartbeat_period_s or 30),
            }},
            created_by=operator,
        )
        return self._view(probe, has_deploy=bool(self._deploy_refs(session, [probe_id])))

    @transactional()
    def list_probes(self) -> list[dict]:
        """管理端列表（含 last_heartbeat/status/离线指标/是否有部署凭据）。"""
        session = _current()
        rows = session.execute(select(Probe).order_by(Probe.probe_id)).scalars().all()
        refs = self._deploy_refs(session, [int(p.probe_id) for p in rows])
        return [self._view(p, has_deploy=_deploy_ref(p.probe_id) in refs) for p in rows]

    @transactional()
    def get_probe(self, probe_id: int) -> dict:
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        return self._view(probe, has_deploy=bool(self._deploy_refs(session, [probe_id])))

    @transactional()
    def get_probe_detail(self, probe_id: int) -> dict:
        """管理页「查看」：登记信息 + 最近采集快照 + 凭证摘要 + 上报统计（无明文凭据）。"""
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        view = self._view(probe, has_deploy=bool(self._deploy_refs(session, [probe_id])))
        view.update({
            "install_dir": probe.install_dir,
            "collect_dir": probe.collect_dir,
            "collect_items": probe.collect_items_json,
            "heartbeat_period_s": int(probe.heartbeat_period_s or 30),
            "clock_skew_s": int(probe.clock_skew_s or 120),
            "consecutive_ok": int(probe.consecutive_ok or 0),
            "created_at": probe.created_at.isoformat() if probe.created_at else None,
            "created_by": probe.created_by,
            "updated_at": probe.updated_at.isoformat() if probe.updated_at else None,
            "latest_snapshot": probe.latest_snapshot_json,
            "snapshot_at": probe.snapshot_at.isoformat() if probe.snapshot_at else None,
        })
        view["credential"] = self._credential_view(session, probe_id)
        view["report_total"] = int(session.execute(
            select(func.count()).select_from(ProbeReport)
            .where(ProbeReport.probe_id == probe_id)
        ).scalar_one())
        view["last_report_at"] = session.execute(
            select(func.max(ProbeReport.received_at))
            .where(ProbeReport.probe_id == probe_id)
        ).scalar_one()
        if isinstance(view["last_report_at"], datetime):
            view["last_report_at"] = view["last_report_at"].isoformat()
        return view

    @staticmethod
    def _credential_view(session: Any, probe_id: int) -> dict | None:
        """最近一条凭证的元数据（register_token 永不回显；identity_secret 只回是否已下发）。"""
        cred = probe_credential_row(session, probe_id)
        if cred is None:
            return None
        return {
            "credential_id": int(cred.credential_id),
            "has_pending_token": cred.register_token is not None and cred.revoked_at is None,
            "issued_at": cred.issued_at.isoformat() if cred.issued_at else None,
            "expires_at": cred.expires_at.isoformat() if cred.expires_at else None,
            "consumed_at": cred.consumed_at.isoformat() if cred.consumed_at else None,
            "revoked_at": cred.revoked_at.isoformat() if cred.revoked_at else None,
            "identity_issued": cred.identity_secret_cipher is not None,
        }

    @transactional()
    def list_reports(
        self, probe_id: int, *, kind: str | None = None, page: int = 1,
        page_size: int = 20,
    ) -> dict:
        """上报/补传明细（新记录在前）：payload 原样返回，不含任何凭据字段。"""
        session = _current()
        self._probe_or_404(session, probe_id)
        page_size = max(1, min(int(page_size), MAX_REPORT_PAGE_SIZE))
        page = max(1, int(page))
        where = [ProbeReport.probe_id == probe_id]
        if kind:
            where.append(ProbeReport.kind == kind.upper())
        total = int(session.execute(
            select(func.count()).select_from(ProbeReport).where(*where)
        ).scalar_one())
        rows = session.execute(
            select(ProbeReport).where(*where)
            .order_by(ProbeReport.report_id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        items = [self._report_view(row) for row in rows]
        return {"items": items, "page": page, "page_size": page_size, "total": total}

    @staticmethod
    def _report_view(row: ProbeReport) -> dict:
        return {
            "report_id": int(row.report_id),
            "seq": int(row.seq),
            "kind": row.kind,
            "captured_at": row.captured_at.isoformat() if row.captured_at else None,
            "received_at": row.received_at.isoformat() if row.received_at else None,
            "dedup_result": row.dedup_result,
            "backfill_flag": bool(row.backfill_flag),
            "batch_no": row.batch_no,
            "payload": row.payload_json,
        }

    @transactional()
    def delete_probe(self, probe_id: int, operator: str = "system") -> dict:
        """删除探针（M4-24）：仅未注册（PENDING_REGISTER/EXPIRED）或已吊销允许。

        在跑（ACTIVE/OFFLINE/UPGRADING）的探针必须先在页面吊销，避免误删正在上报的
        节点；删除前把子表行数写进审计 detail，删完无法再查这些计数。
        """
        session = _current()
        probe = self._probe_or_404(session, probe_id)
        if probe.status not in (ST_PENDING, ST_EXPIRED, ST_REVOKED):
            raise ApiError("PROBE-1007", details={
                "probe_id": probe_id, "status": probe.status,
                "hint": "revoke_first",
            })
        public_id = probe.public_id
        counts = {
            "credentials": int(session.execute(
                select(func.count()).select_from(ProbeCredential)
                .where(ProbeCredential.probe_id == probe_id)
            ).scalar_one()),
            "reports": int(session.execute(
                select(func.count()).select_from(ProbeReport)
                .where(ProbeReport.probe_id == probe_id)
            ).scalar_one()),
            "upgrades": int(session.execute(
                select(func.count()).select_from(ProbeUpgradeHistory)
                .where(ProbeUpgradeHistory.probe_id == probe_id)
            ).scalar_one()),
        }
        # 先删子表（probe_credential/probe_report/probe_upgrade_history 均有指向 probe 的外键）
        session.execute(delete(ProbeReport).where(ProbeReport.probe_id == probe_id))
        session.execute(delete(ProbeCredential).where(ProbeCredential.probe_id == probe_id))
        session.execute(delete(ProbeUpgradeHistory).where(ProbeUpgradeHistory.probe_id == probe_id))
        session.delete(probe)
        record(
            session,
            event_code=EVT_PROBE_DELETED,
            subject_type="PROBE",
            subject_id=public_id,
            object_type="probe",
            object_id=str(probe_id),
            detail={
                "operator": operator, "name": probe.name,
                "host_ip": probe.host_ip, "status": probe.status,
                "deleted": counts,
            },
            created_by=operator,
        )
        return {
            "probe_id": probe_id, "public_id": public_id,
            "status": probe.status, "deleted": counts,
        }

    # ------------------------------------------------------------------ 注册（探针）

    @transactional()
    def register(self, register_token: str, host_info: dict) -> dict:
        """注册换凭证（07 §2.5）：一次性凭证核验→原子消费→下发 identity_secret。

        同一台服务器允许登记多个探针（04 §10 未限制一机一探针），互不顶替。
        """
        session = _current()
        now = utcnow()
        if not register_token:
            raise ApiError("PROBE-1001", details={"reason": "missing_register_token"})
        cred = session.execute(
            select(ProbeCredential).where(
                ProbeCredential.register_token_hash == hashlib.sha256(register_token.encode("utf-8")).hexdigest()  # noqa: E501
            ).order_by(ProbeCredential.credential_id.desc())
        ).scalars().first()
        if cred is None:
            raise ApiError("PROBE-1001", details={"reason": "unknown_register_token"})
        if cred.revoked_at is not None:
            raise ApiError("PROBE-1002", details={"reason": "revoked"})
        if cred.expires_at is not None and cred.expires_at < now:
            raise ApiError("PROBE-1001", details={"reason": "expired"})
        probe = self._probe_or_404(session, int(cred.probe_id))
        if probe.status == ST_REVOKED:
            raise ApiError("PROBE-1002", details={"reason": "probe_revoked"})

        # 原子消费（防重放，03 §10.3）：0 行 → 已被并发消费
        result = session.execute(
            update(ProbeCredential)
            .where(
                ProbeCredential.credential_id == cred.credential_id,
                ProbeCredential.consumed_at.is_(None),
                ProbeCredential.revoked_at.is_(None),
            )
            .values(consumed_at=now, register_token=None,
                    updated_at=now, updated_by="probe.register")
        )
        if result.rowcount == 0:
            raise ApiError("PROBE-1002", details={"reason": "already_consumed"})

        # 下发探针专属身份凭证（密文落库，明文仅本次响应返回）
        identity_secret = secrets.token_urlsafe(32)
        cred.identity_secret_cipher = encrypt_secret(identity_secret)
        cred.updated_at = now
        cred.updated_by = "probe.register"

        hi = host_info or {}
        probe.host_identifier = (hi.get("host_identifier") or probe.host_identifier)
        probe.host_ip = hi.get("host_ip") or probe.host_ip
        probe.arch = hi.get("arch") or probe.arch
        probe.agent_version = hi.get("agent_version") or probe.agent_version
        probe.install_dir = hi.get("install_dir") or probe.install_dir
        probe.collect_dir = hi.get("collect_dir") or probe.collect_dir
        probe.name = hi.get("hostname") or probe.name
        probe.credential_id = int(cred.credential_id)

        probe.status = ST_ACTIVE  # PENDING_REGISTER → ACTIVE（04 §10）
        probe.last_heartbeat_at = now
        probe.consecutive_missed = 0
        probe.consecutive_ok = 0
        probe.updated_at = now
        probe.updated_by = "probe.register"

        record(
            session,
            event_code=EVT_PROBE_REGISTERED,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe_credential",
            object_id=str(cred.credential_id),
            detail={"host_identifier": probe.host_identifier, "arch": probe.arch},
            created_by="probe.register",
        )
        # M4-27：注册即自动登记/更新主机资产（人工修正过的字段不会被覆盖）
        self._sync_host_asset(session, probe, operator="probe.register")
        return {
            "probe_id": int(probe.probe_id),
            "public_id": probe.public_id,
            "identity_secret": identity_secret,
            "report_period_s": int(probe.report_period_s),
            "heartbeat_period_s": int(probe.heartbeat_period_s),
            "clock_skew_s": int(probe.clock_skew_s),
            "status": probe.status,
        }

    # ------------------------------------------------------------------ 身份校验

    @staticmethod
    def authenticate(session: Any, probe_id: int, token: str) -> tuple[Probe, ProbeCredential]:
        """探针身份校验：identity_secret 与密文解密比对；无效/吊销 → 401。"""
        if not token:
            raise ApiError("PROBE-1006", details={"reason": "missing_identity"})
        probe = session.get(Probe, int(probe_id))
        if probe is None:
            raise ApiError("PROBE-1001", details={"reason": "unknown_probe"})
        cred = session.execute(
            select(ProbeCredential).where(ProbeCredential.credential_id == probe.credential_id)
        ).scalar_one_or_none()
        if (
            cred is None or cred.identity_secret_cipher is None
            or cred.revoked_at is not None or probe.status == ST_REVOKED
        ):
            raise ApiError("PROBE-1006", details={"reason": "identity_revoked_or_missing"})
        if decrypt_secret(bytes(cred.identity_secret_cipher)) != token:
            raise ApiError("PROBE-1006", details={"reason": "identity_mismatch"})
        return probe, cred

    # ------------------------------------------------------------------ 心跳

    @transactional()
    def heartbeat(
        self, probe_id: int, token: str, *, dropped_count: int = 0,
        ts: str | datetime | None = None, seq: int | None = None,
        snapshot: dict | None = None, agent_version: str | None = None,
    ) -> dict:
        """心跳：身份校验→时钟偏差(>clock_skew_s) 423 PROBE-1003→更新心跳与迟滞计数。

        M4-24：同时接收探针采集快照（load_summary），白名单清洗后落 probe 表，
        供管理页「查看」展示服务器当前 CPU/内存/磁盘/负载。
        """
        session = _current()
        now = utcnow()
        probe, _cred = self.authenticate(session, probe_id, token)
        session.refresh(probe, with_for_update=True)
        if probe.status == ST_REVOKED:
            raise ApiError("PROBE-1006")

        ts_dt = _parse_ts(ts)
        if ts_dt is not None:
            skew = abs((now - ts_dt).total_seconds())
            if skew > probe.clock_skew_s:
                raise ApiError("PROBE-1003", details={
                    "skew_s": round(skew, 1),
                    "clock_skew_s": int(probe.clock_skew_s),
                    "hint": "probe_clock_drift_check_ntp",  # 提示校时
                })

        dropped = int(dropped_count or 0)
        probe.last_heartbeat_at = now
        previous = int(probe.dropped_count_cumulative or 0)
        probe.dropped_count_cumulative = max(previous, dropped)
        if dropped > previous:
            record(session, event_code="probe_buffer_dropped", subject_type="PROBE",
                   subject_id=probe.public_id, object_type="probe", object_id=str(probe_id),
                   detail={"dropped": dropped - previous, "dropped_count_cumulative": dropped})
        probe.consecutive_missed = 0  # 连续 miss 清零
        # 重装后注册失败时会沿用原身份，此时版本只能靠心跳刷新
        version = str(agent_version or "").strip()[:32]
        if version:
            probe.agent_version = version
        probe.updated_at = now

        # M4-24：采集快照落库（旧版探针只带 cpu/mem/disk 三项，同样接受）
        cleaned = _clean_snapshot(snapshot)
        if cleaned is not None:
            probe.latest_snapshot_json = cleaned
            probe.snapshot_at = now

        # OFFLINE 迟滞恢复（04 §10）：连续 2 个正常心跳才转 ACTIVE，单次恢复不切状态
        if probe.status == ST_OFFLINE:
            probe.consecutive_ok = (probe.consecutive_ok or 0) + 1
            if probe.consecutive_ok >= RECOVER_OK_PERIODS:
                self._transition_active(session, probe, now, "heartbeat_recovered")
        elif probe.status == ST_ACTIVE:
            probe.consecutive_ok = 1
        # M4-27：心跳携带采集快照时同步主机资产（名称/IP/架构/在线时间）
        if cleaned is not None:
            self._sync_host_asset(session, probe, snapshot=cleaned,
                                  seen_at=now, operator="probe.heartbeat")
        _ = seq
        return {
            "accepted": True,
            "status": probe.status,
            "consecutive_ok": int(probe.consecutive_ok or 0),
            "server_time": now.isoformat(),
            "clock_skew_s": int(probe.clock_skew_s),
            "config": {
                "collect_interval_s": int(probe.report_period_s or 60),
                "heartbeat_interval_s": int(probe.heartbeat_period_s or 30),
            },
        }

    @staticmethod
    def _sync_host_asset(
        session: Any, probe: Probe, *, snapshot: dict | None = None,
        seen_at: Any = None, operator: str = "probe.sync",
    ) -> dict | None:
        """M4-27：把探针所在服务器同步为 Host 资产（同一主机不重复建）。"""
        key = str(probe.host_identifier or probe.host_ip or "").strip()
        if not key:
            return None
        snap = snapshot if isinstance(snapshot, dict) else (
            probe.latest_snapshot_json or {})
        env = str(snap.get("environment") or "default")
        name = str(snap.get("host") or probe.name or key)
        attrs = {
            "probe_id": int(probe.probe_id),
            "probe_public_id": probe.public_id,
            "ip": probe.host_ip,
            "arch": probe.arch,
            "agent_version": probe.agent_version,
        }
        if probe.install_dir:
            attrs["install_dir"] = probe.install_dir
        return AssetService().ingest_discovered(
            asset_type="Host", name=name, source_type="PROBE",
            external_key=key, environment=env, origin="PROBE",
            attrs=attrs, seen_at=seen_at, operator=operator,
        )

    def _transition_active(self, session: Any, probe: Probe, now: datetime, reason: str) -> None:
        probe.status = ST_ACTIVE
        probe.offline_since = None
        probe.consecutive_ok = 0
        probe.consecutive_missed = 0
        probe.updated_at = now
        record(
            session,
            event_code=EVT_PROBE_RECOVERED,
            subject_type="PROBE",
            subject_id=probe.public_id,
            object_type="probe",
            object_id=str(probe.probe_id),
            detail={"reason": reason},
            created_by="probe.state",
        )

    # ------------------------------------------------------------------ 上报/补传

    @transactional()
    def submit_reports(
        self, probe_id: int, token: str, items: list[dict], *,
        backfill: bool = False, batch_no: str | None = None,
    ) -> dict:
        """实时上报/补传共用入口：逐条 (probe_id, seq) 去重 + ALERT/RECOVERY 转标准告警。

        backfill=True：按 seq 升序校验（乱序 → PROBE-1005 整批拒）；补传不受
        时钟偏差拒收影响（04 §10，原始采集时间只落库校验）。
        响应：{accepted, duplicate, results:[{seq, verdict}], confirmed_seqs}。
        """
        session = _current()
        probe, _cred = self.authenticate(session, probe_id, token)

        seqs = [int(it.get("seq", 0)) for it in items]
        if backfill:
            if seqs != sorted(seqs) or len(set(seqs)) != len(seqs):
                raise ApiError("PROBE-1005", details={"reason": "seq_not_ascending"})

        accepted = duplicate = dropped = 0
        results: list[dict] = []
        confirmed: list[int] = []
        for item in items:
            try:
                seq = int(item.get("seq"))
            except (TypeError, ValueError):
                results.append({"seq": item.get("seq"), "verdict": "REJECTED",
                                "reason": "invalid_seq"})
                dropped += 1
                continue
            captured = _parse_ts(item.get("captured_at"))
            kind = str(item.get("kind") or KIND_HEARTBEAT).upper()
            payload = item.get("payload") or {}

            # (probe_id, seq) 去重：先查后插，撞并发唯一键 SAVEPOINT 回滚判重
            lookup = select(ProbeReport).where(ProbeReport.probe_id == probe_id, ProbeReport.seq == seq)
            existing = session.scalar(lookup)
            if existing is None:
                try:
                    with session.begin_nested():
                        report = ProbeReport(
                            probe_id=probe_id, seq=seq, kind=kind, captured_at=captured,
                            payload_json=payload, dedup_result=VERDICT_FIRST, backfill_flag=backfill,
                            batch_no=batch_no, created_by=f"probe:{probe.public_id}",
                        )
                        session.add(report)
                        session.flush()
                except IntegrityError:
                    existing = session.scalar(lookup)
                    if existing is None:
                        raise
            if existing is not None:
                if existing.kind == kind and existing.captured_at == captured and existing.payload_json == payload:
                    duplicate += 1
                    results.append({"seq": seq, "verdict": VERDICT_DUPLICATE, "reason": None})
                else:
                    dropped += 1
                    results.append({"seq": seq, "verdict": "CONFLICT", "reason": "PROBE-1004"})
                continue

            if kind in (KIND_ALERT, KIND_RECOVERY):
                self._to_alert_delivery(session, probe, report)
            accepted += 1
            confirmed.append(seq)
            results.append({"seq": seq, "verdict": VERDICT_FIRST, "reason": None})
        if backfill or dropped:
            record(session, event_code="probe_buffer_reconciled", subject_type="PROBE",
                   subject_id=probe.public_id, object_type="probe", object_id=str(probe_id),
                   detail={"batch_no": batch_no, "accepted": accepted, "duplicate": duplicate,
                           "dropped": dropped,
                           "discarded_seqs": [item["seq"] for item in results
                                              if item["verdict"] in ("CONFLICT", "REJECTED")]})
        return {
            "accepted": accepted,
            "duplicate": duplicate,
            "dropped": dropped,
            "results": results,
            "confirmed_seqs": confirmed,
        }

    def _to_alert_delivery(self, session: Any, probe: Probe, report: ProbeReport) -> None:
        """ALERT/RECOVERY → 标准告警：内部调用 AlertService 公开接口（不走 HTTP）。

        delivery 构造（03 §10.3 探针标准告警走 ingest 通道）：
        source=AlertSource(code=probe:{public_id}, source_type=PROBE，懒注册)，
        delivery_key={public_id}:{seq}，is_recovery=kind==RECOVERY。
        """
        from backend.core.modules.alert.service import AlertService

        code = f"probe:{probe.public_id}"
        row = session.execute(
            text("SELECT source_id FROM public.alert_source WHERE code = :c"),
            {"c": code},
        ).first()
        if row is None:
            session.execute(
                text(
                    "INSERT INTO public.alert_source "
                    "(public_id, code, name, source_type, auth_type, status, "
                    " rate_limit_per_min, bp_concurrency, bp_batch_max, circuit_state, "
                    " revision, created_at, created_by, updated_at, updated_by) "
                    "VALUES (:pid, :c, :n, 'PROBE', 'CREDENTIAL', 'ACTIVE', "
                    " 10000, 8, 500, 'CLOSED', 1, now(), 'probe', now(), 'probe')"
                ),
                {"pid": new_public_id(), "c": code, "n": f"探针来源 {probe.name}"},
            )
            source_id = session.execute(
                text("SELECT source_id FROM public.alert_source WHERE code = :c"), {"c": code}
            ).scalar()
        else:
            source_id = int(row[0])
        source = _AlertSourceView(int(source_id), code)

        payload = report.payload_json or {}
        captured_iso = (
            report.captured_at.isoformat() if report.captured_at is not None else None
        )
        std_item = {
            "delivery_key": f"{probe.public_id}:{report.seq}",
            "occurred_at": captured_iso,
            "is_recovery": report.kind == KIND_RECOVERY,
            "alert_type": str(payload.get("alert_type") or "probe_custom"),
            "environment": payload.get("environment"),
            "asset_ref": payload.get("asset_ref") or {"probe": probe.public_id},
            "labels": payload.get("labels") or {},
            "group_fields": payload.get("group_fields"),
            "backfill_flag": bool(report.backfill_flag),
        }
        AlertService().receive_batch(
            source, [std_item],
            request_id=f"probe-{probe.public_id}-{report.seq}-{uuid.uuid4().hex[:8]}",
            batch_no=report.batch_no,
        )
        # 回链：同事务内取 delivery_id（唯一 source+delivery_key）
        delivery_id = session.execute(
            text(
                "SELECT delivery_id FROM public.alert_delivery "
                "WHERE source_id = :sid AND delivery_key = :dk"
            ),
            {"sid": source.source_id, "dk": str(std_item["delivery_key"])},
        ).scalar()
        report.delivery_id = int(delivery_id) if delivery_id is not None else None

    # ------------------------------------------------------------------ 状态机（AL-07）

    @transactional()
    def offline_scan(self) -> int:
        """beat probe.offline_scan（04 §10）：

        - ACTIVE：last_heartbeat_at < now − 3×report_period_s → OFFLINE
          （offline_since=now，consecutive_missed+1，consecutive_ok=0）；
        - OFFLINE：仍无心跳 → consecutive_missed 继续累计（离线时长指标）；
        - EXPIRED 判定（一次性凭证过期未消费）→ EXPIRED。
        返回发生状态迁移的探针数。
        """
        session = _current()
        now = utcnow()
        transitions = 0

        # ACTIVE → OFFLINE（心跳超时，按各探针 report_period_s 判定）
        actives = session.execute(
            select(Probe).where(Probe.status == ST_ACTIVE)
        ).scalars().all()
        for probe in actives:
            deadline = 3 * max(int(probe.report_period_s or 60), int(probe.heartbeat_period_s or 30))
            base = probe.last_heartbeat_at
            missed_for = (now - base).total_seconds() if base is not None else deadline + 1
            if missed_for > deadline:
                probe.status = ST_OFFLINE
                probe.offline_since = now
                probe.consecutive_missed = (probe.consecutive_missed or 0) + 1
                probe.consecutive_ok = 0
                probe.updated_at = now
                transitions += 1
                record(
                    session,
                    event_code=EVT_PROBE_OFFLINE,
                    subject_type="PROBE",
                    subject_id=probe.public_id,
                    object_type="probe",
                    object_id=str(probe.probe_id),
                    detail={"missed_for_s": round(missed_for, 1), "period_s": deadline},
                    created_by="probe.offline_scan",
                )
        # OFFLINE 持续 miss 累计
        offlines = session.execute(
            select(Probe).where(Probe.status == ST_OFFLINE)
        ).scalars().all()
        for probe in offlines:
            probe.consecutive_missed = (probe.consecutive_missed or 0) + 1
            probe.updated_at = now
            transitions += 1  # 计数推进也计入本轮处理量

        # PENDING_REGISTER 一次性凭证过期 → EXPIRED（04 §10，凭扫描）
        pendings = session.execute(
            select(Probe).where(Probe.status == ST_PENDING)
        ).scalars().all()
        for probe in pendings:
            cred = probe_credential_row(session, int(probe.probe_id))
            if cred is not None and cred.consumed_at is None \
                    and cred.expires_at is not None and cred.expires_at < now:
                probe.status = ST_EXPIRED
                probe.updated_at = now
                transitions += 1
                record(
                    session,
                    event_code=EVT_PROBE_EXPIRED,
                    subject_type="PROBE",
                    subject_id=probe.public_id,
                    object_type="probe",
                    object_id=str(probe.probe_id),
                    created_by="probe.offline_scan",
                )
        return transitions

    # ------------------------------------------- SSH 直装（M4-22，紧急通道）

    def ssh_install(
        self, hosts: list[dict], *, arch: str, platform_base_url: str,
        environment: str = "prod", allow_unknown_host_key: bool = False,
        overwrite_config: bool = True, timeout_s: int = 180,
        operator: str = "system",
    ) -> dict:
        """登记 + SSH 直装（管理员显式触发的一次性动作）。

        - 先校验部署包可生成（缺二进制直接报错，不产生半成品登记）；
        - 每台主机独立登记（各自事务）并签发一次性注册令牌；
        - 凭据只从密钥库按 `credential_id` 解密，或本次请求一次性传入，不落库；
        - 返回结果不含密码/令牌。
        """
        from backend.core.modules.probe import bundle as bundle_mod
        from backend.core.modules.probe.remote_install import RemoteTarget, install_many, validate_host

        arch = (arch or "x86_64").strip().lower()
        # 生成一次部署包做前置校验（缺二进制/参数非法在这里失败）
        bundle_mod.build_bundle(bundle_mod.BundleSpec(
            arch=arch, platform_base_url=platform_base_url,
            environment=environment or "prod"))

        created: list[dict] = []
        targets: list[RemoteTarget] = []
        prepare_failures: list[dict] = []
        for index, raw in enumerate(hosts):
            name = str(raw.get("name") or raw.get("host") or "").strip()
            try:
                host = validate_host(str(raw.get("host") or ""))
                password = raw.get("password") or None
                if not password and raw.get("credential_id"):
                    password = IdentityService().inject_credential_by_id(
                        int(raw["credential_id"]))
                private_key = raw.get("private_key") or None
                if not password and not private_key:
                    raise ApiError("COMMON-0422", details={
                        "field": "password", "index": index,
                        "reason": "credential_or_password_required"})
                username = str(raw.get("username") or "root")
                port = int(raw.get("port") or 22)
                save_credential = bool(raw.get("save_credential", True))
                found = self._find_probe_by_host(host)
                if found is not None:
                    # 同一台服务器已有探针：复用记录、重签令牌，不再新建一条
                    prepared = self._prepare_reinstall(
                        int(found["probe_id"]), host=host, port=port,
                        username=username, password=password,
                        private_key=private_key, passphrase=raw.get("passphrase") or None,
                        sudo_password=raw.get("sudo_password") or None,
                        allow_unknown_host_key=bool(allow_unknown_host_key),
                        save_credential=save_credential, arch=arch,
                        platform_base_url=platform_base_url, operator=operator,
                    )
                    created_row = {
                        "probe_id": prepared["probe_id"],
                        "public_id": prepared["public_id"],
                        "register_token": prepared["token"],
                        "reused": True,
                    }
                else:
                    created_row = self.create_probe(
                        name[:128], host_ip=host, arch=arch,
                        report_period_s=int(raw.get("report_period_s") or 60),
                        token_ttl_s=raw.get("token_ttl_s"),
                        operator=operator,
                    )
                    created_row["reused"] = False
                    if save_credential and (password or private_key):
                        self.save_deploy_credential(
                            int(created_row["probe_id"]),
                            {
                                "host": host, "port": port, "username": username,
                                "password": password, "private_key": private_key,
                                "passphrase": raw.get("passphrase") or None,
                                "sudo_password": raw.get("sudo_password") or None,
                                "allow_unknown_host_key": bool(allow_unknown_host_key),
                            },
                            operator,
                        )
            except (ApiError, ValueError) as exc:
                code = exc.code if isinstance(exc, ApiError) else "COMMON-0422"
                message = exc.message if isinstance(exc, ApiError) else str(exc)
                prepare_failures.append({
                    "ok": False, "index": index, "name": name,
                    "host": raw.get("host"), "stage": "prepare",
                    "message": f"{code}: {message}",
                })
                continue
            created.append(created_row)
            targets.append(RemoteTarget(
                probe_id=created_row["probe_id"],
                public_id=created_row["public_id"],
                host=host,
                port=int(raw.get("port") or 22),
                username=username,
                password=password,
                private_key=private_key,
                passphrase=raw.get("passphrase") or None,
                sudo_password=raw.get("sudo_password") or (password if username != "root" else None),
                allow_unknown_host_key=bool(allow_unknown_host_key),
                timeout_s=int(timeout_s),
                token=created_row["register_token"],
                arch=arch,
                platform_base_url=platform_base_url,
                environment=environment or "prod",
                overwrite_config=bool(overwrite_config),
            ))

        results = install_many(targets) if targets else []
        by_probe = {r["probe_id"]: r for r in results}
        merged: list[dict] = []
        for row in created:
            result = by_probe.get(row["probe_id"], {})
            merged.append({
                "ok": bool(result.get("ok")),
                "probe_id": row["probe_id"],
                "public_id": row["public_id"],
                "reused": bool(row.get("reused")),
                "host": result.get("host"),
                "stage": result.get("stage", "unknown"),
                "message": result.get("message", ""),
                "check_output": result.get("check_output", ""),
            })
        merged.extend(prepare_failures)
        merged.sort(key=lambda r: (r.get("probe_id") or 0, r.get("index") or 0))

        succeeded = sum(1 for r in merged if r.get("ok"))
        summary = {
            "requested": len(hosts), "registered": len(created),
            "succeeded": succeeded, "failed": len(merged) - succeeded,
            "arch": arch, "results": merged,
        }
        try:
            record_standalone(
                event_code="probe_ssh_install",
                subject_type="PROBE",
                object_type="probe_batch",
                result="SUCCESS" if succeeded == len(hosts) else "PARTIAL",
                detail={
                    "operator": operator, "arch": arch,
                    "environment": environment or "prod",
                    "requested": len(hosts), "registered": len(created),
                    "succeeded": succeeded,
                    "hosts": [
                        {"host": r.get("host"), "ok": r.get("ok"),
                         "stage": r.get("stage")} for r in merged
                    ],
                },
                created_by=operator,
            )
        except Exception:  # noqa: BLE001 —— 审计失败不影响安装结果返回
            logger.warning("probe ssh_install audit write failed", exc_info=True)
        return summary

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _probe_or_404(session: Any, probe_id: int) -> Probe:
        probe = session.get(Probe, int(probe_id))
        if probe is None:
            raise ApiError("COMMON-0404", details={"probe_id": probe_id})
        return probe

    @staticmethod
    def _view(probe: Probe, *, has_deploy: bool = False) -> dict:
        """管理端视图：status 为库内状态，effective_status 按最近心跳实时判定。

        本地/未启用 beat 时库内状态可能长时间停在 ACTIVE；页面与操作以
        effective_status 为准，避免“早就没心跳却一直显示在线”。
        """
        now = utcnow()
        period = max(
            int(probe.report_period_s or 60), int(probe.heartbeat_period_s or 30), 5)
        deadline = OFFLINE_MISSED_PERIODS * period
        age: float | None = None
        if probe.last_heartbeat_at is not None:
            hb = probe.last_heartbeat_at
            if hb.tzinfo is None:  # 兼容早期无时区数据
                hb = hb.replace(tzinfo=timezone.utc)
            age = max(0.0, (now - hb).total_seconds())
        effective = probe.status
        if probe.status == ST_ACTIVE and (age is None or age > deadline):
            effective = ST_OFFLINE
        return {
            "probe_id": int(probe.probe_id),
            "public_id": probe.public_id,
            "name": probe.name,
            "host_identifier": probe.host_identifier,
            "host_ip": probe.host_ip,
            "arch": probe.arch,
            "agent_version": probe.agent_version,
            "status": probe.status,
            "effective_status": effective,
            "heartbeat_age_s": round(age, 1) if age is not None else None,
            "offline_deadline_s": deadline,
            "report_period_s": int(probe.report_period_s or 60),
            "heartbeat_period_s": int(probe.heartbeat_period_s or 30),
            "last_heartbeat_at": probe.last_heartbeat_at.isoformat() if probe.last_heartbeat_at else None,
            "offline_since": probe.offline_since.isoformat() if probe.offline_since else None,
            "consecutive_missed": int(probe.consecutive_missed or 0),
            "dropped_count_cumulative": int(probe.dropped_count_cumulative or 0),
            "latest_snapshot": probe.latest_snapshot_json,
            "snapshot_at": probe.snapshot_at.isoformat() if probe.snapshot_at else None,
            "has_deploy_credential": bool(has_deploy),
        }


def probe_credential_row(session: Any, probe_id: int) -> ProbeCredential | None:
    """取探针当前激活/最近一条凭证（重签后旧行 revoked，新行为最新）。"""
    return session.execute(
        select(ProbeCredential)
        .where(ProbeCredential.probe_id == probe_id)
        .order_by(ProbeCredential.credential_id.desc())
        .limit(1)
    ).scalar_one_or_none()
