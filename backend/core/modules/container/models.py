"""container 域 ORM 模型（M4-02；06 §11.5–11.10）。

- container_project：项目 + Registry + 关联资产/凭证；
- container_version：项目下的镜像版本（同项目 image_digest 唯一）；
- deploy_environment：部署目标环境（执行器身份 + 目标白名单）；
- deploy_template：部署编排模板（code + version，内容 JSON）；
- deployment：一次发布（CREATED→APPROVED→DEPLOYING→HEALTH_CHECKING→
  SUCCEEDED/FAILED→ROLLING_BACK→ROLLED_BACK，04 §13）；
- approval_record：通用审批（DEPLOY/DEPLOY_CANCEL 等，四眼原则）。

不暴露 Docker Socket：本模块只登记与推进状态，实际执行由独立身份的
q.task.long 执行器完成（03 §11）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class ContainerBase(DeclarativeBase):
    pass


class ContainerProject(ContainerBase):
    """container_project（06 §11.5）。"""

    __tablename__ = "container_project"

    project_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    registry_url: Mapped[str] = mapped_column(String(512))
    asset_id: Mapped[int | None] = mapped_column(BigInteger)
    credential_id: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class ContainerVersion(ContainerBase):
    """container_version（06 §11.6）。"""

    __tablename__ = "container_version"

    version_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    project_id: Mapped[int] = mapped_column(BigInteger)
    version_tag: Mapped[str] = mapped_column(String(128))
    image_digest: Mapped[str] = mapped_column(String(128))
    build_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    build_meta_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class DeployEnvironment(ContainerBase):
    """deploy_environment（06 §11.7）。"""

    __tablename__ = "deploy_environment"

    environment_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    executor_identity: Mapped[str] = mapped_column(String(128))
    # {"target_hosts": ["10.1.2.3"], "network": "prod"}
    constraints_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class DeployTemplate(ContainerBase):
    """deploy_template（06 §11.8）：code + version 唯一。"""

    __tablename__ = "deploy_template"

    template_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    code: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, default=1)
    content_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class Deployment(ContainerBase):
    """deployment（06 §11.9；状态机 04 §13）。"""

    __tablename__ = "deployment"

    deployment_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    project_id: Mapped[int] = mapped_column(BigInteger)
    version_id: Mapped[int] = mapped_column(BigInteger)
    environment_id: Mapped[int] = mapped_column(BigInteger)
    template_version_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default="CREATED")
    health_check_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    rollback_of_deployment_id: Mapped[int | None] = mapped_column(BigInteger)
    # {"asset_id":..., "version":..., "deployed_at":..., "result":...}
    change_event_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    checkpoint_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class ApprovalRecord(ContainerBase):
    """approval_record（06 §11.10）：通用审批。"""

    __tablename__ = "approval_record"

    approval_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    approval_type: Mapped[str] = mapped_column(String(32))
    object_type: Mapped[str] = mapped_column(String(32))
    object_id: Mapped[str] = mapped_column(String(64))
    applicant_id: Mapped[str] = mapped_column(String(64))
    approver_id: Mapped[str | None] = mapped_column(String(64))
    decision: Mapped[str | None] = mapped_column(String(16))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    comment: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")
