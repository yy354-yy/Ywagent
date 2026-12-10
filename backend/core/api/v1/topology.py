"""topology 端点（M1-AS-02/03；07 §2.2，任务卡口径）。

- POST /topology/import-yaml：YAML 导入（显式 publish 参数，false=只构建到 READY，
  true=构建+发布，同事务激活）。
- GET /topology/active：active_build_id 与统计。
权限：topology:read / topology:publish（backend/shared/security/permissions.py）。
Router 只做参数校验与 Service 调用（AGENTS.md 原则 6）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.topology.relation_sources import (
    GraphRelationSourceService,
)
from backend.core.modules.topology.service import TopologyService
from backend.shared.common.errors import ApiError
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/topology", tags=["topology"])


class ImportYamlIn(BaseModel):
    """YAML 导入请求（assets + relations；publish 显式发布开关）。"""

    yaml: str
    publish: bool = False


class PreviewYamlIn(BaseModel):
    yaml: str


class RevisionIn(BaseModel):
    expected_revision: int


class PurgeIn(BaseModel):
    retention_days: int = 30


class RelationSourceIn(BaseModel):
    """关系接入配置：数据源 + 取数配置 + 字段映射（不保存业务数据行）。"""

    name: str = Field(min_length=1, max_length=128)
    datasource_id: int = Field(ge=1)
    config_json: dict = Field(default_factory=dict)
    mapping_json: dict = Field(default_factory=dict)
    status: str = Field(default="ACTIVE", pattern="^(ACTIVE|DISABLED)$")


class RelationSourcePatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    datasource_id: int | None = Field(default=None, ge=1)
    config_json: dict | None = None
    mapping_json: dict | None = None
    status: str | None = Field(default=None, pattern="^(ACTIVE|DISABLED)$")
    expected_revision: int = Field(ge=1)


class RelationBuildIn(BaseModel):
    publish: bool = False


class RelationDraftIn(BaseModel):
    """未保存预览：与保存请求同构，但不产生关系来源记录。"""

    datasource_id: int = Field(ge=1)
    config_json: dict = Field(default_factory=dict)
    mapping_json: dict = Field(default_factory=dict)
    name: str = Field(default="草稿", max_length=128)


def _operator(user: Any) -> str:
    return getattr(user, "username", None) or "operator"


@router.post("/import-yaml")
def import_yaml(
    body: ImportYamlIn,
    user: Any = Depends(require_permission("topology:publish")),
) -> dict:
    """导入对象与 DEPENDS_ON 等关系 → 构建 → 校验 →（可选）发布激活。"""
    result = TopologyService().import_assets_yaml(
        body.yaml, publish=body.publish,
        operator=_operator(user),
    )
    return {"data": result}


@router.post("/preview")
def preview_yaml(
    body: PreviewYamlIn,
    user: Any = Depends(require_permission("topology:build")),
) -> dict:
    """五 Tab 预览：数据预览/节点对象/关系预览（只读，不写库不写图）。"""
    return {"data": TopologyService().preview_yaml(body.yaml, operator=_operator(user))}


@router.get("/relation-sources")
def list_relation_sources(
    _user: Any = Depends(require_permission("topology:read")),
) -> dict:
    """关系接入列表（库表/接口 → 图谱关系的可复用配置）。"""
    return {"data": GraphRelationSourceService().list_sources()}


@router.post("/relation-sources")
def create_relation_source(
    body: RelationSourceIn,
    user: Any = Depends(require_permission("topology:build")),
) -> dict:
    return {"data": GraphRelationSourceService().create_source(
        name=body.name, datasource_id=body.datasource_id,
        config=body.config_json, mapping=body.mapping_json,
        status=body.status, operator=_operator(user))}


@router.post("/relation-sources/preview-draft")
def preview_relation_draft(
    body: RelationDraftIn,
    _user: Any = Depends(require_permission("topology:build")),
) -> dict:
    """未保存预览：当前表单参数实时取数，不落库、不写图。"""
    return {"data": GraphRelationSourceService().preview_draft(
        datasource_id=body.datasource_id, config=body.config_json,
        mapping=body.mapping_json, name=body.name)}


@router.get("/relation-sources/{relation_source_id}")
def get_relation_source(
    relation_source_id: int,
    _user: Any = Depends(require_permission("topology:read")),
) -> dict:
    return {"data": GraphRelationSourceService().get_source(relation_source_id)}


@router.patch("/relation-sources/{relation_source_id}")
def update_relation_source(
    relation_source_id: int,
    body: RelationSourcePatchIn,
    user: Any = Depends(require_permission("topology:build")),
) -> dict:
    values = {k: v for k, v in body.model_dump().items()
              if k != "expected_revision" and v is not None}
    return {"data": GraphRelationSourceService().update_source(
        relation_source_id, values=values,
        expected_revision=body.expected_revision, operator=_operator(user))}


@router.delete("/relation-sources/{relation_source_id}")
def delete_relation_source(
    relation_source_id: int,
    user: Any = Depends(require_permission("topology:build")),
) -> dict:
    GraphRelationSourceService().delete_source(
        relation_source_id, operator=_operator(user))
    return {"data": {"deleted": relation_source_id}}


@router.post("/relation-sources/{relation_source_id}/preview")
def preview_relation_source(
    relation_source_id: int,
    _user: Any = Depends(require_permission("topology:build")),
) -> dict:
    """只读预览：实时取数并投影成关系边，不建构建记录、不写图。"""
    return {"data": GraphRelationSourceService().preview(relation_source_id)}


@router.post("/relation-sources/{relation_source_id}/build")
def build_relation_source(
    relation_source_id: int,
    body: RelationBuildIn,
    user: AuthContext = Depends(require_permission("topology:build")),
) -> dict:
    """按关系来源一键构建；publish=true 还需 topology:publish 权限。"""
    if body.publish and "topology:publish" not in user.permission_codes:
        raise ApiError("AUTH-1403", details={"required": ["topology:publish"]})
    return {"data": GraphRelationSourceService().build(
        relation_source_id, publish=body.publish, operator=_operator(user))}


@router.get("/builds")
def list_builds(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    status: str | None = None,
    _user: Any = Depends(require_permission("topology:read")),
) -> dict:
    """构建记录 Tab：版本列表（新构建在前，含 ACTIVE/SUPERSEDED 投影）。"""
    from backend.shared.persistence.base import current_session, transactional

    @transactional()
    def _run() -> dict:
        return TopologyService().list_builds(
            current_session(), status=status, page=page, page_size=page_size)

    data = _run()
    return {"data": data["items"], "page": data["page"],
            "page_size": data["page_size"], "total": data["total"]}


@router.get("/builds/{build_id}")
def get_build(
    build_id: int,
    _user: Any = Depends(require_permission("topology:read")),
) -> dict:
    """构建详情（计数/校验报告/revision/投影）。"""
    return {"data": TopologyService().get_build(build_id)}


@router.post("/builds/{build_id}/publish")
def publish_build(
    build_id: int,
    body: RevisionIn,
    user: Any = Depends(require_permission("topology:publish")),
) -> dict:
    """发布 READY 批次（CAS + 指针切换 + 激活历史，同事务）。"""
    return {"data": TopologyService().publish_build(
        build_id, expected_revision=body.expected_revision,
        operator=_operator(user))}


@router.post("/builds/{build_id}/abort")
def abort_build(
    build_id: int,
    body: RevisionIn,
    user: Any = Depends(require_permission("topology:publish")),
) -> dict:
    """人工中止（BUILDING/READY → ABORTED，清理批次 + 审计）。"""
    return {"data": TopologyService().abort_build(
        build_id, expected_revision=body.expected_revision,
        operator=_operator(user))}


@router.get("/graph")
def read_graph(
    build_id: int | None = None,
    limit: int = Query(default=500, ge=1, le=500),
    _user: Any = Depends(require_permission("topology:read")),
) -> dict:
    """拓扑浏览 Tab：指定/活动批次的节点与边（只读、上限 500）。"""
    return {"data": TopologyService().read_graph(build_id, limit=limit)}


@router.post("/purge")
def purge_builds(
    body: PurgeIn,
    user: Any = Depends(require_permission("topology:publish")),
) -> dict:
    """旧版本清理（beat graph.build_purge 的手动入口，引用检查后清理）。"""
    return {"data": TopologyService().purge_expired(
        retention_days=body.retention_days, operator=_operator(user))}


@router.get("/active")
def active_topology(
    _user: Any = Depends(require_permission("topology:read")),
) -> dict:
    """当前活动图谱版本指针（active_build_id + 统计）。"""
    return {"data": TopologyService().active_topology()}
