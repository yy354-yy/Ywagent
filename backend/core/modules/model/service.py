"""model 域 Service（M4-04；03 §13、06 §12.3/12.5/12.6）。

- 配额：按主体（USER/APP）登记并发、日 token、QPS 与告警阈值；检查分三层
  （日 token 查主库 usage_log、QPS/并发用 Redis 计数，Redis 不可用即放行并
  记录降级，不阻断模型调用）；
- 用量：按主体/时间窗汇总调用次数、token、失败与估算占比；
- 高级路由：维护 model_route.fallback_config_id / quota_ref，并提供主路由
  熔断时的回退解析（实际调用仍由 model_gateway 执行）。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from backend.core.modules.model.models import ModelQuota
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import iso_utc, utcnow
from backend.shared.persistence.base import guarded_update

logger = logging.getLogger(__name__)

SUBJECT_USER = "USER"
SUBJECT_APP = "APP"
SUBJECTS = (SUBJECT_USER, SUBJECT_APP)

ERR_QUOTA = "MODEL-1403"

_redis_lock = threading.Lock()
_redis_client: Any = None
_redis_ready = False


def _redis() -> Any:
    """惰性 Redis 客户端；不可用返回 None（配额降级为仅日 token 检查）。"""
    global _redis_client, _redis_ready
    if _redis_ready:
        return _redis_client
    with _redis_lock:
        if _redis_ready:
            return _redis_client
        try:
            import redis as redis_lib

            from backend.settings import get_settings

            url = get_settings().redis_url
            if not url:
                _redis_client, _redis_ready = None, True
                return None
            client = redis_lib.Redis.from_url(
                url, socket_connect_timeout=0.5, socket_timeout=0.5)
            client.ping()
            _redis_client, _redis_ready = client, True
        except Exception as exc:  # noqa: BLE001 — 配额降级不阻断调用
            logger.debug("quota redis disabled: %s", exc)
            _redis_client, _redis_ready = None, True
    return _redis_client


def reset_redis() -> None:
    global _redis_client, _redis_ready
    with _redis_lock:
        _redis_client, _redis_ready = None, False


def _day_start(dt: datetime) -> datetime:
    dt = dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


class ModelQuotaService:
    """配额、用量与路由回退（Router / 开放 API 只经本类）。"""

    # ── 配额 CRUD ──────────────────────────────────────────────────────────
    def list_quotas(self, session: Any) -> list[dict]:
        rows = session.execute(
            select(ModelQuota).order_by(ModelQuota.quota_id)
        ).scalars().all()
        return [self._view(r) for r in rows]

    def get_quota(self, session: Any, quota_id: int) -> dict:
        return self._view(self._or_404(session, quota_id))

    def get_by_subject(self, session: Any, subject_type: str,
                       subject_ref: str) -> ModelQuota | None:
        return session.execute(
            select(ModelQuota).where(
                ModelQuota.subject_type == subject_type,
                ModelQuota.subject_ref == str(subject_ref))
        ).scalar_one_or_none()

    def create_quota(self, session: Any, *, subject_type: str, subject_ref: str,
                     max_concurrency: int = 2,
                     daily_token_limit: int | None = None,
                     qps_limit: int | None = None,
                     alert_threshold_pct: int = 80,
                     enabled: bool = True, operator: str = "system") -> dict:
        subject_type = (subject_type or "").upper()
        subject_ref = str(subject_ref or "").strip()
        if subject_type not in SUBJECTS or not subject_ref:
            raise ApiError("COMMON-0422", details={
                "field": "subject_type/subject_ref"})
        if max_concurrency < 1 or not 1 <= alert_threshold_pct <= 100:
            raise ApiError("COMMON-0422", details={
                "field": "max_concurrency/alert_threshold_pct"})
        if daily_token_limit is not None and daily_token_limit < 0:
            raise ApiError("COMMON-0422", details={"field": "daily_token_limit"})
        if qps_limit is not None and qps_limit < 1:
            raise ApiError("COMMON-0422", details={"field": "qps_limit"})
        if self.get_by_subject(session, subject_type, subject_ref) is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "model_quota", "subject_type": subject_type,
                "subject_ref": subject_ref})
        row = ModelQuota(
            public_id=new_public_id(), subject_type=subject_type,
            subject_ref=subject_ref[:128], max_concurrency=int(max_concurrency),
            daily_token_limit=int(daily_token_limit)
            if daily_token_limit is not None else None,
            qps_limit=int(qps_limit) if qps_limit is not None else None,
            alert_threshold_pct=int(alert_threshold_pct),
            enabled=bool(enabled), created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        return self._view(row)

    def update_quota(self, session: Any, quota_id: int, *, expected_revision: int,
                     patch: dict, operator: str = "system") -> dict:
        self._or_404(session, quota_id)
        values: dict[str, Any] = {}
        for key in ("max_concurrency", "daily_token_limit", "qps_limit",
                    "alert_threshold_pct", "enabled"):
            if key in patch and patch[key] is not None:
                values[key] = patch[key]
        if "max_concurrency" in values and int(values["max_concurrency"]) < 1:
            raise ApiError("COMMON-0422", details={"field": "max_concurrency"})
        if "alert_threshold_pct" in values and not 1 <= int(
                values["alert_threshold_pct"]) <= 100:
            raise ApiError("COMMON-0422", details={
                "field": "alert_threshold_pct"})
        values["updated_at"] = utcnow()
        values["updated_by"] = operator
        guarded_update(session, ModelQuota, int(quota_id),
                       int(expected_revision), values)
        session.flush()
        return self.get_quota(session, quota_id)

    @staticmethod
    def _or_404(session: Any, quota_id: int) -> ModelQuota:
        row = session.get(ModelQuota, int(quota_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_quota", "quota_id": quota_id})
        return row

    @staticmethod
    def _view(row: ModelQuota) -> dict:
        return {
            "quota_id": int(row.quota_id), "public_id": row.public_id,
            "subject_type": row.subject_type, "subject_ref": row.subject_ref,
            "max_concurrency": int(row.max_concurrency),
            "daily_token_limit": int(row.daily_token_limit)
            if row.daily_token_limit is not None else None,
            "qps_limit": int(row.qps_limit) if row.qps_limit is not None else None,
            "alert_threshold_pct": int(row.alert_threshold_pct),
            "enabled": bool(row.enabled), "revision": int(row.revision),
        }

    # ── 用量 ───────────────────────────────────────────────────────────────
    @staticmethod
    def _subject_filter(subject_type: str, subject_ref: str) -> tuple[str, dict]:
        if subject_type == SUBJECT_USER:
            if str(subject_ref).isdigit():
                return "user_id = :ref", {"ref": int(subject_ref)}
            return "created_by = :ref", {"ref": str(subject_ref)}
        if subject_type == SUBJECT_APP:
            return "app_ref = :ref", {"ref": str(subject_ref)}
        raise ApiError("COMMON-0422", details={"field": "subject_type"})

    def daily_tokens(self, session: Any, subject_type: str, subject_ref: str,
                     *, at: datetime | None = None) -> int:
        where, params = self._subject_filter(subject_type, subject_ref)
        start = _day_start(at or utcnow())
        params = {**params, "start": start, "end": start + timedelta(days=1)}
        value = session.execute(text(
            "SELECT coalesce(sum(coalesce(prompt_tokens,0) + "
            "coalesce(completion_tokens,0)),0) FROM public.usage_log "
            f"WHERE {where} AND created_at >= :start AND created_at < :end"
        ), params).scalar()
        return int(value or 0)

    def usage_summary(self, session: Any, *, subject_type: str,
                      subject_ref: str, start: datetime, end: datetime) -> dict:
        where, params = self._subject_filter(subject_type, subject_ref)
        params = {**params, "start": start, "end": end}
        total = session.execute(text(
            "SELECT count(*) AS calls, coalesce(sum(coalesce(prompt_tokens,0)),0) "
            "AS prompt, coalesce(sum(coalesce(completion_tokens,0)),0) AS completion, "
            "coalesce(sum(coalesce(prompt_tokens,0)+coalesce(completion_tokens,0)),0) "
            "AS tokens FROM public.usage_log "
            f"WHERE {where} AND created_at >= :start AND created_at < :end"
        ), params).mappings().one()
        rows = session.execute(text(
            "SELECT date_trunc('day', created_at) AS day, count(*) AS calls, "
            "coalesce(sum(coalesce(prompt_tokens,0)+coalesce(completion_tokens,0)),0) "
            "AS tokens FROM public.usage_log "
            f"WHERE {where} AND created_at >= :start AND created_at < :end "
            "GROUP BY 1 ORDER BY 1"
        ), params).mappings().all()
        return {
            "subject_type": subject_type, "subject_ref": subject_ref,
            "start": iso_utc(start), "end": iso_utc(end),
            "calls": int(total["calls"] or 0),
            "prompt_tokens": int(total["prompt"] or 0),
            "completion_tokens": int(total["completion"] or 0),
            "total_tokens": int(total["tokens"] or 0),
            "by_day": [{
                "day": iso_utc(_aware(r["day"])),
                "calls": int(r["calls"] or 0),
                "tokens": int(r["tokens"] or 0),
            } for r in rows],
        }

    # ── 配额检查 / 并发 ────────────────────────────────────────────────────
    def check(self, session: Any, *, subject_type: str, subject_ref: str,
              estimated_tokens: int = 0, at: datetime | None = None) -> dict:
        """调用前检查：日 token 超限 → MODEL-1403；QPS 超限 → MODEL-1403。

        Redis 不可用时跳过 QPS 计数（返回 degraded=True），不阻断调用。
        """
        quota = self.get_by_subject(session, subject_type, subject_ref)
        if quota is None or not quota.enabled:
            return {"allowed": True, "quota": None, "degraded": False,
                    "alert": False, "daily_tokens": 0}
        used = self.daily_tokens(session, subject_type, subject_ref, at=at)
        estimated = max(0, int(estimated_tokens))
        limit = quota.daily_token_limit
        if limit is not None and used + estimated > int(limit):
            raise ApiError(ERR_QUOTA, details={
                "subject_type": subject_type, "subject_ref": subject_ref,
                "used": used, "estimated": estimated, "limit": int(limit)})
        alert = bool(limit and int(limit) > 0 and
                     (used + estimated) * 100 >= int(limit) *
                     int(quota.alert_threshold_pct))
        degraded = False
        if quota.qps_limit is not None:
            client = _redis()
            if client is None:
                degraded = True
            else:
                key = (f"quota:qps:{subject_type}:{subject_ref}:"
                       f"{int(time.time())}")
                try:
                    current = client.incr(key)
                    client.expire(key, 2)
                    if int(current) > int(quota.qps_limit):
                        raise ApiError(ERR_QUOTA, details={
                            "subject_type": subject_type,
                            "subject_ref": subject_ref,
                            "reason": "qps_exceeded",
                            "limit": int(quota.qps_limit)})
                except ApiError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.debug("quota qps check degraded: %s", exc)
                    degraded = True
        return {"allowed": True, "quota": self._view(quota),
                "degraded": degraded, "alert": alert,
                "daily_tokens": used, "estimated_tokens": estimated}

    def acquire_concurrency(self, session: Any, *, subject_type: str,
                            subject_ref: str) -> dict:
        """占用一个并发位（Redis）；无 Redis 时放行并标记 degraded。"""
        quota = self.get_by_subject(session, subject_type, subject_ref)
        limit = int(quota.max_concurrency) if quota is not None else None
        client = _redis()
        if client is None or limit is None or not quota.enabled:
            return {"acquired": True, "degraded": client is None,
                    "limit": limit}
        key = f"quota:conc:{subject_type}:{subject_ref}"
        try:
            current = client.incr(key)
            client.expire(key, 600)
            if int(current) > limit:
                client.decr(key)
                raise ApiError(ERR_QUOTA, details={
                    "subject_type": subject_type, "subject_ref": subject_ref,
                    "reason": "concurrency_exceeded", "limit": limit})
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("quota concurrency degraded: %s", exc)
            return {"acquired": True, "degraded": True, "limit": limit}
        return {"acquired": True, "degraded": False, "limit": limit}

    @staticmethod
    def release_concurrency(subject_type: str, subject_ref: str) -> None:
        client = _redis()
        if client is None:
            return
        try:
            key = f"quota:conc:{subject_type}:{subject_ref}"
            if int(client.decr(key) or 0) < 0:
                client.set(key, 0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("quota release degraded: %s", exc)

    # ── 路由回退 ───────────────────────────────────────────────────────────
    def list_routes(self, session: Any, *, capability: str | None = None) -> list[dict]:
        from backend.core.engines.model_gateway.models import (
            ModelConfig,
            ModelProvider,
            ModelRoute,
        )

        stmt = select(ModelRoute)
        if capability:
            stmt = stmt.where(ModelRoute.capability == capability)
        rows = session.execute(
            stmt.order_by(ModelRoute.capability, ModelRoute.priority.desc())
        ).scalars().all()
        configs = {
            int(c.config_id): c
            for c in session.execute(select(ModelConfig)).scalars().all()
        }
        providers = {
            int(p.provider_id): p
            for p in session.execute(select(ModelProvider)).scalars().all()
        }
        return [self._route_view(r, configs.get(int(r.config_id)),
                                 providers) for r in rows]

    def list_configs(self, session: Any, *, capability: str | None = None) -> list[dict]:
        """模型配置清单（只读）：供路由页选择主/回退模型，避免手填 config_id。"""
        from backend.core.engines.model_gateway.models import ModelConfig, ModelProvider

        stmt = select(ModelConfig)
        if capability:
            stmt = stmt.where(ModelConfig.capability == capability)
        rows = session.execute(
            stmt.order_by(ModelConfig.capability, ModelConfig.config_id)
        ).scalars().all()
        providers = {
            int(p.provider_id): p
            for p in session.execute(select(ModelProvider)).scalars().all()
        }
        return [{
            "config_id": int(c.config_id),
            "capability": c.capability,
            "model_name": c.model_name,
            "max_tokens": int(c.max_tokens) if c.max_tokens is not None else None,
            "temperature": float(c.temperature) if c.temperature is not None else None,
            "params": dict(c.params_json or {}),
            "enabled": bool(c.enabled),
            "provider_id": int(c.provider_id),
            "provider": getattr(providers.get(int(c.provider_id)), "name", None),
        } for c in rows]

    def update_route(self, session: Any, route_id: int, *, patch: dict,
                     operator: str = "system") -> dict:
        from backend.core.engines.model_gateway.models import (
            ModelConfig,
            ModelProvider,
            ModelRoute,
        )

        row = session.get(ModelRoute, int(route_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_route", "route_id": route_id})
        if "fallback_config_id" in patch:
            fallback = patch["fallback_config_id"]
            if fallback is not None:
                fallback_row = session.get(ModelConfig, int(fallback))
                if fallback_row is None:
                    raise ApiError("COMMON-0404", details={
                        "resource": "model_config", "config_id": fallback})
                if int(fallback) == int(row.config_id):
                    raise ApiError("COMMON-0422", details={
                        "field": "fallback_config_id",
                        "reason": "must_differ_from_primary"})
                if fallback_row.capability != row.capability:
                    raise ApiError("COMMON-0422", details={
                        "field": "fallback_config_id",
                        "reason": "capability_mismatch"})
            row.fallback_config_id = int(fallback) if fallback is not None else None
        if "quota_ref" in patch:
            row.quota_ref = (str(patch["quota_ref"])[:128]
                             if patch["quota_ref"] else None)
        if "priority" in patch and patch["priority"] is not None:
            row.priority = int(patch["priority"])
        if "enabled" in patch and patch["enabled"] is not None:
            row.enabled = bool(patch["enabled"])
        if row.enabled:
            config = session.get(ModelConfig, int(row.config_id))
            provider = (session.get(ModelProvider, int(config.provider_id))
                        if config is not None else None)
            if config is None or not config.enabled or provider is None or not provider.enabled:
                raise ApiError("COMMON-0422",
                               message="路由指向的模型或供应商未启用，请先启用后再启用该路由",
                               details={
                                   "field": "enabled", "reason": "target_disabled",
                                   "hint": "先启用路由指向的模型与供应商，再启用路由"})
        row.updated_at = utcnow()
        row.updated_by = operator
        session.flush()
        config = session.get(ModelConfig, int(row.config_id))
        provider = (session.get(ModelProvider, int(config.provider_id))
                    if config is not None else None)
        return self._route_view(
            row, config,
            {int(provider.provider_id): provider} if provider is not None else {},
        )

    @staticmethod
    def _route_view(row: Any, config: Any = None,
                    providers: dict[int, Any] | None = None) -> dict:
        provider = (providers or {}).get(int(config.provider_id)) if config else None
        return {
            "route_id": int(row.route_id), "capability": row.capability,
            "route_key": row.route_key, "config_id": int(row.config_id),
            "priority": int(row.priority), "enabled": bool(row.enabled),
            "fallback_config_id": int(row.fallback_config_id)
            if row.fallback_config_id is not None else None,
            "quota_ref": row.quota_ref,
            "model_name": getattr(config, "model_name", None),
            "provider": getattr(provider, "name", None),
        }


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
