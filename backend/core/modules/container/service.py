"""container 域 Service（M4-02；03 §11、04 §13、06 §11.5–11.10）。

- 项目/镜像版本/部署环境/编排模板登记与查询；
- 发布流程：CREATED → 审批（四眼）→ APPROVED → DEPLOYING（checkpoint 必填、
  Registry 经 EgressGuard）→ HEALTH_CHECKING → SUCCEEDED/FAILED →
  ROLLING_BACK → ROLLED_BACK；
- 不暴露 Docker Socket：本层只登记与推进状态，真实执行为独立身份的
  q.task.long 执行器；
- 每次发布生成变更事件（资产/时间/版本号），供诊断参考。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from backend.core.modules.asset.service import AssetService
from backend.core.modules.audit.service import record
from backend.core.modules.container.models import (
    ApprovalRecord,
    ContainerProject,
    ContainerVersion,
    DeployEnvironment,
    Deployment,
    DeployTemplate,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import iso_utc, utcnow
from backend.shared.security.egress import EgressDenied, guard_from_settings

ST_CREATED = "CREATED"
ST_APPROVED = "APPROVED"
ST_CANCELED = "CANCELED"
ST_DEPLOYING = "DEPLOYING"
ST_HEALTH_CHECKING = "HEALTH_CHECKING"
ST_SUCCEEDED = "SUCCEEDED"
ST_FAILED = "FAILED"
ST_ROLLING_BACK = "ROLLING_BACK"
ST_ROLLED_BACK = "ROLLED_BACK"

DECISION_APPROVED = "APPROVED"
DECISION_REJECTED = "REJECTED"
APPROVAL_PENDING = "PENDING"
APPROVAL_DECIDED = "DECIDED"

APPROVAL_DEPLOY = "DEPLOY"
APPROVAL_DEPLOY_CANCEL = "DEPLOY_CANCEL"

EVT_PROJECT_CREATED = "container_project_created"
EVT_DEPLOYMENT_CREATED = "deployment_created"
EVT_DEPLOYMENT_APPROVED = "deployment_approved"
EVT_DEPLOYMENT_STARTED = "deployment_started"
EVT_DEPLOYMENT_FINISHED = "deployment_finished"
EVT_DEPLOYMENT_ROLLED_BACK = "deployment_rolled_back"
EVT_DEPLOYMENT_CANCELED = "deployment_canceled"


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


class ContainerService:
    """容器项目与发布（Router / worker 只经本类）。"""

    # ── 项目 ───────────────────────────────────────────────────────────────
    def list_projects(self, session: Any) -> list[dict]:
        rows = session.execute(
            select(ContainerProject).order_by(ContainerProject.project_id)
        ).scalars().all()
        return [self._project_view(r) for r in rows]

    def get_project(self, session: Any, project_id: int) -> dict:
        return self._project_view(self._project_or_404(session, project_id))

    def create_project(self, session: Any, *, code: str, name: str,
                       registry_url: str, asset_id: int | None = None,
                       credential_id: int | None = None,
                       operator: str = "system") -> dict:
        code = (code or "").strip()
        name = (name or "").strip()
        registry_url = (registry_url or "").strip()
        if not code or not name or not registry_url:
            raise ApiError("COMMON-0422", details={
                "field": "code/name/registry_url"})
        exists = session.execute(
            select(ContainerProject.project_id)
            .where(ContainerProject.code == code)
        ).scalar_one_or_none()
        if exists is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "container_project", "code": code})
        if asset_id is not None:
            active = AssetService().filter_active_ids(session, [int(asset_id)])
            if not active:
                raise ApiError("COMMON-0404", details={
                    "resource": "asset", "asset_id": asset_id})
        row = ContainerProject(
            public_id=new_public_id(), code=code[:64], name=name[:128],
            registry_url=registry_url[:512],
            asset_id=int(asset_id) if asset_id is not None else None,
            credential_id=int(credential_id) if credential_id is not None else None,
            created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        record(session, event_code=EVT_PROJECT_CREATED, subject_type="CONTAINER",
               subject_id=row.public_id, object_type="container_project",
               object_id=str(row.project_id),
               detail={"code": code, "asset_id": asset_id}, created_by=operator)
        return self._project_view(row)

    @staticmethod
    def _project_or_404(session: Any, project_id: int) -> ContainerProject:
        row = session.get(ContainerProject, int(project_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "container_project", "project_id": project_id})
        return row

    @staticmethod
    def _project_view(row: ContainerProject) -> dict:
        return {
            "project_id": int(row.project_id), "public_id": row.public_id,
            "code": row.code, "name": row.name,
            "registry_url": row.registry_url,
            "asset_id": int(row.asset_id) if row.asset_id is not None else None,
            "credential_id": int(row.credential_id)
            if row.credential_id is not None else None,
            "revision": int(row.revision),
        }

    # ── 镜像版本 ───────────────────────────────────────────────────────────
    def add_version(self, session: Any, project_id: int, *,
                    version_tag: str, image_digest: str,
                    build_at: datetime | None = None,
                    build_meta: dict | None = None,
                    operator: str = "system") -> dict:
        self._project_or_404(session, project_id)
        version_tag = (version_tag or "").strip()
        image_digest = (image_digest or "").strip()
        if not version_tag or not image_digest:
            raise ApiError("COMMON-0422", details={
                "field": "version_tag/image_digest"})
        dup = session.execute(
            select(ContainerVersion.version_id).where(
                ContainerVersion.project_id == int(project_id),
                ContainerVersion.image_digest == image_digest)
        ).scalar_one_or_none()
        if dup is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "container_version",
                "reason": "duplicate_digest", "image_digest": image_digest})
        row = ContainerVersion(
            public_id=new_public_id(), project_id=int(project_id),
            version_tag=version_tag[:128], image_digest=image_digest[:128],
            build_at=build_at or utcnow(), build_meta_json=build_meta or {},
            created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        return self._version_view(row)

    def list_versions(self, session: Any, project_id: int) -> list[dict]:
        self._project_or_404(session, project_id)
        rows = session.execute(
            select(ContainerVersion)
            .where(ContainerVersion.project_id == int(project_id))
            .order_by(ContainerVersion.version_id.desc())
        ).scalars().all()
        return [self._version_view(r) for r in rows]

    @staticmethod
    def _version_view(row: ContainerVersion) -> dict:
        return {
            "version_id": int(row.version_id), "public_id": row.public_id,
            "project_id": int(row.project_id), "version_tag": row.version_tag,
            "image_digest": row.image_digest,
            "build_at": iso_utc(_as_utc(row.build_at)) if row.build_at else None,
            "build_meta": row.build_meta_json or {},
        }

    @staticmethod
    def _version_or_404(session: Any, version_id: int) -> ContainerVersion:
        row = session.get(ContainerVersion, int(version_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "container_version", "version_id": version_id})
        return row

    # ── 环境 / 模板 ────────────────────────────────────────────────────────
    def list_environments(self, session: Any) -> list[dict]:
        rows = session.execute(
            select(DeployEnvironment).order_by(DeployEnvironment.environment_id)
        ).scalars().all()
        return [self._env_view(r) for r in rows]

    def create_environment(self, session: Any, *, code: str, name: str,
                           executor_identity: str,
                           constraints: dict | None = None,
                           operator: str = "system") -> dict:
        code = (code or "").strip()
        name = (name or "").strip()
        executor_identity = (executor_identity or "").strip()
        if not code or not name or not executor_identity:
            raise ApiError("COMMON-0422", details={
                "field": "code/name/executor_identity"})
        dup = session.execute(
            select(DeployEnvironment.environment_id)
            .where(DeployEnvironment.code == code)
        ).scalar_one_or_none()
        if dup is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "deploy_environment", "code": code})
        row = DeployEnvironment(
            public_id=new_public_id(), code=code[:64], name=name[:128],
            executor_identity=executor_identity[:128],
            constraints_json=constraints or {},
            created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        return self._env_view(row)

    @staticmethod
    def _env_view(row: DeployEnvironment) -> dict:
        return {
            "environment_id": int(row.environment_id), "public_id": row.public_id,
            "code": row.code, "name": row.name,
            "executor_identity": row.executor_identity,
            "constraints": row.constraints_json or {},
            "revision": int(row.revision),
        }

    def list_templates(self, session: Any) -> list[dict]:
        rows = session.execute(
            select(DeployTemplate).order_by(
                DeployTemplate.code, DeployTemplate.version.desc())
        ).scalars().all()
        return [self._template_view(r) for r in rows]

    def create_template(self, session: Any, *, code: str,
                        content: dict | None = None, version: int | None = None,
                        operator: str = "system") -> dict:
        code = (code or "").strip()
        if not code:
            raise ApiError("COMMON-0422", details={"field": "code"})
        if version is None:
            current = session.execute(
                select(DeployTemplate.version)
                .where(DeployTemplate.code == code)
                .order_by(DeployTemplate.version.desc()).limit(1)
            ).scalar_one_or_none()
            version = int(current or 0) + 1
        dup = session.execute(
            select(DeployTemplate.template_id).where(
                DeployTemplate.code == code,
                DeployTemplate.version == int(version))
        ).scalar_one_or_none()
        if dup is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "deploy_template", "code": code, "version": version})
        row = DeployTemplate(
            public_id=new_public_id(), code=code[:64],
            version=int(version), content_json=content or {},
            created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        return self._template_view(row)

    @staticmethod
    def _template_view(row: DeployTemplate) -> dict:
        return {
            "template_id": int(row.template_id), "public_id": row.public_id,
            "code": row.code, "version": int(row.version),
            "content": row.content_json or {},
        }

    @staticmethod
    def _env_or_404(session: Any, environment_id: int) -> DeployEnvironment:
        row = session.get(DeployEnvironment, int(environment_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "deploy_environment",
                "environment_id": environment_id})
        return row

    # ── 发布 ───────────────────────────────────────────────────────────────
    def create_deployment(self, session: Any, *, project_id: int, version_id: int,
                          environment_id: int, template_id: int,
                          requested_by: str = "system") -> dict:
        project = self._project_or_404(session, project_id)
        version = self._version_or_404(session, version_id)
        environment = self._env_or_404(session, environment_id)
        template = session.get(DeployTemplate, int(template_id))
        if template is None:
            raise ApiError("COMMON-0404", details={
                "resource": "deploy_template", "template_id": template_id})
        if int(version.project_id) != int(project.project_id):
            raise ApiError("COMMON-0422", details={
                "field": "version_id", "reason": "version_not_in_project"})
        now = utcnow()
        deployment = Deployment(
            public_id=new_public_id(), project_id=int(project.project_id),
            version_id=int(version.version_id),
            environment_id=int(environment.environment_id),
            template_version_id=int(template.template_id),
            status=ST_CREATED,
            change_event_json={
                "project_id": int(project.project_id),
                "project_code": project.code,
                "asset_id": int(project.asset_id)
                if project.asset_id is not None else None,
                "version_id": int(version.version_id),
                "version_tag": version.version_tag,
                "image_digest": version.image_digest,
                "environment_id": int(environment.environment_id),
                "environment_code": environment.code,
                "requested_at": iso_utc(now),
                "result": ST_CREATED,
            },
            created_by=requested_by, updated_by=requested_by,
        )
        session.add(deployment)
        session.flush()
        approval = ApprovalRecord(
            public_id=new_public_id(), approval_type=APPROVAL_DEPLOY,
            object_type="deployment", object_id=str(deployment.deployment_id),
            applicant_id=requested_by, status=APPROVAL_PENDING,
            created_by=requested_by, updated_by=requested_by,
        )
        session.add(approval)
        session.flush()
        record(session, event_code=EVT_DEPLOYMENT_CREATED,
               subject_type="DEPLOYMENT", subject_id=deployment.public_id,
               object_type="deployment", object_id=str(deployment.deployment_id),
               detail={"applicant": requested_by,
                       "approval_id": int(approval.approval_id)},
               created_by=requested_by)
        return self.get_deployment(session, int(deployment.deployment_id))

    def list_deployments(self, session: Any, *, status: str | None = None,
                         project_id: int | None = None,
                         environment_id: int | None = None,
                         limit: int = 200) -> list[dict]:
        stmt = select(Deployment)
        if status:
            stmt = stmt.where(Deployment.status == status)
        if project_id:
            stmt = stmt.where(Deployment.project_id == int(project_id))
        if environment_id:
            stmt = stmt.where(Deployment.environment_id == int(environment_id))
        rows = session.execute(
            stmt.order_by(Deployment.deployment_id.desc())
            .limit(max(1, min(limit, 1000)))
        ).scalars().all()
        return [self._deployment_view(r) for r in rows]

    def get_deployment(self, session: Any, deployment_id: int) -> dict:
        row = self._deployment_or_404(session, deployment_id)
        view = self._deployment_view(row)
        approvals = session.execute(
            select(ApprovalRecord).where(
                ApprovalRecord.object_type == "deployment",
                ApprovalRecord.object_id == str(int(row.deployment_id)))
            .order_by(ApprovalRecord.approval_id)
        ).scalars().all()
        view["approvals"] = [self._approval_view(a) for a in approvals]
        return view

    def decide_deployment(self, session: Any, deployment_id: int, *,
                          approval_id: int, approver: str,
                          decision: str, comment: str | None = None) -> dict:
        deployment = self._deployment_or_404(session, deployment_id)
        approval = session.get(ApprovalRecord, int(approval_id))
        if approval is None or approval.object_type != "deployment" or \
                approval.object_id != str(int(deployment.deployment_id)):
            raise ApiError("COMMON-0404", details={
                "resource": "approval_record", "approval_id": approval_id})
        if approval.status != APPROVAL_PENDING:
            raise ApiError("COMMON-1409", details={
                "resource": "approval_record", "approval_id": approval_id,
                "status": approval.status})
        decision = (decision or "").upper()
        if decision not in (DECISION_APPROVED, DECISION_REJECTED):
            raise ApiError("COMMON-0422", details={"field": "decision"})
        if approver == approval.applicant_id:
            raise ApiError("COMMON-0403", details={
                "reason": "four_eyes_required",
                "applicant": approval.applicant_id})
        expected = {APPROVAL_DEPLOY: ST_CREATED,
                    APPROVAL_DEPLOY_CANCEL: ST_APPROVED}
        if deployment.status != expected.get(approval.approval_type):
            raise ApiError("TASK-1409", details={
                "resource": "deployment", "status": deployment.status,
                "approval_type": approval.approval_type})

        now = utcnow()
        approval.approver_id = approver
        approval.decision = decision
        approval.decided_at = now
        approval.comment = (comment or "")[:2000] or None
        approval.status = APPROVAL_DECIDED
        approval.updated_at = now
        approval.updated_by = approver
        if approval.approval_type == APPROVAL_DEPLOY:
            deployment.status = (ST_APPROVED if decision == DECISION_APPROVED
                                 else ST_CANCELED)
        else:
            deployment.status = (ST_CANCELED if decision == DECISION_APPROVED
                                 else ST_APPROVED)
        deployment.revision = int(deployment.revision) + 1
        deployment.updated_at = now
        deployment.updated_by = approver
        if deployment.status == ST_CANCELED:
            deployment.finished_at = now
            deployment.change_event_json = {
                **(deployment.change_event_json or {}), "result": ST_CANCELED}
        session.flush()
        event = (EVT_DEPLOYMENT_APPROVED
                 if deployment.status == ST_APPROVED
                 else EVT_DEPLOYMENT_CANCELED)
        record(session, event_code=event, subject_type="DEPLOYMENT",
               subject_id=deployment.public_id, object_type="deployment",
               object_id=str(deployment.deployment_id),
               detail={"decision": decision, "approver": approver,
                       "approval_id": int(approval.approval_id)},
               created_by=approver)
        return self.get_deployment(session, int(deployment.deployment_id))

    def start_deployment(self, session: Any, deployment_id: int, *,
                         checkpoint: dict | None, operator: str) -> dict:
        deployment = self._deployment_or_404(session, deployment_id)
        if deployment.status != ST_APPROVED:
            raise ApiError("TASK-1409", details={
                "resource": "deployment", "status": deployment.status})
        self._require_checkpoint(checkpoint)
        project = self._project_or_404(session, int(deployment.project_id))
        self._check_registry(project.registry_url, operator)
        now = utcnow()
        deployment.status = ST_DEPLOYING
        deployment.checkpoint_json = checkpoint or {}
        deployment.started_at = now
        deployment.revision = int(deployment.revision) + 1
        deployment.updated_at = now
        deployment.updated_by = operator
        deployment.change_event_json = {
            **(deployment.change_event_json or {}),
            "started_at": iso_utc(now), "result": ST_DEPLOYING}
        session.flush()
        record(session, event_code=EVT_DEPLOYMENT_STARTED,
               subject_type="DEPLOYMENT", subject_id=deployment.public_id,
               object_type="deployment", object_id=str(deployment.deployment_id),
               detail={"checkpoint_step": (checkpoint or {}).get("step")},
               created_by=operator)
        return self.get_deployment(session, int(deployment.deployment_id))

    def finish_deployment(self, session: Any, deployment_id: int, *,
                          health_ok: bool, health_check: dict | None = None,
                          operator: str) -> dict:
        deployment = self._deployment_or_404(session, deployment_id)
        if deployment.status != ST_DEPLOYING:
            raise ApiError("TASK-1409", details={
                "resource": "deployment", "status": deployment.status})
        now = utcnow()
        deployment.status = ST_HEALTH_CHECKING
        deployment.health_check_json = health_check or {}
        session.flush()
        deployment.status = ST_SUCCEEDED if health_ok else ST_FAILED
        deployment.finished_at = now
        deployment.revision = int(deployment.revision) + 1
        deployment.updated_at = now
        deployment.updated_by = operator
        deployment.change_event_json = {
            **(deployment.change_event_json or {}),
            "deployed_at": iso_utc(now), "result": deployment.status,
            "health_ok": bool(health_ok)}
        session.flush()
        record(session, event_code=EVT_DEPLOYMENT_FINISHED,
               subject_type="DEPLOYMENT", subject_id=deployment.public_id,
               object_type="deployment", object_id=str(deployment.deployment_id),
               detail={"health_ok": bool(health_ok),
                       "result": deployment.status}, created_by=operator)
        return self.get_deployment(session, int(deployment.deployment_id))

    def rollback_deployment(self, session: Any, deployment_id: int, *,
                            reason: str | None = None,
                            operator: str) -> dict:
        deployment = self._deployment_or_404(session, deployment_id)
        if deployment.status not in (ST_FAILED, ST_SUCCEEDED):
            raise ApiError("TASK-1409", details={
                "resource": "deployment", "status": deployment.status})
        previous = session.execute(
            select(Deployment).where(
                Deployment.environment_id == int(deployment.environment_id),
                Deployment.deployment_id < int(deployment.deployment_id),
                Deployment.status == ST_SUCCEEDED,
            ).order_by(Deployment.deployment_id.desc())
        ).scalars().first()
        now = utcnow()
        deployment.status = ST_ROLLING_BACK
        session.flush()
        deployment.rollback_of_deployment_id = (
            int(previous.deployment_id) if previous is not None else None)
        deployment.status = ST_ROLLED_BACK
        deployment.finished_at = now
        deployment.revision = int(deployment.revision) + 1
        deployment.updated_at = now
        deployment.updated_by = operator
        deployment.health_check_json = {
            **(deployment.health_check_json or {}),
            "rollback_reason": (reason or "")[:500] or None}
        deployment.change_event_json = {
            **(deployment.change_event_json or {}),
            "rolled_back_at": iso_utc(now),
            "rollback_to_version_id": int(previous.version_id)
            if previous is not None else None,
            "result": ST_ROLLED_BACK}
        session.flush()
        record(session, event_code=EVT_DEPLOYMENT_ROLLED_BACK,
               subject_type="DEPLOYMENT", subject_id=deployment.public_id,
               object_type="deployment", object_id=str(deployment.deployment_id),
               detail={"rollback_of": deployment.rollback_of_deployment_id,
                       "reason": reason}, created_by=operator)
        return self.get_deployment(session, int(deployment.deployment_id))

    def request_cancel(self, session: Any, deployment_id: int, *,
                       applicant: str) -> dict:
        deployment = self._deployment_or_404(session, deployment_id)
        if deployment.status != ST_APPROVED:
            raise ApiError("TASK-1409", details={
                "resource": "deployment", "status": deployment.status})
        pending = session.execute(
            select(ApprovalRecord.approval_id).where(
                ApprovalRecord.object_type == "deployment",
                ApprovalRecord.object_id == str(int(deployment.deployment_id)),
                ApprovalRecord.approval_type == APPROVAL_DEPLOY_CANCEL,
                ApprovalRecord.status == APPROVAL_PENDING)
        ).scalar_one_or_none()
        if pending is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "approval_record", "reason": "cancel_pending"})
        approval = ApprovalRecord(
            public_id=new_public_id(), approval_type=APPROVAL_DEPLOY_CANCEL,
            object_type="deployment", object_id=str(deployment.deployment_id),
            applicant_id=applicant, status=APPROVAL_PENDING,
            created_by=applicant, updated_by=applicant,
        )
        session.add(approval)
        session.flush()
        return self._approval_view(approval)

    # ── 内部 ───────────────────────────────────────────────────────────────
    @staticmethod
    def _require_checkpoint(checkpoint: dict | None) -> None:
        if not isinstance(checkpoint, dict) or not checkpoint:
            raise ApiError("COMMON-0422", details={
                "field": "checkpoint", "reason": "required"})
        if not (checkpoint.get("step") or checkpoint.get("token")):
            raise ApiError("COMMON-0422", details={
                "field": "checkpoint.step", "reason": "required"})

    @staticmethod
    def _check_registry(registry_url: str, operator: str) -> None:
        try:
            guard_from_settings().check_url(
                registry_url, purpose="CONTAINER_REGISTRY")
        except EgressDenied:
            raise ApiError("DS-1002", details={
                "reason": "registry_egress_denied",
                "operator": operator}) from None

    def _deployment_or_404(self, session: Any, deployment_id: int) -> Deployment:
        row = session.get(Deployment, int(deployment_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "deployment", "deployment_id": deployment_id})
        return row

    def _deployment_view(self, row: Deployment) -> dict:
        return {
            "deployment_id": int(row.deployment_id),
            "public_id": row.public_id,
            "project_id": int(row.project_id),
            "version_id": int(row.version_id),
            "environment_id": int(row.environment_id),
            "template_version_id": int(row.template_version_id),
            "status": row.status,
            "health_check": row.health_check_json or {},
            "rollback_of_deployment_id": int(row.rollback_of_deployment_id)
            if row.rollback_of_deployment_id is not None else None,
            "change_event": row.change_event_json or {},
            "checkpoint": row.checkpoint_json or {},
            "started_at": iso_utc(_as_utc(row.started_at))
            if row.started_at else None,
            "finished_at": iso_utc(_as_utc(row.finished_at))
            if row.finished_at else None,
            "revision": int(row.revision),
        }

    @staticmethod
    def _approval_view(row: ApprovalRecord) -> dict:
        return {
            "approval_id": int(row.approval_id), "public_id": row.public_id,
            "approval_type": row.approval_type,
            "object_type": row.object_type, "object_id": row.object_id,
            "applicant_id": row.applicant_id,
            "approver_id": row.approver_id,
            "decision": row.decision,
            "decided_at": iso_utc(_as_utc(row.decided_at))
            if row.decided_at else None,
            "comment": row.comment, "status": row.status,
        }
