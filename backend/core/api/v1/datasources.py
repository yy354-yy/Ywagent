"""数据源 REST 端点（M1-DS-01）——Router 只做参数校验与 Service 调用。

- GET    /api/v1/datasources            分页
- POST   /api/v1/datasources            创建（TABLE/HTTP/OBJECT，保存前 EgressGuard 校验）
- POST   /api/v1/datasources/test       存前试连（不落库）
- GET    /api/v1/datasources/egress-options  出站策略可选项（中文标签 + 放行网段）
- GET    /api/v1/datasources/{id}       详情
- PATCH  /api/v1/datasources/{id}       更新（CAS expected_revision）
- DELETE /api/v1/datasources/{id}       删除
- POST   /api/v1/datasources/{id}/test_connection
- POST   /api/v1/datasources/{id}/preview
权限码：datasource:read / datasource:write（permissions.py 登记）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.datasource.service import DataSourceService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/datasources", tags=["datasource"])

_svc = DataSourceService()

# 受控「出站策略」取值；与 Service.EGRESS_POLICIES 同源（防止大小写写错导致静默拒绝）。
EGRESS_PURPOSE_PATTERN = "^(DATASOURCE|DATASOURCE_PUBLIC)$"


class DatasourceIn(BaseModel):
    """创建/更新请求体。"""

    name: str = Field(min_length=1, max_length=128)
    type: str = Field(pattern="^(TABLE|HTTP|OBJECT)$")
    params_json: dict = Field(default_factory=dict)
    credential_ref: int | None = None
    egress_purpose: str = Field(default="DATASOURCE", pattern=EGRESS_PURPOSE_PATTERN)


class DatasourcePatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    params_json: dict | None = None
    credential_ref: int | None = None
    egress_purpose: str | None = Field(default=None, pattern=EGRESS_PURPOSE_PATTERN)
    status: str | None = Field(default=None, pattern="^(ACTIVE|DISABLED)$")
    expected_revision: int = Field(ge=1)


class PreviewIn(BaseModel):
    row_path: str | None = None


class DatasourceTestIn(BaseModel):
    """未保存试连请求：与创建同构（不含 name/status），用于表单"先测再存"。"""

    type: str = Field(pattern="^(TABLE|HTTP|OBJECT)$")
    params_json: dict = Field(default_factory=dict)
    credential_ref: int | None = None
    egress_purpose: str = Field(default="DATASOURCE", pattern=EGRESS_PURPOSE_PATTERN)


class SyncIn(BaseModel):
    """增量同步请求：stream_key 缺省取 params_json.sync.stream_key 或 default。"""

    stream_key: str | None = Field(default=None, max_length=64)


def _to_dict(ds) -> dict:
    return {
        "datasource_id": ds.datasource_id, "public_id": ds.public_id,
        "name": ds.name, "type": ds.type, "params_json": ds.params_json,
        "credential_ref": ds.credential_ref, "egress_purpose": ds.egress_purpose,
        "status": ds.status, "last_test_at": ds.last_test_at,
        "last_test_result": ds.last_test_result, "revision": ds.revision,
    }


@router.get("")
def list_datasources(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("datasource:read")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return DataSourceService.list_datasources(
            current_session(), page=page, page_size=page_size,
        )

    data = _run()
    return {"data": [_to_dict(r) for r in data["items"]],
            "page": data["page"], "page_size": data["page_size"], "total": data["total"]}


@router.post("")
def create_datasource(
    body: DatasourceIn,
    user: AuthContext = Depends(require_permission("datasource:write")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        ds = DataSourceService.create(
            current_session(), name=body.name, type_=body.type,
            params=body.params_json, egress_purpose=body.egress_purpose,
            credential_ref=body.credential_ref,
            created_by=user.username or "api",
        )
        return {"datasource_id": ds.datasource_id, "public_id": ds.public_id}

    return {"data": _run()}


@router.post("/test")
def test_datasource_params(
    body: DatasourceTestIn,
    user: AuthContext = Depends(require_permission("datasource:write")),
) -> dict:
    """存前测试：不落库、不写 last_test_*，直接返回连通性结果（ok/latency_ms/message）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return DataSourceService.test_params(
            current_session(), type_=body.type, params=body.params_json,
            credential_ref=body.credential_ref, egress_purpose=body.egress_purpose,
            actor=user.username or "api",
        )

    return {"data": _run()}


