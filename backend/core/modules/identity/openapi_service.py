"""开放 API 密钥与内嵌令牌 Service（M4-03；06 §3.7、07 §5）。

- ApiKeyService：sys_api_key 签发/查询/吊销/权威解析。只存 SHA-256，明文仅签发
  返回一次；scopes 为权限码快照，未知权限码一律拒绝登记（COMMON-0422）。
- EmbedTokenService：iframe/JS SDK 短时令牌（默认 10min，可撤销），绑定
  assistant_ref、Origin 白名单与权限范围；审计只记 public_id/前缀，不落令牌。
- 两个 resolve 方法由组合根注入 shared/security/deps，供 X-Api-Key / Bearer 通道
  统一解析为 AuthContext（deny-only：未注入或查不到一律拒绝）。
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select, text

from backend.core.modules.audit.service import record
from backend.core.modules.identity.models import EmbedToken, SysApiKey, SysUser
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence import transactional
from backend.shared.persistence.base import current_session
from backend.shared.security import permissions
from backend.shared.security.deps import AuthContext

API_KEY_PREFIX = "ywk_"
EMBED_TOKEN_PREFIX = "emb_"

EVT_API_KEY_CREATED = "openapi_key_created"
EVT_API_KEY_REVOKED = "openapi_key_revoked"
EVT_EMBED_TOKEN_ISSUED = "openapi_embed_token_issued"
EVT_EMBED_TOKEN_REVOKED = "openapi_embed_token_revoked"

DEFAULT_EMBED_SCOPES: tuple[str, ...] = ("agent:chat",)
EMBED_TTL_DEFAULT_S = 600
EMBED_TTL_MIN_S = 60
EMBED_TTL_MAX_S = 3600
MAX_ORIGINS = 10


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def canonical_origin(value: str | None) -> str:
    """Origin 规范化：仅允许 scheme://host[:port]，拒绝路径/查询/片段。"""
    parts = urlsplit((value or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ApiError("COMMON-0422", details={"field": "origin",
                                               "reason": "invalid_origin"})
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ApiError("COMMON-0422", details={"field": "origin",
                                               "reason": "origin_must_not_have_path"})
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def _validate_scopes(scopes: Any, *, required: bool) -> list[str]:
    if scopes is None:
        scopes = []
    if not isinstance(scopes, (list, tuple)):
        raise ApiError("COMMON-0422", details={"field": "scopes",
                                               "reason": "must_be_list"})
    codes: list[str] = []
    unknown: list[str] = []
    for raw in scopes:
        code = str(raw).strip()
        if not code:
            continue
        if not permissions.exists(code):
            unknown.append(code)
        elif code not in codes:
            codes.append(code)
    if unknown:
        raise ApiError("COMMON-0422", details={"field": "scopes",
                                               "unknown": unknown})
    if required and not codes:
        raise ApiError("COMMON-0422", details={"field": "scopes",
                                               "reason": "at_least_one_required"})
    return codes


class ApiKeyService:
    """sys_api_key 管理（Router / 组合根 resolver 唯一入口）。"""

    @transactional()
    def create_key(
        self, *, name: str, scopes: Any, owner_user_id: int | None = None,
        owner_app: str | None = None, assistant_ref: str | None = None,
        expires_at: datetime | None = None, operator: str = "api",
    ) -> dict:
        session = current_session()
        assert session is not None
        name = (name or "").strip()
        if not name:
            raise ApiError("COMMON-0422", details={"field": "name"})
        owner_app = (owner_app or "").strip() or None
        if owner_user_id is None and owner_app is None:
            raise ApiError("COMMON-0422", details={
                "reason": "owner_required", "fields": ["owner_user_id", "owner_app"]})
        codes = _validate_scopes(scopes, required=True)
        if expires_at is not None and _aware(expires_at) <= utcnow():
            raise ApiError("COMMON-0422", details={"field": "expires_at",
                                                   "reason": "must_be_in_future"})
        exists = session.execute(
            select(SysApiKey.api_key_id).where(SysApiKey.name == name)
        ).first()
        if exists is not None:
            raise ApiError("COMMON-0409", details={"field": "name", "value": name})
        if owner_user_id is not None:
            user = session.get(SysUser, int(owner_user_id))
            if user is None:
                raise ApiError("COMMON-0404", details={"resource": "sys_user",
                                                       "id": owner_user_id})
            if user.status in ("LOCKED", "DISABLED"):
                raise ApiError("COMMON-0422", details={
                    "field": "owner_user_id", "reason": user.status})

        plaintext = f"{API_KEY_PREFIX}{secrets.token_hex(16)}"
        row = SysApiKey(
            public_id=new_public_id(), name=name, key_prefix=plaintext[:12],
            key_hash=_hash(plaintext), owner_user_id=owner_user_id,
            owner_app=owner_app, scopes_json=codes,
            assistant_ref=(assistant_ref or "").strip() or None,
            expires_at=expires_at, perm_version=1,
            created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        record(
            session, event_code=EVT_API_KEY_CREATED, subject_type="API_KEY",
            subject_id=row.public_id, object_type="sys_api_key",
            object_id=row.public_id,
            detail={"name": name, "key_prefix": row.key_prefix,
                    "owner_user_id": owner_user_id, "owner_app": owner_app,
                    "scopes": codes, "assistant_ref": row.assistant_ref},
            created_by=operator,
        )
        return {**self._view(row), "api_key": plaintext}

    @transactional()
    def list_keys(self) -> list[dict]:
        session = current_session()
        assert session is not None
        rows = session.execute(
            select(SysApiKey).order_by(SysApiKey.api_key_id.desc())
        ).scalars().all()
        return [self._view(row) for row in rows]

    @transactional()
    def get_key(self, key_id: int) -> dict:
        session = current_session()
        assert session is not None
        return self._view(self._or_404(session, key_id))

    @transactional()
    def revoke_key(self, key_id: int, operator: str = "api") -> dict:
        """吊销（幂等）：写 revoked_at，提交后立即生效。"""
        session = current_session()
        assert session is not None
        row = self._or_404(session, key_id)
        if row.revoked_at is None:
            row.revoked_at = utcnow()
            row.revision = int(row.revision or 1) + 1
            row.updated_at = utcnow()
            row.updated_by = operator
            session.flush()
            record(
                session, event_code=EVT_API_KEY_REVOKED, subject_type="API_KEY",
                subject_id=row.public_id, object_type="sys_api_key",
                object_id=row.public_id,
                detail={"name": row.name, "key_prefix": row.key_prefix},
                created_by=operator,
            )
        return self._view(row)

    @transactional()
    def resolve(self, plaintext: str) -> AuthContext:
        """X-Api-Key / Bearer ywk_… → AuthContext（无效/过期/吊销一律拒绝）。"""
        session = current_session()
        assert session is not None
        key = (plaintext or "").strip()
        if not key:
            raise ApiError("AUTH-1002", details={"reason": "api_key_missing"})
        row = session.execute(
            select(SysApiKey).where(SysApiKey.key_hash == _hash(key))
        ).scalar_one_or_none()
        if row is None:
            raise ApiError("AUTH-1002", details={"reason": "api_key_not_found"})
        if row.revoked_at is not None:
            raise ApiError("AUTH-1003", details={"reason": "api_key_revoked"})
        if row.expires_at is not None and _aware(row.expires_at) <= utcnow():
            raise ApiError("AUTH-1002", details={"reason": "api_key_expired"})
        if row.owner_user_id is not None:
            user = session.get(SysUser, int(row.owner_user_id))
            if user is None:
                raise ApiError("AUTH-1002", details={"reason": "owner_not_found"})
            if user.status in ("LOCKED", "DISABLED"):
                raise ApiError("AUTH-1003", details={"reason": "owner_inactive"})
        codes = _validate_scopes(row.scopes_json or [], required=False)
        row.last_used_at = utcnow()
        return AuthContext(
            user_id=int(row.owner_user_id or 0),
            username=f"apikey:{row.name}",
            perm_version=int(row.perm_version or 1),
            permission_codes=frozenset(codes),
            api_key_id=int(row.api_key_id),
            app_ref=row.owner_app,
            assistant_ref=row.assistant_ref,
            auth_kind="API_KEY",
        )

    @staticmethod
    def _or_404(session: Any, key_id: int) -> SysApiKey:
        row = session.get(SysApiKey, int(key_id))
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "sys_api_key",
                                                   "id": key_id})
        return row

    @transactional()
    def usage(self, key_id: int, *, days: int = 7) -> dict:
        """按 API Key 聚合调用量与 token（来源 usage_log.api_key_id，近 N 天）。

        仅统计已落库的真实调用；内嵌令牌复用同一张表但按 app_ref 归属，
        不在这里按 token 拆分。
        """
        session = current_session()
        assert session is not None
        row = self._or_404(session, key_id)
        span = max(1, min(int(days), 90))
        end = utcnow()
        start = end - timedelta(days=span)
        params = {"key": int(row.api_key_id), "start": start, "end": end}
        total = session.execute(text(
            "SELECT count(*) AS calls, "
            "coalesce(sum(coalesce(prompt_tokens,0)),0) AS prompt_tokens, "
            "coalesce(sum(coalesce(completion_tokens,0)),0) AS completion_tokens, "
            "coalesce(sum(coalesce(prompt_tokens,0)+coalesce(completion_tokens,0)),0) "
            "AS total_tokens, coalesce(avg(latency_ms),0) AS avg_latency_ms "
            "FROM public.usage_log "
            "WHERE api_key_id = :key AND created_at >= :start AND created_at < :end"
        ), params).mappings().one()
        by_day = session.execute(text(
            "SELECT date_trunc('day', created_at) AS day, count(*) AS calls, "
            "coalesce(sum(coalesce(prompt_tokens,0)+coalesce(completion_tokens,0)),0) "
            "AS tokens FROM public.usage_log "
            "WHERE api_key_id = :key AND created_at >= :start AND created_at < :end "
            "GROUP BY 1 ORDER BY 1"
        ), params).mappings().all()
        by_capability = session.execute(text(
            "SELECT capability, count(*) AS calls, "
            "coalesce(sum(coalesce(prompt_tokens,0)+coalesce(completion_tokens,0)),0) "
            "AS tokens FROM public.usage_log "
            "WHERE api_key_id = :key AND created_at >= :start AND created_at < :end "
            "GROUP BY 1 ORDER BY 2 DESC"
        ), params).mappings().all()
        return {
            "api_key_id": int(row.api_key_id),
            "name": row.name,
            "key_prefix": row.key_prefix,
            "days": span,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "calls": int(total["calls"] or 0),
            "prompt_tokens": int(total["prompt_tokens"] or 0),
            "completion_tokens": int(total["completion_tokens"] or 0),
            "total_tokens": int(total["total_tokens"] or 0),
            "avg_latency_ms": int(total["avg_latency_ms"] or 0),
            "by_day": [{
                "day": _aware(r["day"]).isoformat(),
                "calls": int(r["calls"] or 0),
                "tokens": int(r["tokens"] or 0),
            } for r in by_day],
            "by_capability": [{
                "capability": r["capability"],
                "calls": int(r["calls"] or 0),
                "tokens": int(r["tokens"] or 0),
            } for r in by_capability],
        }

    @staticmethod
    def _view(row: SysApiKey) -> dict:
        return {
            "api_key_id": int(row.api_key_id), "public_id": row.public_id,
            "name": row.name, "key_prefix": row.key_prefix,
            "owner_user_id": row.owner_user_id, "owner_app": row.owner_app,
            "scopes": list(row.scopes_json or []),
            "assistant_ref": row.assistant_ref,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
            "last_used_at": (
                row.last_used_at.isoformat() if row.last_used_at else None),
            "perm_version": int(row.perm_version or 1),
            "revision": int(row.revision or 1),
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }


class EmbedTokenService:
    """iframe/JS SDK 短时令牌（签发/校验/撤销；Origin 白名单强制）。"""

    @transactional()
    def issue(
        self, *, assistant_ref: str, origins: Any, scopes: Any = None,
        ttl_s: int = EMBED_TTL_DEFAULT_S, operator: str = "api",
        issued_by_user_id: int | None = None,
    ) -> dict:
        session = current_session()
        assert session is not None
        assistant_ref = (assistant_ref or "").strip()
        if not assistant_ref:
            raise ApiError("COMMON-0422", details={"field": "assistant_ref"})
        raw_origins = origins if isinstance(origins, (list, tuple)) else []
        if not raw_origins:
            raise ApiError("COMMON-0422", details={"field": "origins",
                                                   "reason": "at_least_one_required"})
        if len(raw_origins) > MAX_ORIGINS:
            raise ApiError("COMMON-0422", details={"field": "origins",
                                                   "reason": "too_many"})
        canon = []
        for item in raw_origins:
            origin = canonical_origin(str(item))
            if origin not in canon:
                canon.append(origin)
        codes = _validate_scopes(
            scopes if scopes is not None else list(DEFAULT_EMBED_SCOPES),
            required=True)
        ttl = int(ttl_s)
        if not EMBED_TTL_MIN_S <= ttl <= EMBED_TTL_MAX_S:
            raise ApiError("COMMON-0422", details={
                "field": "ttl_s", "min": EMBED_TTL_MIN_S, "max": EMBED_TTL_MAX_S})

        token = f"{EMBED_TOKEN_PREFIX}{secrets.token_hex(24)}"
        expires_at = utcnow().replace(microsecond=0) + timedelta(seconds=ttl)
        row = EmbedToken(
            public_id=new_public_id(), token_hash=_hash(token),
            assistant_ref=assistant_ref, origins_json=canon,
            scopes_json=codes, issued_by_user_id=issued_by_user_id,
            expires_at=expires_at, created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        record(
            session, event_code=EVT_EMBED_TOKEN_ISSUED, subject_type="EMBED",
            subject_id=row.public_id, object_type="embed_token",
            object_id=row.public_id,
            detail={"assistant_ref": assistant_ref, "origins": canon,
                    "scopes": codes, "expires_at": expires_at.isoformat()},
            created_by=operator,
        )
        return {**self._view(row), "token": token}

    @transactional()
    def list_tokens(self, assistant_ref: str | None = None) -> list[dict]:
        session = current_session()
        assert session is not None
        stmt = select(EmbedToken).order_by(EmbedToken.embed_token_id.desc())
        if assistant_ref:
            stmt = stmt.where(EmbedToken.assistant_ref == assistant_ref)
        return [self._view(row) for row in session.execute(stmt).scalars().all()]

    @transactional()
    def revoke(self, token_id: int, operator: str = "api") -> dict:
        session = current_session()
        assert session is not None
        row = session.get(EmbedToken, int(token_id))
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "embed_token",
                                                   "id": token_id})
        if row.revoked_at is None:
            row.revoked_at = utcnow()
            row.revision = int(row.revision or 1) + 1
            row.updated_at = utcnow()
            row.updated_by = operator
            session.flush()
            record(
                session, event_code=EVT_EMBED_TOKEN_REVOKED, subject_type="EMBED",
                subject_id=row.public_id, object_type="embed_token",
                object_id=row.public_id,
                detail={"assistant_ref": row.assistant_ref},
                created_by=operator,
            )
        return self._view(row)

    @transactional()
    def resolve(self, token: str, origin: str | None) -> AuthContext:
        """Bearer emb_… + Origin → AuthContext；来源不在白名单一律拒绝。"""
        session = current_session()
        assert session is not None
        value = (token or "").strip()
        if not value:
            raise ApiError("AUTH-1002", details={"reason": "embed_token_missing"})
        row = session.execute(
            select(EmbedToken).where(EmbedToken.token_hash == _hash(value))
        ).scalar_one_or_none()
        if row is None:
            raise ApiError("AUTH-1002", details={"reason": "embed_token_not_found"})
        if row.revoked_at is not None:
            raise ApiError("AUTH-1003", details={"reason": "embed_token_revoked"})
        if _aware(row.expires_at) <= utcnow():
            raise ApiError("AUTH-1002", details={"reason": "embed_token_expired"})
        try:
            requested = canonical_origin(origin)
        except ApiError as exc:
            raise ApiError("AUTH-1403", details={
                "reason": "origin_required"}) from exc
        allowed = {canonical_origin(o) for o in (row.origins_json or [])}
        if requested not in allowed:
            raise ApiError("AUTH-1403", details={
                "reason": "origin_not_allowed", "origin": requested})
        codes = _validate_scopes(row.scopes_json or [], required=False)
        row.last_used_at = utcnow()
        return AuthContext(
            user_id=int(row.issued_by_user_id or 0),
            username=f"embed:{row.public_id}",
            perm_version=1,
            permission_codes=frozenset(codes),
            assistant_ref=row.assistant_ref,
            auth_kind="EMBED",
        )

    @staticmethod
    def _view(row: EmbedToken) -> dict:
        return {
            "embed_token_id": int(row.embed_token_id), "public_id": row.public_id,
            "assistant_ref": row.assistant_ref,
            "origins": list(row.origins_json or []),
            "scopes": list(row.scopes_json or []),
            "issued_by_user_id": row.issued_by_user_id,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
            "last_used_at": (
                row.last_used_at.isoformat() if row.last_used_at else None),
            "revision": int(row.revision or 1),
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
