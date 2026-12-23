"""business/datasource：数据源连接器（M1-DS-01；方案 §9/§10.3、02 §11 EgressGuard）。

- CRUD：保存 HTTP 数据源时先 EgressGuard.check_url（默认拒绝回环/私网，
  purpose 允许网段放行）；拒绝 DS-1002，详细原因仅审计不外漏。
- test_connection：HTTP 经 EgressGuard.client GET；非 2xx/异常统一
  "目标不可达或不被允许"（DS-1002），last_test_at/result 登记 + 审计。
- preview：HTTP JSON 取样 ≤20 行 + 脱敏（字段名匹配
  password/token/secret/key 的值打码）；TABLE 连接器 TODO M1-DS-02。
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import socket
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.core.modules.assistant.service import AssistantService
from backend.core.modules.audit.service import AuditRecorder
from backend.core.modules.datasource.models import (
    Datasource,
    DatasourceSyncState,
    SqlQueryTemplate,
)
from backend.core.modules.datasource.sql_templates import (
    DEFAULT_MAX_ROWS,
    DEFAULT_TIMEOUT_S,
    FREE_QUERY_MAX_ROWS_CAP,
    FREE_QUERY_TIMEOUT_CAP,
    MAX_ROWS_LIMIT,
    MAX_TIMEOUT_S,
    assert_table_allowed,
    bind_params,
    is_table_allowed,
    mask_result_row,
    validate_free_sql,
    validate_template_definition,
)
from backend.settings import get_settings
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.free_query_policy import (
    DEFAULT_GLOBAL_FREE_QUERY,
    MAX_BLOCKED_TABLES,
    merge_effective_policy,
)
from backend.shared.persistence.base import guarded_update
from backend.shared.security.egress import EgressDenied, EgressGuard, guard_from_settings

logger = logging.getLogger(__name__)

UNIFIED_DENY_MSG = "目标不可达或不被允许"
PREVIEW_MAX_ROWS = 20
HTTP_TIMEOUT_S = 10.0
TABLE_PROBE_TIMEOUT_S = 5
OBJECT_PROBE_TIMEOUT_S = 5
SENSITIVE_KEY_RE = re.compile(r"(password|token|secret|key)", re.IGNORECASE)
MASK = "******"
TABLE_DRIVERS = ("postgresql", "kingbase", "mysql", "dameng")
TEMPLATE_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
TEMPLATE_STATUSES = ("DRAFT", "ENABLED", "DISABLED")

# 数据源「出站策略」受控目录（02 §11 规则 3 的两种口径）。
# purpose 值是 EgressGuard 允许列表的键，必须与 OPS_EGRESS_PRIVATE_ALLOW 一致；
# 中文标签只在前端展示，不做任何自动翻译，避免「看起来允许、实际被拒」。
EGRESS_POLICIES: tuple[tuple[str, str, str], ...] = (
    ("DATASOURCE", "允许出站（默认）", "允许访问公网目标；内网目标按管理员登记的网段放行。"),
    ("DATASOURCE_PUBLIC", "仅允许公网目标", "拒绝全部内网地址，只允许公网可达的目标。"),
)
DEFAULT_EGRESS_PURPOSE = "DATASOURCE"

# M3-01 增量同步：复合游标（更新时间+主键）与全量对比
SYNC_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SYNC_DEFAULT_PAGE = 200
SYNC_MAX_PAGE = 1000
SYNC_SUPPORTED_DRIVERS = ("postgresql", "kingbase", "mysql")


def _guard() -> EgressGuard:
    """按配置构造 EgressGuard。"""
    return guard_from_settings()


def mask_row(row: dict[str, Any]) -> dict[str, Any]:
    """脱敏：字段名命中 password/token/secret/key → 值打码。"""
    return {
        k: (MASK if isinstance(v, str) and SENSITIVE_KEY_RE.search(k) else v)
        for k, v in row.items()
    }


FREE_QUERY_GLOBAL_HINT = (
    "请前往「智能体配置」→「允许智能体自主查询（只读）」开启全局开关"
)


def free_query_policy(
    ds: Datasource, *, global_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """有效自主查询策略 = 全局策略 + 旧数据源 `params_json.free_query` 兼容合并。

    - enabled 仅取全局（旧 enabled 运行期忽略；缺省用全局默认开启值）；
    - 旧 blocked_tables 与全局取并集（忽略旧无效项、大小写不敏感去重）；
    - max_rows/timeout_s 取全局与旧有效值的较小值并收敛到上限。
    """
    global_cfg = global_policy if global_policy is not None else DEFAULT_GLOBAL_FREE_QUERY
    legacy = (ds.params_json or {}).get("free_query")
    return merge_effective_policy(
        global_cfg, legacy if isinstance(legacy, dict) else None)


def _check_alert_pull_params(cfg: Any) -> None:
    """校验 params_json.alert_pull（TABLE 数据源定时拉取告警的配置）。"""
    if cfg is None:
        return
    if not isinstance(cfg, dict):
        raise ApiError("COMMON-0422", details={
            "field": "params_json.alert_pull", "reason": "must_be_object"})
    enabled = cfg.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ApiError("COMMON-0422", details={
            "field": "params_json.alert_pull.enabled", "reason": "must_be_bool"})
    if not enabled:
        return
    source_code = str(cfg.get("source_code") or "").strip()
    if not source_code or len(source_code) > 64:
        raise ApiError("COMMON-0422", details={
            "field": "params_json.alert_pull.source_code", "reason": "required"})
    sql = str(cfg.get("sql") or "").strip()
    if not sql:
        raise ApiError("COMMON-0422", details={
            "field": "params_json.alert_pull.sql", "reason": "required"})
    mapping = cfg.get("mapping") or {}
    if not isinstance(mapping, dict):
        raise ApiError("COMMON-0422", details={
            "field": "params_json.alert_pull.mapping", "reason": "must_be_object"})
    allowed = {"delivery_key", "alert_type", "occurred_at", "environment",
               "asset_key", "is_recovery", "message"}
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ApiError("COMMON-0422", details={
            "field": "params_json.alert_pull.mapping", "reason": "unknown_keys",
            "unknown": unknown, "allowed": sorted(allowed)})
    for key, value in mapping.items():
        if not isinstance(value, str) or not value.strip():
            raise ApiError("COMMON-0422", details={
                "field": f"params_json.alert_pull.mapping.{key}",
                "reason": "column_name_required"})
    try:
        limit = int(cfg.get("batch_limit") or 200)
    except (TypeError, ValueError):
        limit = 0
    if not 1 <= limit <= FREE_QUERY_MAX_ROWS_CAP:
        raise ApiError("COMMON-0422", details={
            "field": "params_json.alert_pull.batch_limit",
            "allowed": [1, FREE_QUERY_MAX_ROWS_CAP]})


def _check_free_query_params(cfg: Any) -> None:
    """校验 params_json.free_query 旧结构（TABLE 数据源创建/更新共用）。

    兼容旧客户端：仍校验旧字段形状，但 `enabled` 在运行期已被忽略，
    实际总闸只看全局策略（assistant_global_config.free_query）。
    """
    if cfg is None:
        return
    if not isinstance(cfg, dict):
        raise ApiError("COMMON-0422", details={
            "field": "params_json.free_query", "reason": "must_be_object"})
    enabled = cfg.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ApiError("COMMON-0422", details={
            "field": "params_json.free_query.enabled", "reason": "must_be_bool"})
    blocked = cfg.get("blocked_tables", [])
    if not isinstance(blocked, list) or len(blocked) > MAX_BLOCKED_TABLES:
        raise ApiError("COMMON-0422", details={
            "field": "params_json.free_query.blocked_tables", "reason": "must_be_list"})
    for item in blocked:
        if not isinstance(item, str) or not item.strip() or len(item) > 128:
            raise ApiError("COMMON-0422", details={
                "field": "params_json.free_query.blocked_tables",
                "reason": "invalid_identifier"})
    for key, cap in (("max_rows", FREE_QUERY_MAX_ROWS_CAP),
                     ("timeout_s", FREE_QUERY_TIMEOUT_CAP)):
        if key not in cfg:
            continue
        raw_value = cfg[key]
        if isinstance(raw_value, bool):
            raise ApiError("COMMON-0422", details={
                "field": f"params_json.free_query.{key}",
                "reason": "not_integer"})
        try:
            value = int(raw_value)
        except (TypeError, ValueError) as exc:
            raise ApiError("COMMON-0422", details={
                "field": f"params_json.free_query.{key}",
                "reason": "not_integer"}) from exc
        if not 1 <= value <= cap:
            raise ApiError("COMMON-0422", details={
                "field": f"params_json.free_query.{key}",
                "allowed": [1, cap]})


def _rows_from_payload(payload: Any, row_path: str | None) -> list[dict]:
    """从 JSON 提取行列表：顶层 list，或按 row_path（点路径）下钻。"""
    data = payload
    if row_path:
        for part in row_path.split("."):
            if isinstance(data, dict):
                data = data.get(part)
            else:
                break
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        data = data["items"]
    if not isinstance(data, list):
        return []
    return [r for r in data if isinstance(r, dict)]


class DataSourceService:
    """数据源域 Service（Router / worker 只经本类）。"""

    # ── 出站策略目录 ───────────────────────────────────────────────────────
    @staticmethod
    def egress_options() -> list[dict]:
        """返回可选「出站策略」：中文标签 + purpose 值 + 当前实际放行的私网段。

        私网段取自当前进程配置（OPS_EGRESS_PRIVATE_ALLOW），因此前端能如实提示
        「该策略能否到达 192.168.x.x」，不需要前端猜规则。
        """
        guard = _guard()
        options: list[dict] = []
        for value, label, description in EGRESS_POLICIES:
            nets = guard.allowed_private_networks(value)
            if guard.is_public_only(value):
                detail = description
            elif nets:
                detail = f"{description}当前放行网段：{', '.join(nets)}。"
            else:
                detail = (
                    f"{description}当前未放行任何内网网段，内网目标会被拒绝；"
                    "如需访问内网，请联系管理员在 OPS_EGRESS_PRIVATE_ALLOW 中登记该网段。"
                )
            options.append({
                "value": value,
                "label": label,
                "description": detail,
                "private_networks": nets,
                "public_only": guard.is_public_only(value),
                "is_default": value == DEFAULT_EGRESS_PURPOSE,
            })
        return options

    # ── 数据范围（DATASOURCE 授权维度）────────────────────────────────────
    @staticmethod
    def visible_scope(session: Any, user_id: int) -> list[int] | None:
        """当前用户的 DATASOURCE 数据范围：None=通配全部，[]=无可见数据源。"""
        from backend.core.modules.authorization.service import AuthorizationService

        return AuthorizationService.explicit_resource_scope(session, user_id, "DATASOURCE")

    @classmethod
    def assert_visible(cls, session: Any, user_id: int, datasource_id: int) -> None:
        """单条资源守卫：越出数据范围抛 AUTH-1403（与列表过滤同口径）。"""
        scope = cls.visible_scope(session, user_id)
        if scope is not None and int(datasource_id) not in scope:
            raise ApiError("AUTH-1403", details={
                "reason": "datasource_scope", "datasource_id": int(datasource_id)})

    # ── CRUD ───────────────────────────────────────────────────────────────
    @staticmethod
    def list_datasources(
        session: Any, *, page: int = 1, page_size: int = 20,
        allowed_ids: list[int] | None = None,
    ) -> dict:
        cond = []
        if allowed_ids is not None:
            ids = [int(i) for i in allowed_ids]
            if not ids:
                return {"items": [], "page": page, "page_size": page_size, "total": 0}
            cond.append(Datasource.datasource_id.in_(ids))
        total = session.execute(
            select(func.count()).select_from(Datasource).where(*cond)
        ).scalar_one()
        rows = session.execute(
            select(Datasource).where(*cond).order_by(Datasource.datasource_id)
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return {"items": rows, "page": page, "page_size": page_size, "total": int(total)}

    @staticmethod
    def get(session: Any, datasource_id: int) -> Datasource:
        ds = session.get(Datasource, int(datasource_id))
        if ds is None:
            raise ApiError("COMMON-0404", details={"datasource_id": datasource_id})
        return ds

    @classmethod
    def create(cls, session: Any, *, name: str, type_: str, params: dict,
               egress_purpose: str = "DATASOURCE", credential_ref: int | None = None,
               created_by: str = "api") -> Datasource:
        if type_ not in ("TABLE", "HTTP", "OBJECT"):
            raise ApiError("COMMON-0422", details={
                "field": "type", "allowed": ["TABLE", "HTTP", "OBJECT"]})
        if type_ == "HTTP":
            cls._check_http_params(session, params, egress_purpose, actor=created_by)
        elif type_ == "OBJECT":
            cls._check_object_params(params, egress_purpose, actor=created_by)
        else:
            cls._check_table_params(params, egress_purpose, actor=created_by)
        ds = Datasource(
            public_id=new_public_id(), name=name, type=type_, params_json=params,
            credential_ref=credential_ref, egress_purpose=egress_purpose,
            status="ACTIVE", created_by=created_by,
        )
        session.add(ds)
        session.flush()
        AuditRecorder.record(
            session, event_code="DATASOURCE_CREATE",
            object_type="datasource", object_id=str(ds.datasource_id),
            detail={"name": name, "type": type_}, created_by=created_by,
        )
        return ds

    @classmethod
    def update(cls, session: Any, datasource_id: int, *, values: dict,
               expected_revision: int, updated_by: str = "api") -> Datasource:
        ds = cls.get(session, datasource_id)
        raw_params = values.get("params_json")
        if "params_json" in values and isinstance(raw_params, dict):
            if "free_query" in raw_params and raw_params["free_query"] is None:
                # 显式清除语义：PATCH/PUT 传入 free_query=null 时从保存结果移除该键，
                # 让管理员可通过正式 API 清理旧阻断/上限配置；其余 params 键保持不变。
                cleaned = {k: v for k, v in raw_params.items()
                           if k != "free_query"}
                values = {**values, "params_json": cleaned}
                raw_params = cleaned
            elif (isinstance(ds.params_json, dict)
                  and "free_query" not in raw_params
                  and "free_query" in ds.params_json):
                # 旧客户端编辑 TABLE 数据源时可能不回传 free_query：原样保留旧值，
                # 避免一次普通编辑把历史阻断表/上限兼容配置丢掉；显式传入对象则按传入值保存。
                preserved = dict(raw_params)
                preserved["free_query"] = copy.deepcopy(
                    ds.params_json.get("free_query"))
                values = {**values, "params_json": preserved}
                raw_params = preserved
        recheck = values.get("params_json") is not None or "egress_purpose" in values
        params = values.get("params_json", ds.params_json)
        if recheck and ds.type == "HTTP":
            cls._check_http_params(session, params,
                                   values.get("egress_purpose", ds.egress_purpose),
                                   actor=updated_by)
        if recheck and ds.type == "TABLE":
            cls._check_table_params(params,
                                    values.get("egress_purpose", ds.egress_purpose),
                                    actor=updated_by)
        if recheck and ds.type == "OBJECT":
            cls._check_object_params(params,
                                     values.get("egress_purpose", ds.egress_purpose),
                                     actor=updated_by)
        allowed = {k: v for k, v in values.items() if k in (
            "name", "params_json", "credential_ref", "egress_purpose", "status",
            "sync_cursor_json",
        )}
        guarded_update(session, Datasource, datasource_id, expected_revision, allowed)
        session.flush()
        AuditRecorder.record(
            session, event_code="DATASOURCE_UPDATE",
            object_type="datasource", object_id=str(datasource_id),
            detail={"fields": sorted(allowed)}, created_by=updated_by,
        )
        session.flush()
        return cls.get(session, datasource_id)

    @staticmethod
    def delete(session: Any, datasource_id: int, *, deleted_by: str = "api") -> None:
        ds = DataSourceService.get(session, datasource_id)
        AuditRecorder.record(
            session, event_code="DATASOURCE_DELETE",
            object_type="datasource", object_id=str(datasource_id),
            detail={"name": ds.name}, created_by=deleted_by,
        )
        from backend.core.modules.authorization.service import AuthorizationService
        AuthorizationService.purge_resource_grants(session, "DATASOURCE", datasource_id, operator=deleted_by)
        session.delete(ds)
        session.flush()

    # ── 连通性 / 预览 ──────────────────────────────────────────────────────
    @classmethod
    def test_connection(cls, session: Any, datasource_id: int, *, actor: str = "api") -> dict:
        """已保存数据源连通性：HTTP / TABLE / OBJECT 三类真实探测。

        HTTP 经 EgressGuard.client GET；TABLE 建连后执行 SELECT 1；OBJECT 走 MinIO SDK。
        失败统一 DS-1002 文案，细节只进审计。last_test_at/result 与审计走 REQUIRES_NEW。
        """
        ds = cls.get(session, datasource_id)
        ok, reason = _probe_target(
            ds.type, ds.params_json or {}, ds.credential_ref,
            ds.egress_purpose or "DATASOURCE",
        )
        cls._persist_test_result(ds.datasource_id, ok, reason, actor=actor)
        if not ok:
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG)  # 细节只留审计
        return {"datasource_id": datasource_id, "result": "OK"}

    @classmethod
    def test_params(
        cls, session: Any, *, type_: str, params: dict,
        credential_ref: int | None = None, egress_purpose: str = "DATASOURCE",
        actor: str = "api",
    ) -> dict:
        """未保存即测试（存前验证）：不落 datasource、不写 last_test_*，返回测试结果。

        参数校验与建连前检查复用 create/update 同一套规则（含 EgressGuard 与平台主库拒绝），
        避免"能测试但存不进去"或反之。失败返回 ok=false + 统一文案，供表单即时反馈。
        """
        started = time.monotonic()
        ok, message = False, ""
        purpose = egress_purpose or "DATASOURCE"
        try:
            if type_ == "HTTP":
                cls._check_http_params(session, params or {}, purpose, actor=actor)
            elif type_ == "OBJECT":
                cls._check_object_params(params or {}, purpose, actor=actor)
            elif type_ == "TABLE":
                cls._check_table_params(params or {}, purpose, actor=actor)
            else:
                raise ApiError("COMMON-0422", details={
                    "field": "type", "allowed": ["TABLE", "HTTP", "OBJECT"]})
            ok, reason = _probe_target(type_, params or {}, credential_ref, purpose)
            message = "连接成功" if ok else _reason_text(reason)
        except ApiError as exc:
            message = exc.message
        except Exception as exc:  # noqa: BLE001 —— 试连失败不外泄内部细节
            logger.warning("dryrun connect failed type=%s: %s", type_, type(exc).__name__)
            message = UNIFIED_DENY_MSG
        latency = int((time.monotonic() - started) * 1000)
        AuditRecorder.record_standalone(
            event_code="DATASOURCE_TEST_DRYRUN",
            object_type="datasource",
            result="SUCCESS" if ok else "DENIED",
            detail={"type": type_, "message": message, "latency_ms": latency},
            created_by=actor,
        )
        return {"ok": ok, "latency_ms": latency, "message": message}

    @staticmethod
    def _persist_test_result(datasource_id: int, ok: bool, reason: str, *, actor: str) -> None:
        """测试结果登记（REQUIRES_NEW）：失败异常不回滚登记与审计。"""
        from backend.shared.persistence import transactional as tx

        result = "OK" if ok else "FAILED"

        @tx("REQUIRES_NEW")
        def _run() -> None:
            from backend.shared.persistence.base import current_session

            s = current_session()
            cur = s.get(Datasource, datasource_id)
            guarded_update(s, Datasource, datasource_id, cur.revision, {
                "last_test_at": utcnow(), "last_test_result": result,
            })
            AuditRecorder.record(
                s, event_code="DATASOURCE_TEST",
                object_type="datasource", object_id=str(datasource_id),
                result=result, detail={"reason": reason}, created_by=actor,
            )

        _run()

    @classmethod
    def preview(cls, session: Any, datasource_id: int, *, row_path: str | None = None,
                actor: str = "api") -> dict:
        """HTTP JSON 取样 ≤20 行 + 脱敏；TABLE 连接器 M1-DS-02。

        连接器预览不经过智能体自主查询全局开关，不受其影响。
        """
        ds = cls.get(session, datasource_id)
        if ds.type != "HTTP":
            raise ApiError("COMMON-0501", details={"resource": "datasource.preview(TABLE)"})
        url = str((ds.params_json or {}).get("url", ""))
        try:
            with _guard().client(purpose=ds.egress_purpose, timeout_s=HTTP_TIMEOUT_S) as client:
                resp = client.get(url)
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"non-2xx: {resp.status_code}")
            payload = resp.json()
        except EgressDenied as exc:
            AuditRecorder.record_standalone(
                event_code="DATASOURCE_PREVIEW_DENIED",
                object_type="datasource", object_id=str(datasource_id),
                detail={"reason": exc.reason}, created_by=actor,
            )
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None
        except Exception as exc:  # noqa: BLE001
            logger.info("datasource preview failed ds=%s: %s", datasource_id, exc)
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None
        rows = _rows_from_payload(payload, row_path or (ds.params_json or {}).get("row_path"))[:PREVIEW_MAX_ROWS]
        return {
            "datasource_id": datasource_id,
            "columns": sorted({c for r in rows for c in r}),
            "rows": [mask_row(r) for r in rows],
            "row_count": len(rows),
        }

    # ── 增量同步（M3-01；03 §7.1、04 §14）───────────────────────────────
    @classmethod
    def list_sync_states(cls, session: Any, datasource_id: int) -> list[DatasourceSyncState]:
        """列出数据源的全部同步流水位（按 stream_key 排序）。"""
        cls.get(session, datasource_id)
        return list(session.execute(
            select(DatasourceSyncState)
            .where(DatasourceSyncState.datasource_id == int(datasource_id))
            .order_by(DatasourceSyncState.stream_key)
        ).scalars().all())

    @classmethod
    def sync_incremental(
        cls, session: Any, datasource_id: int, *,
        stream_key: str | None = None, actor: str = "api",
    ) -> dict:
        """拉取一次增量并推进复合游标；失败保留原水位（04 §14）。

        配置在 `params_json.sync`：
        - HTTP：`cursor_fields`（如 ["updated_at","id"]）+ `row_path`；游标值作为
          同名查询参数、`limit=page_size` 传给源；无 cursor_fields 时全量对比。
        - TABLE：`table`（可 `schema.table`）+ `cursor_fields`；按
          `(字段1, 字段2) > (值1, 值2) ORDER BY ... LIMIT` 拉取。
        响应 `{rows_sampled, next_cursor, advanced, changed, ...}`。
        """
        ds = cls.get(session, datasource_id)
        if ds.status != "ACTIVE":
            raise ApiError("DS-1001", details={"reason": "datasource_not_active"})
        sync_cfg = (ds.params_json or {}).get("sync") or {}
        if not isinstance(sync_cfg, dict):
            raise ApiError("COMMON-0422", details={"field": "params_json.sync"})
        key = str(stream_key or sync_cfg.get("stream_key") or "default")[:64]
        fields = cls._validate_cursor_fields(sync_cfg.get("cursor_fields") or [])
        page_size = int(sync_cfg.get("page_size") or SYNC_DEFAULT_PAGE)
        if not 1 <= page_size <= SYNC_MAX_PAGE:
            raise ApiError("COMMON-0422", details={
                "field": "params_json.sync.page_size",
                "allowed": [1, SYNC_MAX_PAGE]})

        state = cls._sync_state(session, ds.datasource_id, key, actor)
        previous = state.cursor_json or {}
        cursor = previous.get("cursor") or {}
        started = time.monotonic()
        if ds.type == "HTTP":
            result = cls._sync_http(ds, sync_cfg, fields, cursor, previous, page_size)
        else:
            result = cls._sync_table(ds, sync_cfg, fields, cursor, previous, page_size)

        doc = dict(previous)
        doc["cursor"] = result["next_cursor"]
        doc["digest"] = result["digest"]
        doc["last_row_count"] = result["rows_sampled"]
        state.cursor_json = doc
        state.revision = int(state.revision or 1) + 1
        state.last_success_at = utcnow()
        state.updated_at = utcnow()
        state.updated_by = actor
        session.flush()

        duration_ms = int((time.monotonic() - started) * 1000)
        AuditRecorder.record(
            session, event_code="DATASOURCE_SYNC",
            object_type="datasource", object_id=str(datasource_id),
            detail={"stream_key": key, "mode": result["mode"],
                    "rows": result["rows_sampled"], "advanced": result["advanced"],
                    "changed": result["changed"], "duration_ms": duration_ms},
            created_by=actor,
        )
        return {
            "datasource_id": int(datasource_id),
            "stream_key": key,
            "mode": result["mode"],
            "rows_sampled": result["rows_sampled"],
            "cursor_before": cursor,
            "next_cursor": result["next_cursor"],
            "advanced": result["advanced"],
            "changed": result["changed"],
            "revision": int(state.revision),
            "last_success_at": state.last_success_at,
            "duration_ms": duration_ms,
        }

    @classmethod
    def _sync_http(
        cls, ds: Datasource, sync_cfg: dict, fields: list[str], cursor: dict,
        previous: dict, page_size: int,
    ) -> dict:
        url = str(sync_cfg.get("url") or (ds.params_json or {}).get("url") or "")
        if not url:
            raise ApiError("COMMON-0422", details={
                "field": "params_json.sync.url", "reason": "required"})
        params: dict[str, Any] = {
            f: _jsonable(cursor[f]) for f in fields if cursor.get(f) is not None
        }
        params["limit"] = page_size
        try:
            with _guard().client(purpose=ds.egress_purpose, timeout_s=HTTP_TIMEOUT_S) as client:
                resp = client.get(url, params=params)
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"non-2xx: {resp.status_code}")
            payload = resp.json()
        except EgressDenied as exc:
            AuditRecorder.record_standalone(
                event_code="DATASOURCE_SYNC_DENIED", object_type="datasource",
                object_id=str(ds.datasource_id), detail={"reason": exc.reason},
                created_by="datasource.sync",
            )
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None
        except Exception as exc:  # noqa: BLE001 — 统一对外文案，细节只留日志
            logger.info("datasource sync failed ds=%s: %s", ds.datasource_id, exc)
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None

        rows = _rows_from_payload(
            payload, sync_cfg.get("row_path") or (ds.params_json or {}).get("row_path"),
        )[:page_size]
        return _sync_result(rows, fields, cursor, previous, page_size)

    @classmethod
    def _sync_table(
        cls, ds: Datasource, sync_cfg: dict, fields: list[str], cursor: dict,
        previous: dict, page_size: int,
    ) -> dict:
        params = ds.params_json or {}
        driver = str(params.get("driver") or "postgresql").lower()
        if driver not in SYNC_SUPPORTED_DRIVERS:
            raise ApiError("COMMON-0501", details={
                "resource": f"datasource.sync({driver})",
                "reason": "sync_driver_not_supported"})
        table = str(sync_cfg.get("table") or "")
        if not table:
            raise ApiError("COMMON-0422", details={
                "field": "params_json.sync.table", "reason": "required"})
        sql, bound = _build_table_sync_sql(table, fields, cursor, page_size)
        raw = _execute_table_query(
            ds, sql, tuple(bound),
            int(sync_cfg.get("timeout_s") or DEFAULT_TIMEOUT_S), page_size,
        )
        return _sync_result(raw["rows"][:page_size], fields, cursor, previous, page_size)

    @staticmethod
    def _validate_cursor_fields(fields: Any) -> list[str]:
        if fields is None:
            return []
        if not isinstance(fields, list) or len(fields) > 2:
            raise ApiError("COMMON-0422", details={
                "field": "params_json.sync.cursor_fields",
                "reason": "must_be_list_of_max_2"})
        out: list[str] = []
        for field in fields:
            name = str(field)
            if not SYNC_IDENT_RE.match(name):
                raise ApiError("COMMON-0422", details={
                    "field": "params_json.sync.cursor_fields",
                    "reason": f"invalid_identifier:{name}"})
            if name in out:
                raise ApiError("COMMON-0422", details={
                    "field": "params_json.sync.cursor_fields",
                    "reason": f"duplicate:{name}"})
            out.append(name)
        return out

    @staticmethod
    def _sync_state(
        session: Any, datasource_id: int, stream_key: str, actor: str,
    ) -> DatasourceSyncState:
        stmt = select(DatasourceSyncState).where(
            DatasourceSyncState.datasource_id == int(datasource_id),
            DatasourceSyncState.stream_key == stream_key,
        )
        state = session.execute(stmt).scalars().first()
        if state is not None:
            return state
        state = DatasourceSyncState(
            datasource_id=int(datasource_id), stream_key=stream_key,
            cursor_json={}, revision=1, created_by=actor, updated_by=actor,
        )
        session.add(state)
        try:
            with session.begin_nested():
                session.flush()
        except IntegrityError:  # 并发首次同步 → 读回已存在行
            state = session.execute(stmt).scalars().one()
        return state

    # ── 内部 ───────────────────────────────────────────────────────────────
    @staticmethod
    def _check_http_params(session: Any, params: dict, purpose: str, *, actor: str) -> None:
        url = str(params.get("url", ""))
        if not url:
            raise ApiError("COMMON-0422", details={"field": "params_json.url"})
        try:
            _guard().check_url(url, purpose=purpose or "DATASOURCE")
        except EgressDenied as exc:
            AuditRecorder.record_standalone(
                event_code="DATASOURCE_EGRESS_DENIED",
                object_type="datasource", detail={"reason": exc.reason},
                created_by=actor,
            )
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None

    @staticmethod
    def _check_table_params(params: dict, purpose: str, *, actor: str) -> None:
        """TABLE 连接参数校验：必填项、驱动白名单、禁明文凭据、出站/主库校验。"""
        values = params or {}
        missing = [k for k in ("host", "port", "database", "user")
                   if values.get(k) in (None, "")]
        if missing:
            raise ApiError("COMMON-0422", details={
                "field": "params_json", "missing": missing})
        driver = str(values.get("driver") or "postgresql").lower()
        if driver not in TABLE_DRIVERS:
            raise ApiError("COMMON-0422", details={
                "field": "params_json.driver", "allowed": sorted(TABLE_DRIVERS)})
        for key in ("password", "secret", "token", "api_key"):
            if key in values:
                raise ApiError("COMMON-0422", details={
                    "field": f"params_json.{key}",
                    "reason": "plaintext_credential_not_allowed",
                })
        try:
            port = int(values["port"])
        except (TypeError, ValueError) as exc:
            raise ApiError("COMMON-0422", details={
                "field": "params_json.port", "reason": "not_integer"}) from exc
        _check_free_query_params(values.get("free_query"))
        _check_alert_pull_params(values.get("alert_pull"))
        _assert_not_platform_db(values)
        try:
            _guard().check_host(str(values["host"]), port,
                                purpose=purpose or "DATASOURCE")
        except EgressDenied as exc:
            AuditRecorder.record_standalone(
                event_code="DATASOURCE_EGRESS_DENIED",
                object_type="datasource", detail={"reason": exc.reason},
                created_by=actor,
            )
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None

    @staticmethod
    def _check_object_params(params: dict, purpose: str, *, actor: str) -> None:
        """对象存储（MinIO/S3）参数校验：endpoint 必填、禁明文密钥、EgressGuard 校验。"""
        values = params or {}
        endpoint = str(values.get("endpoint") or values.get("url") or "")
        if not endpoint:
            raise ApiError("COMMON-0422", details={"field": "params_json.endpoint"})
        for key in ("secret_key", "secret", "password"):
            if key in values:
                raise ApiError("COMMON-0422", details={
                    "field": f"params_json.{key}",
                    "reason": "plaintext_credential_not_allowed",
                })
        try:
            _guard().check_url(endpoint, purpose=purpose or "DATASOURCE")
        except EgressDenied as exc:
            AuditRecorder.record_standalone(
                event_code="DATASOURCE_EGRESS_DENIED",
                object_type="datasource", detail={"reason": exc.reason},
                created_by=actor,
            )
            raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None

    # ── SQL 模板 CRUD（M2-AG-06；/sql-templates）──────────────────────────
    @staticmethod
    def list_templates(session: Any, *, status: str | None = None,
                       page: int = 1, page_size: int = 20,
                       allowed_ids: list[int] | None = None) -> dict:
        stmt = select(SqlQueryTemplate)
        count_stmt = select(func.count()).select_from(SqlQueryTemplate)
        if status:
            stmt = stmt.where(SqlQueryTemplate.status == status)
            count_stmt = count_stmt.where(SqlQueryTemplate.status == status)
        if allowed_ids is not None:
            ids = [int(i) for i in allowed_ids]
            if not ids:
                return {"items": [], "page": page, "page_size": page_size, "total": 0}
            stmt = stmt.where(SqlQueryTemplate.datasource_id.in_(ids))
            count_stmt = count_stmt.where(SqlQueryTemplate.datasource_id.in_(ids))
        total = session.execute(count_stmt).scalar_one()
        rows = session.execute(
            stmt.order_by(SqlQueryTemplate.template_id)
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return {"items": rows, "page": page, "page_size": page_size,
                "total": int(total)}

    @classmethod
    def get_template(cls, session: Any, code: str, *,
                     require_enabled: bool = False) -> SqlQueryTemplate:
        row = session.execute(
            select(SqlQueryTemplate).where(SqlQueryTemplate.code == str(code))
        ).scalar_one_or_none()
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "sql_template", "code": code})
        if require_enabled and row.status != "ENABLED":
            raise ApiError("COMMON-0404", details={
                "resource": "sql_template", "code": code,
                "reason": f"not_enabled:{row.status}"})
        return row

    @classmethod
    def create_template(
        cls, session: Any, *, code: str, datasource_id: int, sql_text: str,
        params_schema_json: dict | None = None, max_rows: int = DEFAULT_MAX_ROWS,
        timeout_s: int = DEFAULT_TIMEOUT_S, mask_columns_json: list | None = None,
        status: str = "DRAFT", created_by: str = "api",
    ) -> SqlQueryTemplate:
        """保存模板：SQL 单条 SELECT + JSON Schema + 数据源为 TABLE/非平台主库。"""
        cls._validate_template_fields(
            code=code, sql_text=sql_text, params_schema_json=params_schema_json,
            max_rows=max_rows, timeout_s=timeout_s,
            mask_columns_json=mask_columns_json, status=status,
        )
        ds = cls.get(session, int(datasource_id))
        if ds.type != "TABLE":
            raise ApiError("COMMON-0422", details={
                "field": "datasource_id", "reason": "must_be_table_datasource"})
        _assert_not_platform_db(ds.params_json or {})
        validate_template_definition(sql_text, params_schema_json or {})
        row = SqlQueryTemplate(
            public_id=new_public_id(), code=str(code), datasource_id=int(datasource_id),
            sql_text=str(sql_text).strip(), params_schema_json=params_schema_json or {},
            max_rows=int(max_rows), timeout_s=int(timeout_s),
            mask_columns_json=list(mask_columns_json or []), status=status,
            created_by=created_by, updated_by=created_by,
        )
        session.add(row)
        session.flush()
        AuditRecorder.record(
            session, event_code="DATASOURCE_SQL_TEMPLATE_CREATE",
            object_type="sql_query_template", object_id=str(row.template_id),
            detail={"code": row.code, "datasource_id": row.datasource_id,
                    "status": row.status}, created_by=created_by,
        )
        return row

    @classmethod
    def update_template(
        cls, session: Any, code: str, *, values: dict, expected_revision: int,
        updated_by: str = "api",
    ) -> SqlQueryTemplate:
        current = cls.get_template(session, code)
        allowed = {k: v for k, v in values.items() if k in (
            "sql_text", "params_schema_json", "max_rows", "timeout_s",
            "mask_columns_json", "status", "datasource_id",
        )}
        merged = {
            "code": current.code,
            "sql_text": allowed.get("sql_text", current.sql_text),
            "params_schema_json": allowed.get(
                "params_schema_json", current.params_schema_json),
            "max_rows": allowed.get("max_rows", current.max_rows),
            "timeout_s": allowed.get("timeout_s", current.timeout_s),
            "mask_columns_json": allowed.get(
                "mask_columns_json", current.mask_columns_json),
            "status": allowed.get("status", current.status),
        }
        cls._validate_template_fields(**merged)
        datasource_id = int(allowed.get("datasource_id", current.datasource_id))
        ds = cls.get(session, datasource_id)
        if ds.type != "TABLE":
            raise ApiError("COMMON-0422", details={
                "field": "datasource_id", "reason": "must_be_table_datasource"})
        _assert_not_platform_db(ds.params_json or {})
        validate_template_definition(merged["sql_text"], merged["params_schema_json"])
        allowed["datasource_id"] = datasource_id
        guarded_update(session, SqlQueryTemplate, current.template_id,
                       expected_revision, allowed)
        AuditRecorder.record(
            session, event_code="DATASOURCE_SQL_TEMPLATE_UPDATE",
            object_type="sql_query_template", object_id=str(current.template_id),
            detail={"code": current.code, "fields": sorted(allowed)},
            created_by=updated_by,
        )
        session.flush()
        return cls.get_template(session, code)

    @staticmethod
    def delete_template(session: Any, code: str, *, deleted_by: str = "api") -> None:
        row = DataSourceService.get_template(session, code)
        AuditRecorder.record(
            session, event_code="DATASOURCE_SQL_TEMPLATE_DELETE",
            object_type="sql_query_template", object_id=str(row.template_id),
            detail={"code": row.code}, created_by=deleted_by,
        )
        session.delete(row)
        session.flush()

    @classmethod
    def run_template(
        cls, session: Any, template_code: str, params: dict[str, Any] | None,
        *, actor: str = "agent",
    ) -> dict:
        """执行已启用模板：参数 Schema → 只读连接 → 超时/行数限制 → 脱敏。

        模板工具由管理员预置，不受智能体自主查询全局开关/旧数据源开关影响。
        """
        template = cls.get_template(session, template_code, require_enabled=True)
        ds = cls.get(session, template.datasource_id)
        if ds.type != "TABLE" or ds.status != "ACTIVE":
            raise ApiError("DS-1001", details={"reason": "datasource_not_queryable"})
        bound = bind_params(template.params_schema_json or {},
                            template.sql_text, params)
        started = time.monotonic()
        try:
            raw = _execute_table_query(
                ds, template.sql_text, bound,
                int(template.timeout_s), int(template.max_rows),
            )
        except ApiError:
            AuditRecorder.record_standalone(
                event_code="DATASOURCE_SQL_TEMPLATE_QUERY",
                object_type="sql_query_template", object_id=str(template.template_id),
                result="FAILED", detail={"code": template.code}, created_by=actor,
            )
            raise
        duration_ms = int((time.monotonic() - started) * 1000)
        rows = [mask_result_row(row, template.mask_columns_json)
                for row in raw["rows"]]
        result = {
            "template_code": template.code,
            "datasource_id": int(ds.datasource_id),
            "columns": raw["columns"],
            "rows": rows,
            "row_count": len(rows),
            "truncated": bool(raw["truncated"]),
            "duration_ms": duration_ms,
        }
        AuditRecorder.record(
            session, event_code="DATASOURCE_SQL_TEMPLATE_QUERY",
            object_type="sql_query_template", object_id=str(template.template_id),
            detail={"code": template.code, "row_count": result["row_count"],
                    "truncated": result["truncated"],
                    "duration_ms": duration_ms},
            created_by=actor,
        )
        return result

    # ── 智能体自主查询（只读；全局总闸默认开启，旧数据源 enabled 运行期忽略）────
    @staticmethod
    def _global_free_query_policy(session: Any) -> dict[str, Any]:
        """同事务读取全局策略；缺表/DB 异常直接抛出，不静默吞掉。"""
        return AssistantService().get_free_query_policy(session)

    @classmethod
    def _effective_global_free_query(
        cls, session: Any, global_policy: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        raw = global_policy if global_policy is not None else cls._global_free_query_policy(session)
        return merge_effective_policy(raw, None)

    @staticmethod
    def _assert_global_free_query_enabled(
        global_policy: dict[str, Any], datasource_id: int | None = None,
    ) -> None:
        if not global_policy.get("enabled", False):
            details: dict[str, Any] = {
                "reason": "free_query_not_enabled",
                "hint": FREE_QUERY_GLOBAL_HINT,
            }
            if datasource_id is not None:
                details["datasource_id"] = int(datasource_id)
            raise ApiError("DS-1001", details=details)

    @classmethod
    def agent_datasources(
        cls, session: Any, *, allowed_ids: set[int] | None = None,
        global_policy: dict[str, Any] | None = None,
    ) -> list[dict]:
        """列出可自主查询的 TABLE 数据源（全局关闭时返回 []；旧 enabled 忽略）。"""
        gp = cls._effective_global_free_query(session, global_policy)
        if not gp["enabled"]:
            return []
        rows = session.execute(
            select(Datasource).where(
                Datasource.type == "TABLE", Datasource.status == "ACTIVE",
            ).order_by(Datasource.datasource_id)
        ).scalars().all()
        items: list[dict] = []
        for ds in rows:
            if allowed_ids is not None and int(ds.datasource_id) not in allowed_ids:
                continue
            policy = free_query_policy(ds, global_policy=gp)
            params = ds.params_json or {}
            items.append({
                "datasource_id": int(ds.datasource_id),
                "name": ds.name,
                "database": str(params.get("database") or ""),
                "driver": str(params.get("driver") or "postgresql"),
                "max_rows": policy["max_rows"],
                "timeout_s": policy["timeout_s"],
            })
        return items

    @classmethod
    def _agent_resolve(
        cls, session: Any, datasource_id: int | None, *,
        allowed_ids: set[int] | None = None,
        global_policy: dict[str, Any] | None = None,
    ) -> Datasource:
        gp = cls._effective_global_free_query(session, global_policy)
        # 全局总闸先于参数/范围检查：关闭时任何入口一律 DS-1001 并指向智能体配置。
        cls._assert_global_free_query_enabled(gp, datasource_id)
        if datasource_id is None:
            candidates = cls.agent_datasources(
                session, allowed_ids=allowed_ids, global_policy=gp)
            if not candidates:
                raise ApiError("DS-1001", details={
                    "reason": "no_queryable_datasource",
                    "hint": (
                        "当前没有可查询的 TABLE 数据源，请检查数据源状态、授权范围以及"
                        "「智能体配置」→「允许智能体自主查询（只读）」"
                    ),
                })
            if len(candidates) == 1:
                return cls.get(session, candidates[0]["datasource_id"])
            raise ApiError("COMMON-0422", details={
                "field": "datasource_id", "reason": "required",
                "candidates": candidates,
            })
        ds = cls.get(session, int(datasource_id))
        if ds.type != "TABLE" or ds.status != "ACTIVE":
            raise ApiError("DS-1001", details={"reason": "datasource_not_queryable"})
        if allowed_ids is not None and int(ds.datasource_id) not in allowed_ids:
            raise ApiError("AUTH-1403", details={"reason": "datasource_scope"})
        return ds

    @classmethod
    def agent_list_tables(
        cls, session: Any, datasource_id: int | None = None,
        *, schema: str | None = None, allowed_ids: set[int] | None = None,
    ) -> dict:
        gp = cls._effective_global_free_query(session)
        # 无 datasource_id 的入口也必须先检查总闸，避免全局关闭时静默返回空列表。
        cls._assert_global_free_query_enabled(gp, datasource_id)
        if datasource_id is None:
            candidates = cls.agent_datasources(
                session, allowed_ids=allowed_ids, global_policy=gp)
            if len(candidates) != 1:
                return {
                    "datasources": candidates,
                    "tables": [],
                    "table_count": 0,
                    "hint": "请选择一个 datasource_id 后重新查询表清单",
                }
            datasource_id = candidates[0]["datasource_id"]
        ds = cls._agent_resolve(
            session, datasource_id, allowed_ids=allowed_ids, global_policy=gp)
        from backend.core.modules.datasource.schema import list_tables

        payload = list_tables(ds, schema=schema, limit=200)
        policy = free_query_policy(ds, global_policy=gp)
        blocked = policy["blocked_tables"]
        tables = [
            item for item in (payload.get("tables") or [])
            if isinstance(item, dict)
            and is_table_allowed(item.get("schema"), item.get("name"), blocked)
        ]
        payload["datasource_id"] = int(ds.datasource_id)
        payload["datasource_name"] = ds.name
        payload["tables"] = tables
        payload["table_count"] = len(tables)
        return payload

    @classmethod
    def agent_list_columns(
        cls, session: Any, datasource_id: int | None, schema: str | None, table: str,
        *, allowed_ids: set[int] | None = None,
    ) -> dict:
        gp = cls._effective_global_free_query(session)
        cls._assert_global_free_query_enabled(gp, datasource_id)
        if datasource_id is None:
            candidates = cls.agent_datasources(
                session, allowed_ids=allowed_ids, global_policy=gp)
            if len(candidates) != 1:
                return {
                    "datasources": candidates,
                    "columns": [],
                    "column_count": 0,
                    "hint": "请选择一个 datasource_id 后重新查询字段",
                }
            datasource_id = candidates[0]["datasource_id"]
        ds = cls._agent_resolve(
            session, datasource_id, allowed_ids=allowed_ids, global_policy=gp)
        table = str(table or "").strip()
        if not table:
            raise ApiError("COMMON-0422", details={"field": "table", "reason": "required"})
        schema = (schema or "").strip() or cls._default_schema(ds)
        if not schema:
            raise ApiError("COMMON-0422", details={"field": "schema", "reason": "required"})
        # 系统表/黑名单表（全局+旧有效并集）的字段结构同样不返回
        policy = free_query_policy(ds, global_policy=gp)
        assert_table_allowed(schema, table, policy["blocked_tables"])
        from backend.core.modules.datasource.schema import list_columns

        payload = list_columns(ds, schema=schema, table=table)
        payload["datasource_id"] = int(ds.datasource_id)
        payload["column_count"] = len(payload.get("columns") or [])
        return payload

    @staticmethod
    def _default_schema(ds: Any) -> str:
        """未指定 schema 时的默认模式：PG/金仓走 public；MySQL 走库名；达梦走当前用户。"""
        params = ds.params_json or {}
        driver = str(params.get("driver") or "postgresql").lower()
        if driver in ("postgresql", "kingbase"):
            return "public"
        if driver == "mysql":
            return str(params.get("database") or params.get("db") or "")
        if driver in ("dameng", "oracle"):
            return str(params.get("username") or params.get("user") or "").upper()
        return ""

    @classmethod
    def run_free_query(
        cls, session: Any, datasource_id: int | None, sql_text: str,
        *, actor: str = "agent", allowed_ids: set[int] | None = None,
    ) -> dict:
        """执行智能体生成的只读 SELECT：全局总闸 → SQL 防线 → 只读 → 行数/超时 → 脱敏。"""
        gp = cls._effective_global_free_query(session)
        cls._assert_global_free_query_enabled(gp, datasource_id)
        ds = cls._agent_resolve(
            session, datasource_id, allowed_ids=allowed_ids, global_policy=gp)
        policy = free_query_policy(ds, global_policy=gp)
        driver = str((ds.params_json or {}).get("driver") or "postgresql").lower()
        dialect = {"kingbase": "postgres", "dameng": "oracle"}.get(driver, driver)
        sql = validate_free_sql(
            sql_text, policy["blocked_tables"],
            dialect=dialect if dialect in ("postgres", "mysql", "oracle") else "postgres")
        started = time.monotonic()
        try:
            raw = _execute_table_query(
                ds, sql, {}, int(policy["timeout_s"]), int(policy["max_rows"]))
        except ApiError:
            AuditRecorder.record(
                session, event_code="DATASOURCE_FREE_QUERY",
                object_type="datasource", object_id=str(ds.datasource_id),
                result="FAILED",
                detail={"sql": sql[:500]}, created_by=actor,
            )
            raise
        duration_ms = int((time.monotonic() - started) * 1000)
        rows = [mask_row(row) for row in raw["rows"]]
        result = {
            "datasource_id": int(ds.datasource_id),
            "datasource_name": ds.name,
            "columns": raw["columns"],
            "rows": rows,
            "row_count": len(rows),
            "truncated": bool(raw["truncated"]),
            "duration_ms": duration_ms,
        }
        AuditRecorder.record(
            session, event_code="DATASOURCE_FREE_QUERY",
            object_type="datasource", object_id=str(ds.datasource_id),
            detail={"sql": sql[:500], "row_count": result["row_count"],
                    "truncated": result["truncated"], "duration_ms": duration_ms},
            created_by=actor,
        )
        return result

    @classmethod
    def run_ingest_sql(
        cls, session: Any, datasource_id: int, sql_text: str,
        *, actor: str = "system", max_rows: int = 200, timeout_s: int = 20,
    ) -> dict:
        """定时拉取告警用的只读 SQL（M1-DS-02）。

        与智能体自由查询的区别：不受全局自主查询开关/旧 `free_query.enabled` 影响，
        但仍强制单条 SELECT、只读会话、行数/超时上限；SQL 来源是管理员在数据源上
        配置的 `alert_pull.sql`。
        """
        ds = cls.get(session, int(datasource_id))
        if ds.type != "TABLE" or ds.status != "ACTIVE":
            raise ApiError("DS-1001", details={"reason": "datasource_not_queryable",
                                               "datasource_id": int(datasource_id)})
        driver = str((ds.params_json or {}).get("driver") or "postgresql").lower()
        dialect = {"kingbase": "postgres", "dameng": "oracle"}.get(driver, driver)
        sql = validate_free_sql(
            sql_text, [], dialect=dialect if dialect in ("postgres", "mysql", "oracle")
            else "postgres")
        raw = _execute_table_query(
            ds, sql, {}, max(1, min(int(timeout_s), FREE_QUERY_TIMEOUT_CAP)),
            max(1, min(int(max_rows), FREE_QUERY_MAX_ROWS_CAP)))
        rows = [mask_row(row) for row in raw["rows"]]
        return {
            "datasource_id": int(ds.datasource_id),
            "columns": raw["columns"],
            "rows": rows,
            "row_count": len(rows),
            "truncated": bool(raw["truncated"]),
            "actor": actor,
        }

    @staticmethod
    def _validate_template_fields(
        *, code: str, sql_text: str, params_schema_json: dict | None,
        max_rows: int, timeout_s: int, mask_columns_json: list | None,
        status: str,
    ) -> None:
        if not isinstance(code, str) or not TEMPLATE_CODE_RE.match(code):
            raise ApiError("COMMON-0422", details={
                "field": "code", "reason": "invalid_code"})
        if status not in TEMPLATE_STATUSES:
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": sorted(TEMPLATE_STATUSES)})
        if not isinstance(max_rows, int) or not 1 <= max_rows <= MAX_ROWS_LIMIT:
            raise ApiError("COMMON-0422", details={
                "field": "max_rows", "allowed": [1, MAX_ROWS_LIMIT]})
        if not isinstance(timeout_s, int) or not 1 <= timeout_s <= MAX_TIMEOUT_S:
            raise ApiError("COMMON-0422", details={
                "field": "timeout_s", "allowed": [1, MAX_TIMEOUT_S]})
        if mask_columns_json is not None and (
            not isinstance(mask_columns_json, list)
            or any(not isinstance(c, str) for c in mask_columns_json)
        ):
            raise ApiError("COMMON-0422", details={
                "field": "mask_columns_json", "reason": "must_be_string_list"})
        validate_template_definition(sql_text, params_schema_json or {})


def _resolve_ips(host: str) -> set[str]:
    """主机名 → 解析出的 IP 集合（解析失败返回空集，不阻断校验）。"""
    if not host:
        return set()
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return set()
    return {str(info[4][0]) for info in infos if info[4]}


def _local_ips() -> set[str]:
    """本机地址集合（回环 + 主机名解析出的网卡地址）。"""
    ips = {"127.0.0.1", "::1"}
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None)
    except OSError:
        return ips
    for info in infos:
        ip = str(info[4][0]) if info[4] else ""
        if ip and not ip.startswith("0."):
            ips.add(ip)
    return ips


def _same_db_instance(host_a: str, host_b: str) -> bool:
    """两种主机写法是否指向同一个库实例。

    判定顺序：字面量相同 → 解析 IP 有交集（127.0.0.1 / localhost / 内网 IP 互相等价）
    → 两边都落在本机（平台与本机数据库同机时，回环与本机网卡地址视为同一实例）。
    """
    a = (host_a or "").strip().lower()
    b = (host_b or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    ips_a, ips_b = _resolve_ips(a), _resolve_ips(b)
    if ips_a & ips_b:
        return True
    local = _local_ips()
    return bool(ips_a & local) and bool(ips_b & local)


def _assert_not_platform_db(params: dict[str, Any]) -> None:
    """平台主库的**那一个库**不能登记/执行为外部数据源（02 §3.4、03 §7.4）。

    只拦「同一实例 + 同一个库」：现场常见系统库与业务库同实例、仅库名不同，
    这类必须放行。实例判定走解析 IP，不按主机名字面量——否则换个写法
    （127.0.0.1 / localhost / 内网 IP）就能绕开。
    """
    dsn = get_settings().db_dsn
    if not dsn:
        return
    parsed = urlparse(dsn)
    database = str(params.get("database") or params.get("dbname") or "").strip()
    platform_db = (parsed.path or "").lstrip("/")
    # 库名按大小写归一比较：Kingbase/Oracle 兼容模式下未加引号的标识符会折叠大小写，
    # 只做字面比较会漏拦 YW_AGENT 这类写法。
    if not database or database.casefold() != platform_db.casefold():
        return
    try:
        port = int(params.get("port") or 0)
    except (TypeError, ValueError):
        return
    if port != (parsed.port or 5432):
        return
    if _same_db_instance(str(params.get("host") or ""), parsed.hostname or ""):
        raise ApiError("DS-1002", message=UNIFIED_DENY_MSG)


def _check_table_target(ds: Datasource) -> None:
    """执行前复检：平台主库拒绝 + EgressGuard 逐 IP 校验。"""
    params = ds.params_json or {}
    _assert_not_platform_db(params)
    try:
        port = int(params.get("port") or 0)
    except (TypeError, ValueError) as exc:
        raise ApiError("COMMON-0422", details={
            "field": "params_json.port", "reason": "not_integer"}) from exc
    try:
        _guard().check_host(str(params.get("host") or ""), port,
                            purpose=ds.egress_purpose or "DATASOURCE")
    except EgressDenied as exc:
        logger.warning("table egress denied ds=%s: %s", ds.datasource_id, exc.reason)
        raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from None


def _credential_password_by_ref(credential_ref: int | None) -> str | None:
    """按 credential_id 运行时解密（仅内存，不落日志）；未配置凭据返回 None。"""
    if credential_ref is None:
        return None
    from backend.core.modules.identity.service import IdentityService

    return IdentityService().inject_credential_by_id(int(credential_ref))


def _sync_result(
    rows: list[dict], fields: list[str], cursor: dict, previous: dict, page_size: int,
) -> dict:
    """按游标模式计算下一水位与是否推进（KEYSET / FULL 全量对比）。"""
    if fields:
        next_cursor = _max_cursor(rows, fields)
        before = {f: cursor.get(f) for f in fields if cursor.get(f) is not None}
        if not next_cursor:  # 空页/缺字段行：保留原水位，避免把游标清空
            next_cursor = dict(before)
        advanced = next_cursor != before
        return {
            "mode": "KEYSET", "rows_sampled": len(rows),
            "next_cursor": next_cursor, "digest": previous.get("digest"),
            "advanced": advanced, "changed": advanced,
        }
    digest = _digest_rows(rows)
    changed = previous.get("digest") != digest
    return {
        "mode": "FULL", "rows_sampled": len(rows), "next_cursor": {},
        "digest": digest, "advanced": changed, "changed": changed,
    }


def _max_cursor(rows: list[dict], fields: list[str]) -> dict:
    """取本页最大复合游标（缺失任一字段的行跳过）。"""
    best: dict | None = None
    best_key: tuple | None = None
    for row in rows:
        values = [row.get(f) for f in fields]
        if any(v is None for v in values):
            continue
        key = tuple(_sort_key(v) for v in values)
        if best_key is None or key > best_key:
            best_key = key
            best = {f: _jsonable(v) for f, v in zip(fields, values, strict=False)}
    return best or {}


def _sort_key(value: Any) -> tuple[int, Any]:
    """数值按数值比较，其余按字符串比较（ISO 时间可直接字典序）。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, float(value))
    return (1, str(value))


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _digest_rows(rows: list[dict]) -> str:
    raw = json.dumps(rows, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _build_table_sync_sql(
    table: str, fields: list[str], cursor: dict, page_size: int,
) -> tuple[str, list[Any]]:
    """构造复合游标 keyset SQL（标识符白名单 + 值参数绑定）。"""
    parts = table.split(".")
    if not 1 <= len(parts) <= 2 or any(not SYNC_IDENT_RE.match(p) for p in parts):
        raise ApiError("COMMON-0422", details={
            "field": "params_json.sync.table", "reason": "invalid_identifier"})
    for field in fields:
        if not SYNC_IDENT_RE.match(field):
            raise ApiError("COMMON-0422", details={
                "field": "params_json.sync.cursor_fields",
                "reason": f"invalid_identifier:{field}"})
    quoted_table = ".".join(f'"{p}"' for p in parts)
    if not fields:
        return f"SELECT * FROM {quoted_table} LIMIT %s", [page_size]
    quoted_cols = ", ".join(f'"{f}"' for f in fields)
    if all(cursor.get(f) is not None for f in fields):
        placeholders = ", ".join(["%s"] * len(fields))
        sql = (f"SELECT * FROM {quoted_table} "
               f"WHERE ({quoted_cols}) > ({placeholders}) "
               f"ORDER BY {quoted_cols} LIMIT %s")
        return sql, [cursor[f] for f in fields] + [page_size]
    return (f"SELECT * FROM {quoted_table} ORDER BY {quoted_cols} LIMIT %s",
            [page_size])


def _connect_table(ds: Datasource, timeout_s: int):
    """已保存数据源建连；参数版见 `_connect_table_params`（试连复用）。"""
    return _connect_table_params(ds.params_json or {}, ds.credential_ref, timeout_s)


def _connect_table_params(params: dict, credential_ref: int | None, timeout_s: int):
    """按 driver 建立只读连接（凭据运行时解密，不落日志）。"""
    driver = str(params.get("driver") or "postgresql").lower()
    host = str(params["host"])
    port = int(params["port"])
    database = str(params.get("database") or params.get("dbname"))
    user = str(params["user"])
    password = _credential_password_by_ref(credential_ref)
    if driver in ("postgresql", "kingbase"):
        import psycopg2

        return psycopg2.connect(
            host=host, port=port, dbname=database, user=user, password=password,
            connect_timeout=max(1, min(int(timeout_s), 10)),
            options=f"-c statement_timeout={int(timeout_s) * 1000}",
        )
    if driver == "mysql":
        try:
            import pymysql
        except ImportError as exc:
            raise ApiError("DS-1001", details={"reason": "driver_not_available:mysql"}) from exc
        return pymysql.connect(
            host=host, port=port, database=database, user=user, password=password,
            connect_timeout=max(1, min(int(timeout_s), 10)),
            read_timeout=int(timeout_s), write_timeout=int(timeout_s),
            charset="utf8mb4",
        )
    if driver == "dameng":
        try:
            import dmPython
        except ImportError as exc:
            raise ApiError("DS-1001", details={"reason": "driver_not_available:dameng"}) from exc
        if hasattr(os, "add_dll_directory"):
            # Windows 版 dmPython 的加密模块 (dmssl) 不在扩展模块目录的默认搜索路径里
            import importlib.util
            spec = importlib.util.find_spec("dmPython")
            base = os.path.dirname(spec.origin) if spec and spec.origin else ""
            for dll_dir in (base, os.path.join(base, "dmssl") if base else ""):
                if dll_dir and os.path.isdir(dll_dir):
                    os.add_dll_directory(dll_dir)
        return dmPython.connect(user=user, password=password,
                                server=host, port=port, schema=database or None)
    raise ApiError("COMMON-0422", details={
        "field": "params_json.driver", "allowed": sorted(TABLE_DRIVERS)})


def _execute_table_query(
    ds: Datasource, sql_text: str, params: dict[str, Any],
    timeout_s: int, max_rows: int,
) -> dict:
    """驱动级参数绑定 + 只读会话 + fetchmany(max_rows+1) 截断。"""
    _check_table_target(ds)
    driver = str((ds.params_json or {}).get("driver") or "postgresql").lower()
    conn = _connect_table(ds, timeout_s)
    try:
        if driver in ("postgresql", "kingbase") and hasattr(conn, "set_session"):
            conn.set_session(readonly=True, autocommit=False)
        cursor = conn.cursor()
        try:
            cursor.execute(sql_text, params)
            columns = [str(d[0]) for d in (cursor.description or [])]
            fetched = cursor.fetchmany(int(max_rows) + 1)
        finally:
            cursor.close()
        truncated = len(fetched) > int(max_rows)
        rows = [dict(zip(columns, row, strict=False)) for row in fetched[:int(max_rows)]]
        return {"columns": columns, "rows": rows, "truncated": truncated}
    except ApiError:
        raise
    except Exception as exc:
        if _is_timeout_error(exc):
            raise ApiError("DS-1003") from exc
        logger.warning("table query failed ds=%s type=%s",
                       ds.datasource_id, type(exc).__name__)
        raise ApiError("DS-1001") from exc
    finally:
        try:
            conn.rollback()
        except Exception as exc:  # noqa: BLE001 —— 关闭前回滚失败不掩盖原异常
            logger.debug("table connection rollback failed: %s", type(exc).__name__)
        conn.close()


def _is_timeout_error(exc: Exception) -> bool:
    name = type(exc).__name__.lower()
    message = str(exc).lower()
    return ("querycanceled" in name or "statement timeout" in message
            or "canceling statement" in message or "max_execution_time" in message)


# ── 连通性探测（试连与已保存测试共用）──────────────────────────────────────
def _reason_text(reason: str) -> str:
    """把内部失败原因映射为可展示文案（不含主机/账号等敏感信息）。"""
    if not reason:
        return "连接失败"
    if reason.startswith("non-2xx"):
        return "目标返回非 2xx 状态"
    if reason.startswith("egress denied"):
        return "目标地址不被出站策略允许"
    if reason.startswith("error:"):
        return "网络不可达或协议不匹配"
    if reason in ("DS-1001", "COMMON-0404"):
        return "连接失败：账号、密码或库名不正确"
    if reason == "DS-1003":
        return "连接超时"
    if reason == "bucket_not_found":
        return "存储桶不存在或无权访问"
    return "连接失败"


def _probe_target(
    type_: str, params: dict, credential_ref: int | None, purpose: str,
) -> tuple[bool, str]:
    """按类型探测可达性，返回 (ok, 内部原因)。内部原因只进审计/日志。"""
    if type_ == "HTTP":
        url = str(params.get("url") or "")
        try:
            with _guard().client(purpose=purpose, timeout_s=HTTP_TIMEOUT_S) as client:
                resp = client.get(url)
            if 200 <= resp.status_code < 300:
                return True, ""
            return False, f"non-2xx: {resp.status_code}"
        except EgressDenied as exc:
            return False, f"egress denied: {exc.reason}"
        except Exception as exc:  # noqa: BLE001
            return False, f"error: {type(exc).__name__}"
    if type_ == "OBJECT":
        try:
            _guard().check_url(str(params.get("endpoint") or params.get("url") or ""),
                               purpose=purpose or "DATASOURCE")
            _probe_object(params, credential_ref, timeout_s=OBJECT_PROBE_TIMEOUT_S)
            return True, ""
        except ApiError as exc:
            return False, str(exc.details.get("reason") or exc.code)
        except Exception as exc:  # noqa: BLE001
            return False, f"error: {type(exc).__name__}"
    try:
        _probe_table(params, credential_ref, purpose, timeout_s=TABLE_PROBE_TIMEOUT_S)
        return True, ""
    except ApiError as exc:
        return False, exc.code
    except Exception as exc:  # noqa: BLE001
        return False, f"error: {type(exc).__name__}"


def _probe_table(
    params: dict, credential_ref: int | None, purpose: str, timeout_s: int,
) -> None:
    """建连 + SELECT 1：验证网络、凭据与库可达（不读取业务数据）。"""
    _assert_not_platform_db(params)
    try:
        port = int(params.get("port") or 0)
    except (TypeError, ValueError) as exc:
        raise ApiError("COMMON-0422", details={
            "field": "params_json.port", "reason": "not_integer"}) from exc
    try:
        _guard().check_host(str(params.get("host") or ""), port,
                            purpose=purpose or "DATASOURCE")
    except EgressDenied as exc:
        raise ApiError("DS-1002", message=UNIFIED_DENY_MSG) from exc
    try:
        conn = _connect_table_params(params, credential_ref, timeout_s)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        if _is_timeout_error(exc):
            raise ApiError("DS-1003") from exc
        logger.warning("table probe failed driver=%s type=%s",
                       params.get("driver"), type(exc).__name__)
        raise ApiError("DS-1001") from exc
    try:
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        finally:
            cursor.close()
    except Exception as exc:  # noqa: BLE001
        if _is_timeout_error(exc):
            raise ApiError("DS-1003") from exc
        raise ApiError("DS-1001") from exc
    finally:
        try:
            conn.rollback()
        except Exception as exc:  # noqa: BLE001 —— 关闭前回滚失败不掩盖原异常
            logger.debug("probe rollback failed: %s", type(exc).__name__)
        conn.close()


def _probe_object(params: dict, credential_ref: int | None, timeout_s: int) -> None:
    """MinIO / S3 连通性：有 bucket 则 bucket_exists，否则 list_buckets。"""
    try:
        import urllib3
        from minio import Minio
    except ImportError as exc:
        raise ApiError("DS-1001", details={"reason": "driver_not_available:minio"}) from exc

    endpoint = str(params.get("endpoint") or params.get("url") or "")
    parsed = urlparse(endpoint)
    if not parsed.hostname:
        raise ApiError("COMMON-0422", details={"field": "params_json.endpoint"})
    host = f"{parsed.hostname}:{parsed.port or (443 if parsed.scheme == 'https' else 80)}"
    secret = _credential_password_by_ref(credential_ref) or ""
    http_client = urllib3.PoolManager(
        timeout=urllib3.Timeout(connect=timeout_s, read=timeout_s)
    )
    client = Minio(
        host,
        access_key=str(params.get("access_key") or ""),
        secret_key=secret,
        secure=(parsed.scheme == "https"),
        http_client=http_client,
    )
    bucket = params.get("bucket")
    if bucket:
        if not client.bucket_exists(str(bucket)):
            raise ApiError("DS-1001", details={"reason": "bucket_not_found"})
        return
    client.list_buckets()
