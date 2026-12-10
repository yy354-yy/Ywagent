"""上游接入来源端点（M4-56；数据源管理 · 上游接口页签）。

- GET    /alert-sources                  来源列表（含最近接收、24h 条数、未闭环事件）
- POST   /alert-sources                  新建来源（生成一次性 Token）
- GET    /alert-sources/{id}             详情
- PATCH  /alert-sources/{id}             修改名称/状态/限流（CAS：expected_revision）
- POST   /alert-sources/{id}/rotate-token 轮换 Token（明文只返回一次）
- DELETE /alert-sources/{id}             删除（已有事件的来源需先停用）

权限：ingest:read / ingest:manage。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from backend.core.modules.alert.sources import SOURCE_TYPES, AlertSourceService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/alert-sources", tags=["ingest"])

_svc = AlertSourceService()


class SourceIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    source_type: str = Field(default="WEBHOOK", description=f"{'/'.join(SOURCE_TYPES)}")
    rate_limit_per_min: int = Field(default=1000, ge=1, le=1_000_000)


class SourcePatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    status: str | None = Field(default=None, max_length=16)
    rate_limit_per_min: int | None = Field(default=None, ge=1, le=1_000_000)
    expected_revision: int = Field(ge=1)


@router.get("")
def list_sources(
    _user: AuthContext = Depends(require_permission("ingest:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_sources(current_session())

    return {"data": _run()}


@router.post("")
def create_source(
    body: SourceIn,
    user: AuthContext = Depends(require_permission("ingest:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_source(
            current_session(), code=body.code, name=body.name,
            source_type=body.source_type, rate_limit_per_min=body.rate_limit_per_min,
            operator=user.username or "api")

    return {"data": _run()}


@router.get("/{source_id}")
def get_source(
    source_id: int,
    _user: AuthContext = Depends(require_permission("ingest:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_source(current_session(), source_id)

    return {"data": _run()}


@router.patch("/{source_id}")
def update_source(
    source_id: int,
    body: SourcePatchIn,
    user: AuthContext = Depends(require_permission("ingest:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude={"expected_revision"}, exclude_none=True)
        return _svc.update_source(
            current_session(), source_id,
            expected_revision=body.expected_revision, patch=patch,
            operator=user.username or "api")

    return {"data": _run()}


@router.post("/{source_id}/rotate-token")
def rotate_token(
    source_id: int,
    user: AuthContext = Depends(require_permission("ingest:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.rotate_token(
            current_session(), source_id, operator=user.username or "api")

    return {"data": _run()}


@router.delete("/{source_id}", status_code=204)
def delete_source(
    source_id: int,
    user: AuthContext = Depends(require_permission("ingest:manage")),  # noqa: B008
) -> None:
    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        _svc.delete_source(current_session(), source_id, operator=user.username or "api")

    _run()