@router.get("/egress-options")
def list_egress_options(
    user: AuthContext = Depends(require_permission("datasource:read")),
) -> dict:
    """出站策略可选项（中文标签 + purpose 值 + 当前实际放行网段）。

    前端用它渲染下拉框并就地提示「该内网地址是否在放行范围内」，
    避免用户面对英文 purpose 猜含义、连不上也不知道原因。
    """
    return {"data": DataSourceService.egress_options()}


@router.get("/{datasource_id}/tables")
def list_datasource_tables(
    datasource_id: int,
    schema: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=200, ge=1, le=500),
    user: AuthContext = Depends(require_permission("datasource:read")),
) -> dict:
    """库表浏览（只读元数据）：图谱关系接入向导选表用。"""
    from backend.core.modules.datasource.schema import list_tables

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        ds = DataSourceService.get(current_session(), datasource_id)
        return list_tables(ds, schema=schema, limit=limit)

    return {"data": _run()}


@router.get("/{datasource_id}/columns")
def list_datasource_columns(
    datasource_id: int,
    schema: str = Query(min_length=1, max_length=128),
    table: str = Query(min_length=1, max_length=128),
    user: AuthContext = Depends(require_permission("datasource:read")),
) -> dict:
    """字段浏览（只读元数据）：关系接入向导选起点/终点字段用。"""
    from backend.core.modules.datasource.schema import list_columns

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        ds = DataSourceService.get(current_session(), datasource_id)
        return list_columns(ds, schema=schema, table=table)

    return {"data": _run()}


@router.get("/{datasource_id}")
def get_datasource(
    datasource_id: int,
    user: AuthContext = Depends(require_permission("datasource:read")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _to_dict(DataSourceService.get(current_session(), datasource_id))

    return {"data": _run()}


@router.patch("/{datasource_id}")
def update_datasource(
    datasource_id: int,
    body: DatasourcePatchIn,
    user: AuthContext = Depends(require_permission("datasource:write")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        values = {k: v for k, v in body.model_dump().items()
                  if k != "expected_revision" and v is not None}
        ds = DataSourceService.update(
            current_session(), datasource_id, values=values,
            expected_revision=body.expected_revision,
            updated_by=user.username or "api",
        )
        return _to_dict(ds)

    return {"data": _run()}


@router.delete("/{datasource_id}")
def delete_datasource(
    datasource_id: int,
    user: AuthContext = Depends(require_permission("datasource:write")),
) -> dict:
    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        DataSourceService.delete(current_session(), datasource_id,
                                 deleted_by=user.username or "api")

    _run()
    return {"data": {"deleted": datasource_id}}


@router.post("/{datasource_id}/test_connection")
def test_connection(
    datasource_id: int,
    user: AuthContext = Depends(require_permission("datasource:write")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return DataSourceService.test_connection(
            current_session(), datasource_id, actor=user.username or "api",
        )

    return {"data": _run()}


@router.post("/{datasource_id}/preview")
def preview_datasource(
    datasource_id: int,
    body: PreviewIn | None = None,
    user: AuthContext = Depends(require_permission("datasource:preview")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return DataSourceService.preview(
            current_session(), datasource_id,
            row_path=body.row_path if body else None,
            actor=user.username or "api",
        )

    return {"data": _run()}


def _sync_state_to_dict(state) -> dict:
    return {
        "datasource_id": int(state.datasource_id),
        "stream_key": state.stream_key,
        "cursor_json": state.cursor_json or {},
        "revision": int(state.revision),
        "last_success_at": state.last_success_at,
    }


@router.get("/{datasource_id}/sync-state")
def list_sync_states(
    datasource_id: int,
    user: AuthContext = Depends(require_permission("datasource:read")),
) -> dict:
    @transactional()
    def _run() -> list:
        from backend.shared.persistence.base import current_session

        return DataSourceService.list_sync_states(current_session(), datasource_id)

    return {"data": [_sync_state_to_dict(s) for s in _run()]}


@router.post("/{datasource_id}/sync")
def sync_datasource(
    datasource_id: int,
    body: SyncIn | None = None,
    user: AuthContext = Depends(require_permission("datasource:write")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return DataSourceService.sync_incremental(
            current_session(), datasource_id,
            stream_key=body.stream_key if body else None,
            actor=user.username or "api",
        )

    return {"data": _run()}
