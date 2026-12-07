"""SQL 模板 REST 端点（M2-AG-06；07 §2 datasource /sql-templates）。

- GET    /api/v1/sql-templates             分页（可按 status 过滤）
- POST   /api/v1/sql-templates             创建（sqlglot 校验 + JSON Schema）
- GET    /api/v1/sql-templates/{code}      详情
- PATCH  /api/v1/sql-templates/{code}      更新（CAS expected_revision）
- DELETE /api/v1/sql-templates/{code}      删除

权限码：datasource:read（读）/ datasource:manage（管理员维护）。
Router 只做参数校验与 Service 调用。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.datasource.service import DataSourceService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/sql-templates", tags=["datasource"])


class SqlTemplateIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    datasource_id: int = Field(ge=1)
    sql_text: str = Field(min_length=1)
    params_schema_json: dict = Field(default_factory=dict)
    max_rows: int = Field(default=200, ge=1, le=1000)
    timeout_s: int = Field(default=10, ge=1, le=60)
    mask_columns_json: list[str] = Field(default_factory=list)
    status: str = Field(default="DRAFT", pattern="^(DRAFT|ENABLED|DISABLED)$")


class SqlTemplatePatchIn(BaseModel):
    datasource_id: int | None = Field(default=None, ge=1)
    sql_text: str | None = Field(default=None, min_length=1)
    params_schema_json: dict | None = None
    max_rows: int | None = Field(default=None, ge=1, le=1000)
    timeout_s: int | None = Field(default=None, ge=1, le=60)
    mask_columns_json: list[str] | None = None
    status: str | None = Field(default=None, pattern="^(DRAFT|ENABLED|DISABLED)$")
    expected_revision: int = Field(ge=1)


def _to_dict(row) -> dict:
    return {
        "template_id": row.template_id, "public_id": row.public_id,
        "code": row.code, "datasource_id": row.datasource_id,
        "sql_text": row.sql_text, "params_schema_json": row.params_schema_json,
        "max_rows": row.max_rows, "timeout_s": row.timeout_s,
        "mask_columns_json": row.mask_columns_json, "status": row.status,
        "revision": row.revision,
    }


@router.get("")
def list_templates(
    status: str | None = Query(default=None, pattern="^(DRAFT|ENABLED|DISABLED)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("datasource:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return DataSourceService.list_templates(
            current_session(), status=status, page=page, page_size=page_size)

    data = _run()
    return {"data": [_to_dict(r) for r in data["items"]],
            "page": data["page"], "page_size": data["page_size"],
            "total": data["total"]}


@router.post("")
def create_template(
    body: SqlTemplateIn,
    user: AuthContext = Depends(require_permission("datasource:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        row = DataSourceService.create_template(
            current_session(), code=body.code, datasource_id=body.datasource_id,
            sql_text=body.sql_text, params_schema_json=body.params_schema_json,
            max_rows=body.max_rows, timeout_s=body.timeout_s,
            mask_columns_json=body.mask_columns_json, status=body.status,
            created_by=user.username or "api",
        )
        return {"template_id": row.template_id, "public_id": row.public_id,
                "code": row.code, "status": row.status}

    return {"data": _run()}


@router.get("/{code}")
def get_template(
    code: str,
    user: AuthContext = Depends(require_permission("datasource:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _to_dict(DataSourceService.get_template(current_session(), code))

    return {"data": _run()}


@router.patch("/{code}")
def update_template(
    code: str,
    body: SqlTemplatePatchIn,
    user: AuthContext = Depends(require_permission("datasource:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        values = {k: v for k, v in body.model_dump().items()
                  if k != "expected_revision" and v is not None}
        row = DataSourceService.update_template(
            current_session(), code, values=values,
            expected_revision=body.expected_revision,
            updated_by=user.username or "api",
        )
        return _to_dict(row)

    return {"data": _run()}


@router.delete("/{code}")
def delete_template(
    code: str,
    user: AuthContext = Depends(require_permission("datasource:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        DataSourceService.delete_template(
            current_session(), code, deleted_by=user.username or "api")

    _run()
    return {"data": {"deleted": code}}
