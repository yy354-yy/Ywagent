"""鉴权、权限、租户依赖（M0-ID-03/04 实装；01 §3.1/3.2）。

- Bearer JWT（pyjwt HS256）→ claims{user_id, perm_version, exp, jti}。
- resolver 由 core authorization 在组合根注入（shared 不感知 core，分层契约）。
- perm_version deny-only 缓存（perm_cache）：缓存只存权威查询成功结果；
  权威查询失败 → 一律拒绝（AUTH-1403），禁止旧快照放行。
- 无权限 → AUTH-1403；令牌无效/过期 → AUTH-1002；会话吊销由 resolver 权威校验（AUTH-1003）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import Request

from backend.shared.common.errors import ApiError
from backend.shared.security import perm_cache


@dataclass
class AuthContext:
    """请求身份与权限上下文（agent 侧 run_token 解析结果同构）。

    M4-03 扩展：auth_kind=USER/API_KEY/EMBED，api_key_id/app_ref/assistant_ref
    用于开放 API 与内嵌 SDK 的计量、范围与审计归属。
    """

    user_id: int = 0
    username: str = ""
    perm_version: int = 0
    permission_codes: frozenset[str] = field(default_factory=frozenset)
    roles: tuple[str, ...] = ()
    session_jti: str = ""
    auth_kind: str = "USER"
    api_key_id: int | None = None
    app_ref: str | None = None
    assistant_ref: str | None = None


@dataclass
class Principal(AuthContext):
    """向后兼容别名（骨架期端点引用）。"""


# ---- resolver 注入点（组合根 backend/bootstrap 绑定 core 实现） ----------------
_resolver: Callable[[dict[str, Any]], perm_cache.PermSnapshot] | None = None
_denied_auditor: Callable[[AuthContext | None, str, str], None] | None = None
_api_key_resolver: Callable[[str], AuthContext] | None = None
_embed_token_resolver: Callable[[str, str | None], AuthContext] | None = None


def set_authorization_resolver(fn: Callable[[dict[str, Any]], perm_cache.PermSnapshot] | None) -> None:
    """注入权威权限解析器（core AuthorizationService；仅组合根/测试调用）。"""
    global _resolver
    _resolver = fn


def set_denied_auditor(fn: Callable[[AuthContext | None, str, str], None] | None) -> None:
    """注入越权拒绝审计器（core AuditRecorder.record_standalone；shared 不感知 core）。"""
    global _denied_auditor
    _denied_auditor = fn


def set_api_key_resolver(fn: Callable[[str], AuthContext] | None) -> None:
    """注入开放 API 密钥解析器（core ApiKeyService.resolve；M4-03）。

    未注入时 X-Api-Key / ywk_ 令牌一律拒绝（deny-only）。
    """
    global _api_key_resolver
    _api_key_resolver = fn


def set_embed_token_resolver(
    fn: Callable[[str, str | None], AuthContext] | None,
) -> None:
    """注入内嵌令牌解析器（core EmbedTokenService.resolve；M4-03）。

    第二参数为请求 Origin（Origin 白名单校验在 resolver 内完成）。
    """
    global _embed_token_resolver
    _embed_token_resolver = fn


def decode_token(token: str, secret: str | None = None, algorithm: str | None = None) -> dict[str, Any]:
    """解码并校验访问令牌（签名+过期）；无效/过期 → AUTH-1002。"""
    from backend.settings import get_settings

    cfg = get_settings()
    try:
        return jwt.decode(
            token,
            secret or cfg.jwt_secret,
            algorithms=[algorithm or cfg.jwt_algorithm],
        )
    except jwt.PyJWTError as exc:
        raise ApiError("AUTH-1002", details={"reason": type(exc).__name__}) from exc


def _extract_bearer(request: Request) -> str:
    auth = request.headers.get("Authorization") or ""
    if not auth.startswith("Bearer "):
        raise ApiError("COMMON-0401", details={"reason": "missing_bearer_token"})
    return auth[len("Bearer "):].strip()


def resolve_from_claims(claims: dict[str, Any], use_cache: bool = True) -> AuthContext:
    """claims → AuthContext（perm_version deny-only 缓存；权威失败只能拒绝）。

    - 缓存命中且 perm_version 与令牌一致 → 直接用缓存快照（快照必为权威成功结果）。
    - 否则走权威 resolver；resolver 抛错（DB 不可达等）→ AUTH-1403 拒绝，绝不放行。
    """
    user_id = int(claims["user_id"])
    token_perm_version = int(claims.get("perm_version", 0))

    if use_cache:
        cached = perm_cache.get(user_id)
        if cached is not None and cached.perm_version == token_perm_version:
            return AuthContext(
                user_id=user_id,
                username=str(claims.get("username", "")),
                perm_version=cached.perm_version,
                permission_codes=cached.permission_codes,
                roles=cached.roles,
                session_jti=str(claims.get("jti", "")),
            )

    if _resolver is None:
        # 组合根未绑定解析器：无法权威判定 → 只能拒绝
        raise ApiError("AUTH-1403", details={"reason": "authorization_resolver_unbound"})

    try:
        snap = _resolver(claims)  # resolver 内含会话吊销权威校验（吊销 → AUTH-1003）
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 —— deny-only：权威查询失败一律拒绝
        raise ApiError("AUTH-1403", details={"reason": f"authoritative_lookup_failed: {type(exc).__name__}"}) from exc

    perm_cache.put(snap)
    return AuthContext(
        user_id=user_id,
        username=str(claims.get("username", "")),
        perm_version=snap.perm_version,
        permission_codes=snap.permission_codes,
        roles=snap.roles,
        session_jti=str(claims.get("jti", "")),
    )


def current_user(request: Request) -> AuthContext:
    """身份依赖：解析 Bearer / X-Api-Key / emb_ 令牌（不做权限判断）。"""
    return _resolve_request_identity(request)


API_KEY_PREFIX = "ywk_"
EMBED_TOKEN_PREFIX = "emb_"


def _resolve_request_identity(request: Request) -> AuthContext:
    """请求身份解析（M4-03）：X-Api-Key > emb_ 内嵌令牌 > ywk_ 密钥 > JWT。

    - X-Api-Key / ywk_：开放 API 密钥（core ApiKeyService 权威解析）。
    - emb_：iframe/JS SDK 短时令牌（Origin 白名单在 resolver 内校验）。
    - 其余按 Bearer JWT 处理（既有用户身份通道）。
    """
    api_key = (request.headers.get("X-Api-Key") or "").strip()
    if api_key:
        return _resolve_api_key(api_key)
    token = _extract_bearer(request)
    if token.startswith(EMBED_TOKEN_PREFIX):
        return _resolve_embed_token(token, request.headers.get("Origin"))
    if token.startswith(API_KEY_PREFIX):
        return _resolve_api_key(token)
    claims = decode_token(token)
    return resolve_from_claims(claims)


def _resolve_api_key(api_key: str) -> AuthContext:
    if _api_key_resolver is None:
        raise ApiError("AUTH-1403", details={"reason": "api_key_resolver_unbound"})
    return _api_key_resolver(api_key)


def _resolve_embed_token(token: str, origin: str | None) -> AuthContext:
    if _embed_token_resolver is None:
        raise ApiError("AUTH-1403", details={"reason": "embed_token_resolver_unbound"})
    return _embed_token_resolver(token, origin)


def _audit_denied(ctx: AuthContext | None, code: str, path: str) -> None:
    """越权拒绝审计（03 §19 拒绝类：独立事务提交，失败不影响拒绝响应）。

    审计器由组合根注入（core AuditRecorder.record_standalone）；
    未注入或审计失败均不影响拒绝结果本身。
    """
    if _denied_auditor is None:
        return
    try:
        _denied_auditor(ctx, code, path)
    except Exception:  # noqa: BLE001 —— 审计失败不阻断拒绝
        pass


def require_permission(code: str):
    """权限依赖工厂：require_permission("incident:read")（03 §20）。"""

    def _dep(request: Request) -> AuthContext:
        ctx = _resolve_request_identity(request)
        if code not in ctx.permission_codes:
            _audit_denied(ctx, code, request.url.path)
            raise ApiError("AUTH-1403", details={"required": code})
        return ctx

    return _dep


def require_perm(perm: str):
    """骨架期直通别名（既有骨架端点兼容；TODO M1：业务端点统一切换 require_permission）。

    与 M0-ID-04 的 require_permission 区分：require_permission 为强制鉴权实现。
    """

    def _dep(request: Request = None) -> Principal:  # noqa: ARG001
        return Principal()

    return _dep
