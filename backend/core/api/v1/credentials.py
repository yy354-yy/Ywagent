"""密钥库凭据端点（03 §12 / 06 §3.9）—— 只写密文、只回元信息。

- POST   /api/v1/credentials          写入密文，返回 credential_id（数据源/容器/HTTP 鉴权引用）
- GET    /api/v1/credentials/{id}     元信息（不含密文，供表单回显/存在性校验）
- DELETE /api/v1/credentials/{id}     删除（引用方须先解绑，否则后续解密失败）

权限码：credential:manage（shared/security/permissions.py 登记）。
明文只在此处进入进程内存，落库为 AES-256-GCM 密文（identity.service.encrypt_secret）。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.audit.service import AuditRecorder
from backend.core.modules.identity.service import IdentityService
from backend.shared.common.ids import new_public_id
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/credentials", tags=["credential"])

_svc = IdentityService()


class CredentialIn(BaseModel):
    """写入凭据：name 为展示用途，secret 只用于加密，接口不回报。"""

    name: str = Field(min_length=1, max_length=128)
    secret: str = Field(min_length=1, max_length=512)
    cred_type: str = Field(default="DB_PASSWORD", max_length=32)
    owner_module: str = Field(default="datasource", max_length=32)
    expires_at: datetime | None = None


@router.post("")
def create_credential(
    body: CredentialIn,
    user: AuthContext = Depends(require_permission("credential:manage")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        ref_key = f"cred-{new_public_id()}"
        credential_id = _svc.put_credential(
            ref_key,
            body.secret,
            cred_type=body.cred_type,
            owner_module=body.owner_module,
            expires_at=body.expires_at,
            name=body.name,
            created_by=user.username or "api",
        )
        AuditRecorder.record(
            current_session(),
            event_code="CREDENTIAL_CREATE",
            subject_type="USER",
            subject_id=user.username or str(user.user_id),
            object_type="credential",
            object_id=str(credential_id),
            detail={
                "name": body.name,
                "cred_type": body.cred_type,
                "owner_module": body.owner_module,
            },
            created_by=user.username or "api",
        )
        return {
            "credential_id": credential_id,
            "ref_key": ref_key,
            "cred_type": body.cred_type,
        }

    return {"data": _run()}


@router.get("")
def list_credentials(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    keyword: str | None = Query(default=None, max_length=128),
    owner_module: str | None = Query(default=None, max_length=32),
    user: AuthContext = Depends(require_permission("credential:manage")),  # noqa: B008
) -> dict:
    """凭据元信息列表（不含密文），供配置页下拉选择。"""
    return {"data": _svc.list_credentials(
        keyword=keyword, owner_module=owner_module,
        page=page, page_size=page_size)}


@router.get("/{credential_id}")
def get_credential(
    credential_id: int,
    user: AuthContext = Depends(require_permission("credential:manage")),
) -> dict:
    @transactional()
    def _run() -> dict:
        return _svc.credential_meta(credential_id)

    return {"data": _run()}


@router.delete("/{credential_id}")
def delete_credential(
    credential_id: int,
    user: AuthContext = Depends(require_permission("credential:manage")),
) -> dict:
    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        _svc.delete_credential(credential_id, actor=user.username or "api")
        AuditRecorder.record(
            current_session(),
            event_code="CREDENTIAL_DELETE",
            subject_type="USER",
            subject_id=user.username or str(user.user_id),
            object_type="credential",
            object_id=str(credential_id),
            created_by=user.username or "api",
        )

    _run()
    return {"data": {"deleted": credential_id}}
