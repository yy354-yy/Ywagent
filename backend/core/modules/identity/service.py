"""business/identity Service（M0-ID-03/ID-05，03 §12）。

- authenticate：Argon2id 验证 + 连败锁定（5 次/15 分钟，设置可调）；
  失败/锁定审计走 record_standalone（REQUIRES_NEW），不随业务回滚丢失。
- 令牌：pyjwt HS256（OPS_JWT_SECRET），payload {user_id, perm_version, exp, jti, iat}；
  会话落 sys_session，可即时吊销（AUTH-1003）。
- inject_credential：AES-256-GCM（OPS_MASTER_KEY 派生）运行时解密，库中无明文。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete, func, or_, select, update

from backend.core.modules.audit.service import AuditLog, record, record_standalone
from backend.core.modules.identity.models import Credential, SysOrg, SysSession, SysUser
from backend.settings import get_settings
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence import transactional
from backend.shared.persistence.base import current_session

# Argon2id 参数（M0 冻结：m=64MB, t=3, p=1，03 §12 / TECH_STACK.md §2）
_HASHER = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=1)

EVT_LOGIN_SUCCESS = "authn_login_success"
EVT_LOGIN_FAILED = "authn_login_failed"
EVT_ACCOUNT_LOCKED = "authn_account_locked"
EVT_LOGOUT = "authn_logout"
EVT_ORG_MOVED = "identity_org_moved"
EVT_USER_CHANGED = "identity_user_changed"
EVT_ORG_CHANGED = "identity_org_changed"

SESSION_TTL_H = 12  # 会话有效期（短令牌 15min 由 jwt exp 控制；会话服务端可吊销）


def hash_password(plain: str) -> str:
    return _HASHER.hash(plain)


def verify_password(password_hash: str, plain: str) -> bool:
    try:
        return _HASHER.verify(password_hash, plain)
    except VerifyMismatchError:
        return False
    except Exception:  # noqa: BLE001 —— 哈希格式异常按验证失败处理
        return False


def _derive_key(master_key: str) -> bytes:
    """主密钥派生 AES-256-GCM 32 字节密钥（生产主密钥来自 OPS_MASTER_KEY 受保护注入）。"""
    return hashlib.sha256(master_key.encode("utf-8")).digest()


def encrypt_secret(plain: str, master_key: str | None = None) -> bytes:
    """AES-256-GCM 加密：输出 = nonce(12B) + ciphertext。"""
    key = _derive_key(master_key or get_settings().master_key)
    nonce = uuid.uuid4().bytes  # 16B，取前 12B 亦可；AESGCM 推荐 12B
    nonce12 = nonce[:12]
    return nonce12 + AESGCM(key).encrypt(nonce12, plain.encode("utf-8"), None)


def decrypt_secret(cipher_text: bytes, master_key: str | None = None) -> str:
    key = _derive_key(master_key or get_settings().master_key)
    nonce12, ct = cipher_text[:12], cipher_text[12:]
    return AESGCM(key).decrypt(nonce12, ct, None).decode("utf-8")


class IdentityService:
    """身份认证/会话/凭据注入（03 §12 IdentityService 进程内实现）。"""

    # ---- 登录限流状态查询（基于 audit_log 独立审计事实） --------------------

    @staticmethod
    def _login_lock_active(session: Any, username: str) -> bool:
        """最近锁定窗口内存在 authn_account_locked → 锁定中。"""
        since = utcnow() - timedelta(minutes=get_settings().login_lock_minutes)
        stmt = (
            select(AuditLog.log_id)
            .where(
                AuditLog.event_code == EVT_ACCOUNT_LOCKED,
                AuditLog.subject_id == username,
                AuditLog.created_at >= since,
            )
            .limit(1)
        )
        return session.execute(stmt).first() is not None

    @staticmethod
    def _consecutive_failures(session: Any, username: str) -> int:
        """自最近一次成功登录以来的连续失败次数（审计事实回放）。"""
        since = utcnow() - timedelta(minutes=get_settings().login_lock_minutes)
        stmt = (
            select(AuditLog.event_code)
            .where(
                AuditLog.subject_id == username,
                AuditLog.event_code.in_([EVT_LOGIN_FAILED, EVT_LOGIN_SUCCESS]),
                AuditLog.created_at >= since,
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.log_id.desc())
        )
        count = 0
        for (event,) in session.execute(stmt):
            if event == EVT_LOGIN_FAILED:
                count += 1
            else:
                break
        return count

    @staticmethod
    def _issue_token(user: SysUser, ip: str, user_agent: str) -> tuple[str, dict[str, Any]]:
        """签发 JWT + 写 sys_session（同事务）。"""
        cfg = get_settings()
        now = utcnow()
        jti = uuid.uuid4().hex
        claims = {
            "user_id": int(user.sys_user_id),
            "username": user.username,
            "perm_version": int(user.perm_version),
            "jti": jti,
            "iat": int(now.timestamp()),
            "exp": now + timedelta(minutes=cfg.access_token_expire_min),
        }
        token = jwt.encode(claims, cfg.jwt_secret, algorithm=cfg.jwt_algorithm)
        session = current_session()
        assert session is not None
        session.add(
            SysSession(
                user_id=int(user.sys_user_id),
                token_jti=jti,
                expires_at=now + timedelta(hours=SESSION_TTL_H),
                ip=ip,
                user_agent=user_agent[:256],
            )
        )
        return token, claims

    @transactional("REQUIRED")
    def authenticate(self, username: str, password: str, ip: str = "-", user_agent: str = "-") -> dict[str, Any]:
        """本地登录：成功返回 TokenPair 视图；失败按 03 §12/§19 限流、锁定并独立审计。"""
        cfg = get_settings()
        session = current_session()
        assert session is not None

        user = session.execute(
            select(SysUser).where(SysUser.username == username)
        ).scalar_one_or_none()

        if user is None:
            record_standalone(
                event_code=EVT_LOGIN_FAILED, subject_type="USER", subject_id=username,
                result="DENIED", detail={"reason": "no_such_user"},
            )
            raise ApiError("AUTH-1001")

        if user.status == "LOCKED" or self._login_lock_active(session, username):
            record_standalone(
                event_code=EVT_ACCOUNT_LOCKED, subject_type="USER", subject_id=username,
                result="DENIED", detail={"reason": "locked"},
            )
            raise ApiError("AUTH-1004", details={"username": username})
        if user.status == "DISABLED":
            record_standalone(
                event_code=EVT_LOGIN_FAILED, subject_type="USER", subject_id=username,
                result="DENIED", detail={"reason": "disabled"},
            )
            raise ApiError("AUTH-1001")

        if not verify_password(user.password_hash, password):
            failures = self._consecutive_failures(session, username) + 1
            if failures >= cfg.login_lock_threshold:
                record_standalone(
                    event_code=EVT_ACCOUNT_LOCKED, subject_type="USER", subject_id=username,
                    result="DENIED", detail={"failures": failures},
                )
                raise ApiError("AUTH-1004", details={"username": username, "failures": failures})
            record_standalone(
                event_code=EVT_LOGIN_FAILED, subject_type="USER", subject_id=username,
                result="DENIED", detail={"failures": failures},
            )
            raise ApiError("AUTH-1001")

        # 成功：会话 + 令牌 + 成功审计（同事务，security-critical）
        token, claims = self._issue_token(user, ip, user_agent)
        user.last_login_at = utcnow()
        record(
            session,
            event_code=EVT_LOGIN_SUCCESS,
            subject_type="USER",
            subject_id=username,
            object_type="sys_session",
            object_id=claims["jti"],
            result="SUCCESS",
            detail={"ip": ip, "perm_version": int(user.perm_version)},
        )
        session.flush()
        return {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": cfg.access_token_expire_min * 60,
            "user_id": int(user.sys_user_id),
            "username": user.username,
            "perm_version": int(user.perm_version),
            "jti": claims["jti"],
        }

    # ---- 令牌与当前用户 ------------------------------------------------------

    def decode(self, token: str) -> dict[str, Any]:
        from backend.shared.security.deps import decode_token

        return decode_token(token)

    @transactional("REQUIRED")
    def current_user(self, token: str) -> dict[str, Any]:
        """current_user(token)：用户视图（含会话吊销权威校验，AUTH-1003）。"""
        claims = self.decode(token)
        session = current_session()
        assert session is not None
        self._check_session(session, str(claims.get("jti", "")))
        user = session.get(SysUser, int(claims["user_id"]))
        if user is None:
            raise ApiError("AUTH-1002")
        return {
            "user_id": int(user.sys_user_id),
            "username": user.username,
            "display_name": user.display_name,
            "org_id": user.org_id,
            "status": user.status,
            "perm_version": int(user.perm_version),
        }

    @staticmethod
    def _check_session(session: Any, jti: str) -> None:
        """会话权威校验：不存在/吊销/过期 → AUTH-1003 / AUTH-1002。"""
        if not jti:
            raise ApiError("AUTH-1002")
        row = session.execute(
            select(SysSession.revoked_at, SysSession.expires_at).where(SysSession.token_jti == jti)
        ).first()
        if row is None:
            raise ApiError("AUTH-1003")
        revoked_at, expires_at = row
        if revoked_at is not None:
            raise ApiError("AUTH-1003")
        if expires_at is not None and expires_at < utcnow():
            raise ApiError("AUTH-1002")

    @transactional("REQUIRED")
    def user_view(self, user_id: int) -> dict[str, Any]:
        """按 user_id 返回用户视图（会话已由 deps resolver 权威校验）。"""
        session = current_session()
        assert session is not None
        user = session.get(SysUser, int(user_id))
        if user is None:
            raise ApiError("AUTH-1002")
        return {
            "user_id": int(user.sys_user_id),
            "username": user.username,
            "display_name": user.display_name,
            "org_id": user.org_id,
            "status": user.status,
            "perm_version": int(user.perm_version),
        }

    @transactional("REQUIRED")
    def logout(self, token: str, operator: str = "self") -> None:
        """logout：撤销会话（写 revoked_at）+ 同事务审计。"""
        claims = self.decode(token)
        session = current_session()
        assert session is not None
        jti = str(claims.get("jti", ""))
        session.execute(
            update(SysSession)
            .where(SysSession.token_jti == jti, SysSession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
        record(
            session,
            event_code=EVT_LOGOUT,
            subject_type="USER",
            subject_id=str(claims.get("user_id")),
            object_type="sys_session",
            object_id=jti,
            result="SUCCESS",
            detail={"operator": operator},
        )

    @transactional("REQUIRED")
    def revoke_session(self, session_id: str, operator: str = "system") -> None:
        """revoke_session（管理员吊销，03 §12 契约）。session_id 传 jti 或数字 id。"""
        session = current_session()
        assert session is not None
        stmt = (
            update(SysSession)
            .where(SysSession.revoked_at.is_(None))
            .where(
                SysSession.token_jti == session_id
                if not session_id.isdigit()
                else SysSession.session_id == int(session_id)
            )
            .values(revoked_at=utcnow())
        )
        result = session.execute(stmt)
        if result.rowcount == 0:
            raise ApiError("AUTH-1003")
        record(
            session,
            event_code=EVT_LOGOUT,
            subject_type="USER",
            subject_id=None,
            object_type="sys_session",
            object_id=session_id,
            result="SUCCESS",
            detail={"operator": operator, "mode": "admin_revoke"},
        )

    # ---- 凭据密文（ID-05，06 §3.9） ------------------------------------------

    @transactional("REQUIRED")
    def put_credential(
        self, ref_key: str, secret: str, cred_type: str = "API_KEY",
        owner_module: str = "identity", expires_at: datetime | None = None,
        name: str | None = None, created_by: str = "system",
    ) -> int:
        """写入凭据密文（仅密文落库；测试/管理入口）。name 为展示名，缺省同 ref_key。"""
        session = current_session()
        assert session is not None
        entry = Credential(
            cred_type=cred_type,
            name=(name or ref_key)[:128],
            cipher_text=encrypt_secret(secret),
            key_version=1,
            ref_key=ref_key,
            expires_at=expires_at,
            rotated_at=utcnow(),
            owner_module=owner_module,
            created_by=created_by,
            updated_by=created_by,
        )
        session.add(entry)
        session.flush()
        return int(entry.credential_id)

    @transactional("REQUIRED")
    def rotate_credential(
        self, ref_key: str, secret: str, *, actor: str = "system",
    ) -> None:
        """轮换已有凭据密文（仅密文落库）；不存在时 COMMON-0404。"""
        session = current_session()
        assert session is not None
        row = session.execute(
            select(Credential).where(Credential.ref_key == ref_key)
        ).scalar_one_or_none()
        if row is None:
            raise ApiError("COMMON-0404", details={"ref": ref_key})
        row.cipher_text = encrypt_secret(secret)
        row.key_version = 1
        row.rotated_at = utcnow()
        row.updated_at = utcnow()
        row.updated_by = actor
        session.flush()

    @transactional("REQUIRED")
    def inject_credential(self, ref: str) -> str:
        """inject_credential(ref)：运行时解密返回明文（仅内存，日志不落明文，03 §12）。"""
        session = current_session()
        assert session is not None
        row = session.execute(
            select(Credential).where(Credential.ref_key == ref)
        ).scalar_one_or_none()
        if row is None:
            raise ApiError("COMMON-0404", details={"ref": ref})
        if row.expires_at is not None and row.expires_at < utcnow():
            raise ApiError("COMMON-0404", details={"ref": ref, "reason": "expired"})
        return decrypt_secret(bytes(row.cipher_text))

    @transactional("REQUIRED")
    def inject_credential_by_id(self, credential_id: int) -> str:
        """按 credential_id 解密（数据源 credential_ref 为逻辑引用；仅内存使用）。"""
        session = current_session()
        assert session is not None
        row = session.get(Credential, int(credential_id))
        if row is None:
            raise ApiError("COMMON-0404", details={"credential_id": credential_id})
        if row.expires_at is not None and row.expires_at < utcnow():
            raise ApiError("COMMON-0404", details={
                "credential_id": credential_id, "reason": "expired"})
        return decrypt_secret(bytes(row.cipher_text))

    @transactional("REQUIRED")
    def delete_credential_by_ref(self, ref_key: str, *, actor: str = "system") -> None:
        """按 ref_key 删除凭据行；不存在时静默（清理幂等）。"""
        session = current_session()
        assert session is not None
        row = session.execute(
            select(Credential).where(Credential.ref_key == ref_key)
        ).scalar_one_or_none()
        if row is not None:
            session.delete(row)
            session.flush()

    @transactional("REQUIRED")
    def list_credentials(
        self, *, keyword: str | None = None, owner_module: str | None = None,
        page: int = 1, page_size: int = 50,
    ) -> dict[str, Any]:
        """凭据元信息列表（**不含密文**）：配置页下拉选择用。"""
        session = current_session()
        assert session is not None
        cond = []
        kw = (keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            cond.append(or_(Credential.name.ilike(like),
                            Credential.ref_key.ilike(like)))
        if owner_module:
            cond.append(Credential.owner_module == str(owner_module))
        total = int(session.execute(
            select(func.count(Credential.credential_id)).where(*cond)
        ).scalar_one())
        rows = session.execute(
            select(Credential).where(*cond)
            .order_by(Credential.credential_id.desc())
            .limit(int(page_size)).offset((int(page) - 1) * int(page_size))
        ).scalars().all()
        return {
            "page": int(page), "page_size": int(page_size), "total": total,
            "items": [{
                "credential_id": int(row.credential_id),
                "ref_key": row.ref_key,
                "name": row.name,
                "cred_type": row.cred_type,
                "owner_module": row.owner_module,
                "expires_at": row.expires_at,
                "rotated_at": row.rotated_at,
                "expired": bool(row.expires_at is not None and row.expires_at < utcnow()),
            } for row in rows],
        }

    @transactional("REQUIRED")
    def credential_meta(self, credential_id: int) -> dict[str, Any]:
        """凭据元信息（**不含密文**）：数据源表单回显与存在性校验。"""
        session = current_session()
        assert session is not None
        row = session.get(Credential, int(credential_id))
        if row is None:
            raise ApiError("COMMON-0404", details={"credential_id": credential_id})
        return {
            "credential_id": int(row.credential_id),
            "ref_key": row.ref_key,
            "name": row.name,
            "cred_type": row.cred_type,
            "owner_module": row.owner_module,
            "expires_at": row.expires_at,
            "rotated_at": row.rotated_at,
            "expired": bool(row.expires_at is not None and row.expires_at < utcnow()),
        }

    @transactional("REQUIRED")
    def delete_credential(self, credential_id: int, *, actor: str = "api") -> None:
        """删除凭据（仅元数据 + 密文行；已引用该 ID 的数据源将无法解密，调用方须先解绑）。"""
        session = current_session()
        assert session is not None
        row = session.get(Credential, int(credential_id))
        if row is None:
            raise ApiError("COMMON-0404", details={"credential_id": credential_id})
        session.delete(row)
        session.flush()

    # ---- 组织（06 §3.2；org_path 物化路径） ----------------------------------

    @transactional("REQUIRED")
    def create_org(self, code: str, name: str, parent_id: int | None = None) -> int:
        session = current_session()
        assert session is not None
        if parent_id is None:
            org_path = "/"
            org_level = 1
            parent_path = ""
        else:
            parent = session.get(SysOrg, parent_id)
            if parent is None:
                raise ApiError("COMMON-0404", details={"org_id": parent_id})
            parent_path = parent.org_path
            org_level = int(parent.org_level) + 1
            org_path = parent_path
        if org_level > 8:
            raise ApiError("COMMON-0422", details={"reason": "org_depth_exceeded"})
        org = SysOrg(
            code=code, name=name, parent_id=parent_id,
            org_level=org_level,
            org_path=f"/tmp-{uuid.uuid4().hex}/",  # 金仓空串即 NULL，先占位再回填
        )
        session.add(org)
        session.flush()
        org.org_path = f"{org_path}{org.org_id}/"
        session.flush()
        return int(org.org_id)

    @transactional("REQUIRED")
    def move_user(self, user_id: str, org_id: str, operator: str = "system") -> None:
        """move_user：组织变更 → 同事务递增该用户 perm_version（06 §3.5）+ 审计。"""
        session = current_session()
        assert session is not None
        user = session.get(SysUser, int(user_id))
        org = session.get(SysOrg, int(org_id))
        if user is None or org is None:
            raise ApiError("COMMON-0404", details={"user_id": user_id, "org_id": org_id})
        old_org = user.org_id
        user.org_id = int(org_id)
        # 跨模块唯一合法路径：Y.service（perm_version 传播逻辑归 authorization）
        from backend.core.modules.authorization.service import AuthorizationService

        AuthorizationService.bump_perm_version(session, [int(user_id)])
        record(
            session,
            event_code=EVT_ORG_MOVED,
            subject_type="USER",
            subject_id=str(user_id),
            object_type="sys_user",
            object_id=str(user_id),
            result="SUCCESS",
            detail={"from_org": old_org, "to_org": int(org_id), "operator": operator},
        )

    # ---- 管理端：用户 ----

    @transactional("REQUIRED")
    def list_users(
        self, keyword: str | None = None, status: str | None = None,
        org_id: int | None = None, page: int = 1, page_size: int = 20,
    ) -> dict[str, Any]:
        """用户分页（管理页）：带角色码与组织名，不返回口令哈希。"""
        session = current_session()
        assert session is not None
        conds = []
        if keyword:
            like = f"%{keyword.strip()}%"
            conds.append(SysUser.username.ilike(like) | SysUser.display_name.ilike(like))
        if status:
            conds.append(SysUser.status == status)
        if org_id is not None:
            conds.append(SysUser.org_id == int(org_id))
        total = int(session.execute(
            select(func.count()).select_from(SysUser).where(*conds)
        ).scalar_one())
        rows = session.execute(
            select(SysUser).where(*conds)
            .order_by(SysUser.sys_user_id).offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()

        org_ids = sorted({int(u.org_id) for u in rows if u.org_id is not None})
        org_names: dict[int, str] = {}
        if org_ids:
            org_names = {
                int(o.org_id): o.name for o in session.execute(
                    select(SysOrg).where(SysOrg.org_id.in_(org_ids))
                ).scalars().all()
            }
        from backend.core.modules.authorization.service import AuthorizationService

        roles_map = AuthorizationService.roles_for_users(
            session, [int(u.sys_user_id) for u in rows])
        items = [
            {
                "user_id": int(u.sys_user_id),
                "username": u.username,
                "display_name": u.display_name,
                "org_id": u.org_id,
                "org_name": org_names.get(int(u.org_id)) if u.org_id is not None else None,
                "status": u.status,
                "perm_version": int(u.perm_version),
                "roles": roles_map.get(int(u.sys_user_id), []),
                "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
            for u in rows
        ]
        return {"items": items, "page": page, "page_size": page_size, "total": total}

    @transactional("REQUIRED")
    def user_detail(self, user_id: int) -> dict[str, Any]:
        """单用户详情（管理页编辑回填）：角色码 + 组织名，无口令。"""
        session = current_session()
        assert session is not None
        user = session.get(SysUser, int(user_id))
        if user is None:
            raise ApiError("COMMON-0404", details={"user_id": user_id})
        org_name = None
        if user.org_id is not None:
            org = session.get(SysOrg, int(user.org_id))
            org_name = org.name if org is not None else None
        from backend.core.modules.authorization.service import AuthorizationService

        roles = AuthorizationService.roles_for_users(session, [int(user_id)])
        return {
            "user_id": int(user.sys_user_id),
            "username": user.username,
            "display_name": user.display_name,
            "org_id": user.org_id,
            "org_name": org_name,
            "status": user.status,
            "perm_version": int(user.perm_version),
            "roles": roles.get(int(user_id), []),
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
            "created_at": user.created_at.isoformat() if user.created_at else None,
        }

    @transactional("REQUIRED")
    def create_user(        self, username: str, password: str, display_name: str,
        org_id: int | None = None, role_ids: list[int] | None = None,
        status: str = "ACTIVE", operator: str = "api",
    ) -> int:
        session = current_session()
        assert session is not None
        username = username.strip()
        if len(username) < 3:
            raise ApiError("COMMON-0422", details={
                "field": "username", "reason": "too_short"})
        if len(password) < 8:
            raise ApiError("COMMON-0422", details={
                "field": "password", "reason": "min_length_8"})
        if status not in ("ACTIVE", "LOCKED", "DISABLED"):
            raise ApiError("COMMON-0422", details={"field": "status", "reason": "invalid_status"})
        dup = session.execute(
            select(SysUser).where(SysUser.username == username)).scalar_one_or_none()
        if dup is not None:
            raise ApiError("COMMON-0409", details={
                "reason": "username_exists", "username": username})
        if org_id is not None and session.get(SysOrg, int(org_id)) is None:
            raise ApiError("COMMON-0404", details={"org_id": org_id})
        user = SysUser(
            username=username, password_hash=hash_password(password),
            display_name=display_name or username, org_id=org_id, status=status,
            perm_version=1, created_by=operator, updated_by=operator,
        )
        session.add(user)
        session.flush()
        if role_ids:
            from backend.core.modules.authorization.service import AuthorizationService

            AuthorizationService().set_user_roles(
                int(user.sys_user_id), role_ids, operator=operator)
        record(
            session, event_code=EVT_USER_CHANGED, subject_type="USER",
            subject_id=str(user.sys_user_id), object_type="sys_user",
            object_id=str(user.sys_user_id), result="SUCCESS",
            detail={"action": "create", "username": username, "operator": operator},
        )
        return int(user.sys_user_id)

    @transactional("REQUIRED")
    def update_user(
        self, user_id: int, display_name: str | None = None,
        org_id: int | None = None, status: str | None = None,
        password: str | None = None, operator: str = "api",
        change_org: bool = False,
    ) -> None:
        session = current_session()
        assert session is not None
        user = session.get(SysUser, int(user_id))
        if user is None:
            raise ApiError("COMMON-0404", details={"user_id": user_id})
        if status is not None and status not in ("ACTIVE", "LOCKED", "DISABLED"):
            raise ApiError("COMMON-0422", details={"field": "status", "reason": "invalid_status"})
        if password is not None:
            if len(password) < 8:
                raise ApiError("COMMON-0422", details={
                    "field": "password", "reason": "min_length_8"})
            user.password_hash = hash_password(password)
        if display_name is not None:
            user.display_name = display_name
        if status is not None:
            user.status = status
        if change_org:
            if org_id is not None and session.get(SysOrg, int(org_id)) is None:
                raise ApiError("COMMON-0404", details={"org_id": org_id})
            user.org_id = org_id
            from backend.core.modules.authorization.service import AuthorizationService

            AuthorizationService.bump_perm_version(session, [int(user_id)])
        user.updated_at = utcnow()
        user.updated_by = operator
        session.flush()
        record(
            session, event_code=EVT_USER_CHANGED, subject_type="USER",
            subject_id=str(user_id), object_type="sys_user",
            object_id=str(user_id), result="SUCCESS",
            detail={"action": "update", "fields": [k for k, v in {
                "display_name": display_name, "org_id": org_id if change_org else None,
                "status": status, "password": "***" if password else None,
            }.items() if v is not None], "operator": operator},
        )

    @transactional("REQUIRED")
    def delete_user(
        self, user_id: int, *, operator: str, actor_id: int | None = None,
    ) -> None:
        """删除用户（硬删除 + 清理关联）。

        守卫（COMMON-0409）：
        - 不能删除当前登录账号；
        - 不能删除最后一个启用中的管理员（ADMIN 角色）。
        清理：sys_session / sys_user_role / resource_grant(USER)；
        sys_api_key.owner_user_id 与 embed_token.issued_by_user_id 置空（保留令牌审计）。
        """
        session = current_session()
        assert session is not None
        target_id = int(user_id)
        user = session.get(SysUser, target_id)
        if user is None:
            raise ApiError("COMMON-0404", details={"user_id": user_id})
        if actor_id is not None and int(actor_id) == target_id:
            raise ApiError("COMMON-0409", details={"reason": "cannot_delete_self"})

        username = user.username

        from backend.core.modules.authorization.service import AuthorizationService

        authz = AuthorizationService()
        if authz.count_other_active_admins(session, target_id) <= 0 and \
                authz.user_has_role_code(session, target_id, "ADMIN"):
            raise ApiError("COMMON-0409", details={"reason": "last_admin_protected"})

        username = user.username
        session.execute(delete(SysSession).where(SysSession.user_id == target_id))
        authz.purge_user_bindings(session, target_id)
        from backend.core.modules.identity.models import EmbedToken, SysApiKey

        session.execute(update(SysApiKey).where(
            SysApiKey.owner_user_id == target_id).values(owner_user_id=None))
        session.execute(update(EmbedToken).where(
            EmbedToken.issued_by_user_id == target_id).values(issued_by_user_id=None))
        session.delete(user)
        session.flush()
        record(
            session, event_code=EVT_USER_CHANGED, subject_type="USER",
            subject_id=str(target_id), object_type="sys_user",
            object_id=str(target_id), result="SUCCESS",
            detail={"action": "delete", "username": username, "operator": operator},
        )

    # ---- 管理端：组织 ----

    @transactional("REQUIRED")
    def list_orgs(self) -> list[dict[str, Any]]:
        session = current_session()
        assert session is not None
        orgs = session.execute(
            select(SysOrg).order_by(SysOrg.org_path)
        ).scalars().all()
        user_counts = dict(session.execute(
            select(SysUser.org_id, func.count()).group_by(SysUser.org_id)
        ).all())
        return [
            {
                "org_id": int(o.org_id),
                "parent_id": o.parent_id,
                "code": o.code,
                "name": o.name,
                "org_path": o.org_path,
                "org_level": int(o.org_level),
                "status": o.status,
                "user_count": int(user_counts.get(o.org_id, 0)),
            }
            for o in orgs
        ]

    @transactional("REQUIRED")
    def update_org(
        self, org_id: int, name: str | None = None, status: str | None = None,
        operator: str = "api",
    ) -> None:
        session = current_session()
        assert session is not None
        org = session.get(SysOrg, int(org_id))
        if org is None:
            raise ApiError("COMMON-0404", details={"org_id": org_id})
        if status is not None and status not in ("ACTIVE", "DISABLED"):
            raise ApiError("COMMON-0422", details={"field": "status", "reason": "invalid_status"})
        if name is not None:
            org.name = name
        if status is not None:
            org.status = status
        org.updated_at = utcnow()
        org.updated_by = operator
        session.flush()
        record(
            session, event_code=EVT_ORG_CHANGED, subject_type="ORG",
            subject_id=str(org_id), object_type="sys_org",
            object_id=str(org_id), result="SUCCESS",
            detail={"action": "update", "operator": operator},
        )

    @transactional("REQUIRED")
    def delete_org(self, org_id: int, operator: str = "api") -> None:
        session = current_session()
        assert session is not None
        org = session.get(SysOrg, int(org_id))
        if org is None:
            raise ApiError("COMMON-0404", details={"org_id": org_id})
        children = int(session.execute(
            select(func.count()).select_from(SysOrg).where(SysOrg.parent_id == int(org_id))
        ).scalar_one())
        if children:
            raise ApiError("COMMON-0409", details={
                "reason": "org_has_children", "children": children})
        members = int(session.execute(
            select(func.count()).select_from(SysUser).where(SysUser.org_id == int(org_id))
        ).scalar_one())
        if members:
            raise ApiError("COMMON-0409", details={
                "reason": "org_has_users", "user_count": members})
        session.delete(org)
        session.flush()
        record(
            session, event_code=EVT_ORG_CHANGED, subject_type="ORG",
            subject_id=str(org_id), object_type="sys_org",
            object_id=str(org_id), result="SUCCESS",
            detail={"action": "delete", "operator": operator},
        )

