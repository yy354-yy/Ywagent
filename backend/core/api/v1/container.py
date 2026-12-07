"""容器发布 REST 端点（M4-02；07 §2 container /container-projects、/deployments）。

- GET/POST /api/v1/container-projects                 项目列表/登记
- GET      /api/v1/container-projects/{id}            项目详情
- GET/POST /api/v1/container-projects/{id}/versions   镜像版本列表/登记
- GET/POST /api/v1/deploy-environments                部署环境列表/登记
- GET/POST /api/v1/deploy-templates                   部署模板列表/登记
- GET/POST /api/v1/deployments                        发布列表/创建（附审批单）
- GET      /api/v1/deployments/{id}                   发布详情（含审批历史）
- POST     /api/v1/deployments/{id}/approval          审批（四眼；APPROVED/REJECTED）
- POST     /api/v1/deployments/{id}/start             开始部署（checkpoint 必填）
- POST     /api/v1/deployments/{id}/finish            健康检查结果 → SUCCEEDED/FAILED
- POST     /api/v1/deployments/{id}/rollback          回滚（ROLLING_BACK→ROLLED_BACK）
- POST     /api/v1/deployments/{id}/cancel-request    取消申请（二次审批）
- POST     /api/v1/deployments/{id}/cancel            取消审批（APPROVED/REJECTED）

权限码：container:read（读）/ container:manage（维护、审批与执行）。
Router 只做参数校验与 Service 调用。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.container.service import (
    APPROVAL_DECIDED,
    APPROVAL_PENDING,
    ST_APPROVED,
    ST_CANCELED,
    ST_CREATED,
    ST_DEPLOYING,
    ST_FAILED,
    ST_HEALTH_CHECKING,
    ST_ROLLED_BACK,
    ST_ROLLING_BACK,
    ST_SUCCEEDED,
    ContainerService,
)
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(tags=["container"])

_svc = ContainerService()

_DEPLOY_STATUS = (
    f"^({ST_CREATED}|{ST_APPROVED}|{ST_CANCELED}|{ST_DEPLOYING}|"
    f"{ST_HEALTH_CHECKING}|{ST_SUCCEEDED}|{ST_FAILED}|"
    f"{ST_ROLLING_BACK}|{ST_ROLLED_BACK})$"
)


class ProjectIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    registry_url: str = Field(min_length=1, max_length=512)
    asset_id: int | None = Field(default=None, ge=1)
    credential_id: int | None = Field(default=None, ge=1)


class VersionIn(BaseModel):
    version_tag: str = Field(min_length=1, max_length=128)
    image_digest: str = Field(min_length=1, max_length=128)
    build_meta: dict = Field(default_factory=dict)


class EnvironmentIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    executor_identity: str = Field(min_length=1, max_length=128)
    constraints: dict = Field(default_factory=dict)


class TemplateIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    content: dict = Field(default_factory=dict)
    version: int | None = Field(default=None, ge=1)


class DeploymentIn(BaseModel):
    project_id: int = Field(ge=1)
    version_id: int = Field(ge=1)
    environment_id: int = Field(ge=1)
    template_id: int = Field(ge=1)


class ApprovalIn(BaseModel):
    approval_id: int = Field(ge=1)
    decision: str = Field(pattern="^(APPROVED|REJECTED)$")
    comment: str | None = Field(default=None, max_length=2000)


class StartIn(BaseModel):
    checkpoint: dict = Field(default_factory=dict)


class FinishIn(BaseModel):
    health_ok: bool
    health_check: dict = Field(default_factory=dict)


class RollbackIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


@router.get("/container-projects")
def list_projects(
    _user: AuthContext = Depends(require_permission("container:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_projects(current_session())

    return {"data": _run()}


@router.post("/container-projects")
def create_project(
    body: ProjectIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_project(
            current_session(), code=body.code, name=body.name,
            registry_url=body.registry_url, asset_id=body.asset_id,
            credential_id=body.credential_id, operator=user.username or "api")

    return {"data": _run()}


@router.get("/container-projects/{project_id}")
def get_project(
    project_id: int,
    _user: AuthContext = Depends(require_permission("container:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_project(current_session(), project_id)

    return {"data": _run()}


@router.get("/container-projects/{project_id}/versions")
def list_versions(
    project_id: int,
    _user: AuthContext = Depends(require_permission("container:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_versions(current_session(), project_id)

    return {"data": _run()}


@router.post("/container-projects/{project_id}/versions")
def add_version(
    project_id: int,
    body: VersionIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.add_version(
            current_session(), project_id, version_tag=body.version_tag,
            image_digest=body.image_digest, build_meta=body.build_meta,
            operator=user.username or "api")

    return {"data": _run()}


@router.get("/deploy-environments")
def list_environments(
    _user: AuthContext = Depends(require_permission("container:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_environments(current_session())

    return {"data": _run()}


@router.post("/deploy-environments")
def create_environment(
    body: EnvironmentIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_environment(
            current_session(), code=body.code, name=body.name,
            executor_identity=body.executor_identity,
            constraints=body.constraints, operator=user.username or "api")

    return {"data": _run()}


@router.get("/deploy-templates")
def list_templates(
    _user: AuthContext = Depends(require_permission("container:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_templates(current_session())

    return {"data": _run()}


@router.post("/deploy-templates")
def create_template(
    body: TemplateIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_template(
            current_session(), code=body.code, content=body.content,
            version=body.version, operator=user.username or "api")

    return {"data": _run()}


@router.get("/deployments")
def list_deployments(
    status: str | None = Query(default=None, pattern=_DEPLOY_STATUS),
    project_id: int | None = Query(default=None, ge=1),
    environment_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=200, ge=1, le=1000),
    _user: AuthContext = Depends(require_permission("container:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_deployments(
            current_session(), status=status, project_id=project_id,
            environment_id=environment_id, limit=limit)

    return {"data": _run()}


@router.post("/deployments")
def create_deployment(
    body: DeploymentIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_deployment(
            current_session(), project_id=body.project_id,
            version_id=body.version_id, environment_id=body.environment_id,
            template_id=body.template_id, requested_by=user.username or "api")

    return {"data": _run()}


@router.get("/deployments/{deployment_id}")
def get_deployment(
    deployment_id: int,
    _user: AuthContext = Depends(require_permission("container:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_deployment(current_session(), deployment_id)

    return {"data": _run()}


@router.post("/deployments/{deployment_id}/approval")
def decide_deployment(
    deployment_id: int,
    body: ApprovalIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.decide_deployment(
            current_session(), deployment_id, approval_id=body.approval_id,
            approver=user.username or "api", decision=body.decision,
            comment=body.comment)

    return {"data": _run()}


@router.post("/deployments/{deployment_id}/start")
def start_deployment(
    deployment_id: int,
    body: StartIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.start_deployment(
            current_session(), deployment_id, checkpoint=body.checkpoint,
            operator=user.username or "api")

    return {"data": _run()}


@router.post("/deployments/{deployment_id}/finish")
def finish_deployment(
    deployment_id: int,
    body: FinishIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.finish_deployment(
            current_session(), deployment_id, health_ok=body.health_ok,
            health_check=body.health_check, operator=user.username or "api")

    return {"data": _run()}


@router.post("/deployments/{deployment_id}/rollback")
def rollback_deployment(
    deployment_id: int,
    body: RollbackIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.rollback_deployment(
            current_session(), deployment_id, reason=body.reason,
            operator=user.username or "api")

    return {"data": _run()}


@router.post("/deployments/{deployment_id}/cancel-request")
def request_cancel(
    deployment_id: int,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.request_cancel(
            current_session(), deployment_id, applicant=user.username or "api")

    return {"data": _run()}


@router.post("/deployments/{deployment_id}/cancel")
def decide_cancel(
    deployment_id: int,
    body: ApprovalIn,
    user: AuthContext = Depends(require_permission("container:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.decide_deployment(
            current_session(), deployment_id, approval_id=body.approval_id,
            approver=user.username or "api", decision=body.decision,
            comment=body.comment)

    return {"data": _run()}


# 供状态过滤常量复用（测试/前端可读，不参与路由）
DEPLOYMENT_APPROVAL_STATES = (APPROVAL_PENDING, APPROVAL_DECIDED)
