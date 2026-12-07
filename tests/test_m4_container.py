"""M4-02 容器发布（连真金仓；前缀 TESTCTR / pytest-m4ctr）。

覆盖：项目/版本/环境/模板登记与唯一约束、四眼审批（申请人不可自批）、
拒绝取消、checkpoint 必填、Registry EgressGuard、健康检查成功/失败、
失败回滚取上一成功发布、取消二次审批、REST 全链路、迁移结构。
不暴露 Docker Socket：本模块只推进状态，真实执行由独立身份执行器完成。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from backend.core.api.v1.container import router as container_router
from backend.core.modules.container.service import (
    ST_APPROVED,
    ST_CANCELED,
    ST_FAILED,
    ST_ROLLED_BACK,
    ST_SUCCEEDED,
    ContainerService,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m4ctr"
APPLICANT = "pytest-m4ctr-applicant"
APPROVER = "pytest-m4ctr-approver"


def _run(fn):
    @transactional()
    def _inner():
        return fn()

    return _inner()


def _sess():
    from backend.shared.persistence.base import current_session

    session = current_session()
    assert session is not None
    return session


def _mk_asset(session) -> int:
    return int(session.execute(text(
        "INSERT INTO asset (public_id, asset_type, name, environment, business, "
        "source_type, external_key, status, created_by, updated_by) "
        "VALUES (:p, 'Host', :n, 'TESTCTR-env', NULL, 'TESTCTR', :k, 'ACTIVE', :by, :by) "
        "RETURNING asset_id"
    ), {"p": f"TESTCTR{uuid.uuid4().hex[:16]}",
        "n": f"TESTCTR-host-{uuid.uuid4().hex[:8]}",
        "k": f"TESTCTR-{uuid.uuid4().hex[:10]}", "by": OPERATOR}).scalar_one())


def _stack(session, *, registry: str = "https://registry.example.com",
           asset: bool = False) -> dict:
    svc = ContainerService()
    asset_id = _mk_asset(session) if asset else None
    project = svc.create_project(
        session, code=f"TESTCTR-P-{uuid.uuid4().hex[:8]}",
        name="TESTCTR project", registry_url=registry, asset_id=asset_id,
        operator=OPERATOR)
    version = svc.add_version(
        session, project["project_id"], version_tag="v1.0.0",
        image_digest=f"sha256:{uuid.uuid4().hex}",
        build_meta={"commit": "abc"}, operator=OPERATOR)
    env = svc.create_environment(
        session, code=f"TESTCTR-E-{uuid.uuid4().hex[:8]}", name="TESTCTR env",
        executor_identity="svc-deployer",
        constraints={"target_hosts": ["10.0.0.9"]}, operator=OPERATOR)
    template = svc.create_template(
        session, code=f"TESTCTR-T-{uuid.uuid4().hex[:8]}",
        content={"steps": ["pull", "up"]}, operator=OPERATOR)
    return {"project": project, "version": version,
            "env": env, "template": template, "asset_id": asset_id}


def _approved(session, st: dict) -> dict:
    dep = ContainerService().create_deployment(
        session, project_id=st["project"]["project_id"],
        version_id=st["version"]["version_id"],
        environment_id=st["env"]["environment_id"],
        template_id=st["template"]["template_id"], requested_by=APPLICANT)
    approval_id = dep["approvals"][0]["approval_id"]
    return ContainerService().decide_deployment(
        session, dep["deployment_id"], approval_id=approval_id,
        approver=APPROVER, decision="APPROVED", comment="ok")


def _deploy_ok(session, st: dict, checkpoint: dict | None = None) -> dict:
    svc = ContainerService()
    dep = _approved(session, st)
    svc.start_deployment(
        session, dep["deployment_id"],
        checkpoint=checkpoint or {"step": "pull", "token": "t1"},
        operator=OPERATOR)
    return svc.finish_deployment(
        session, dep["deployment_id"], health_ok=True,
        health_check={"http": 200, "latency_ms": 12}, operator=OPERATOR)


# ---- 1. 登记与唯一约束 ---------------------------------------------------------
def test_registry_and_uniqueness() -> None:
    def _go():
        session = _sess()
        st = _stack(session)
        svc = ContainerService()
        with pytest.raises(ApiError) as exc:
            svc.create_project(
                session, code=st["project"]["code"], name="dup",
                registry_url="https://registry.example.com", operator=OPERATOR)
        assert exc.value.code == "COMMON-0409"
        with pytest.raises(ApiError) as exc:
            svc.add_version(
                session, st["project"]["project_id"], version_tag="v1.0.0",
                image_digest=st["version"]["image_digest"], operator=OPERATOR)
        assert exc.value.code == "COMMON-0409"
        with pytest.raises(ApiError) as exc:
            svc.create_environment(
                session, code=st["env"]["code"], name="dup",
                executor_identity="x", operator=OPERATOR)
        assert exc.value.code == "COMMON-0409"
        with pytest.raises(ApiError) as exc:
            svc.create_project(
                session, code=f"TESTCTR-P-{uuid.uuid4().hex[:8]}", name="bad",
                registry_url="https://registry.example.com", asset_id=99999999,
                operator=OPERATOR)
        assert exc.value.code == "COMMON-0404"
        assert len(svc.list_projects(session)) >= 1
        assert svc.list_versions(session, st["project"]["project_id"])[0][
            "image_digest"] == st["version"]["image_digest"]
        t2 = svc.create_template(session, code=st["template"]["code"],
                                 content={"steps": ["up"]}, operator=OPERATOR)
        assert t2["version"] == 2

    _run(_go)


# ---- 2. 四眼审批 / 拒绝取消 ----------------------------------------------------
def test_four_eyes_and_reject() -> None:
    def _go():
        session = _sess()
        st = _stack(session)
        svc = ContainerService()
        dep = svc.create_deployment(
            session, project_id=st["project"]["project_id"],
            version_id=st["version"]["version_id"],
            environment_id=st["env"]["environment_id"],
            template_id=st["template"]["template_id"], requested_by=APPLICANT)
        approval_id = dep["approvals"][0]["approval_id"]
        assert dep["status"] == "CREATED"
        with pytest.raises(ApiError) as exc:
            svc.decide_deployment(
                session, dep["deployment_id"], approval_id=approval_id,
                approver=APPLICANT, decision="APPROVED")
        assert exc.value.code == "COMMON-0403"
        rejected = svc.decide_deployment(
            session, dep["deployment_id"], approval_id=approval_id,
            approver=APPROVER, decision="REJECTED", comment="no")
        assert rejected["status"] == ST_CANCELED
        assert rejected["approvals"][0]["status"] == "DECIDED"
        assert rejected["approvals"][0]["decision"] == "REJECTED"

    _run(_go)


# ---- 3. checkpoint 必填 + 成功链路 ---------------------------------------------
def test_start_requires_checkpoint_and_success(monkeypatch) -> None:
    monkeypatch.setattr(ContainerService, "_check_registry",
                        staticmethod(lambda url, op: None))

    def _go():
        session = _sess()
        st = _stack(session, asset=True)
        svc = ContainerService()
        dep = _approved(session, st)
        with pytest.raises(ApiError) as exc:
            svc.start_deployment(session, dep["deployment_id"],
                                 checkpoint={}, operator=OPERATOR)
        assert exc.value.code == "COMMON-0422"
        with pytest.raises(ApiError) as exc:
            svc.start_deployment(session, dep["deployment_id"],
                                 checkpoint={"note": "x"}, operator=OPERATOR)
        assert exc.value.code == "COMMON-0422"
        started = svc.start_deployment(
            session, dep["deployment_id"],
            checkpoint={"step": "pull", "token": "t1"}, operator=OPERATOR)
        assert started["status"] == "DEPLOYING" and started["started_at"]
        done = svc.finish_deployment(
            session, dep["deployment_id"], health_ok=True,
            health_check={"http": 200}, operator=OPERATOR)
        assert done["status"] == ST_SUCCEEDED and done["finished_at"]
        event = done["change_event"]
        assert event["asset_id"] == st["asset_id"]
        assert event["version_tag"] == "v1.0.0"
        assert event["deployed_at"] and event["result"] == ST_SUCCEEDED
        assert event["health_ok"] is True

    _run(_go)


# ---- 4. 失败回滚取上一成功发布 -------------------------------------------------
def test_failed_rollback_to_previous(monkeypatch) -> None:
    monkeypatch.setattr(ContainerService, "_check_registry",
                        staticmethod(lambda url, op: None))

    def _go():
        session = _sess()
        st = _stack(session)
        svc = ContainerService()
        first = _deploy_ok(session, st)
        assert first["status"] == ST_SUCCEEDED

        second = svc.create_deployment(
            session, project_id=st["project"]["project_id"],
            version_id=st["version"]["version_id"],
            environment_id=st["env"]["environment_id"],
            template_id=st["template"]["template_id"], requested_by=APPLICANT)
        svc.decide_deployment(
            session, second["deployment_id"],
            approval_id=second["approvals"][0]["approval_id"],
            approver=APPROVER, decision="APPROVED")
        svc.start_deployment(
            session, second["deployment_id"],
            checkpoint={"step": "up", "token": "t2"}, operator=OPERATOR)
        failed = svc.finish_deployment(
            session, second["deployment_id"], health_ok=False,
            health_check={"http": 500}, operator=OPERATOR)
        assert failed["status"] == ST_FAILED

        rolled = svc.rollback_deployment(
            session, second["deployment_id"], reason="health failed",
            operator=OPERATOR)
        assert rolled["status"] == ST_ROLLED_BACK
        assert rolled["rollback_of_deployment_id"] == first["deployment_id"]
        assert rolled["change_event"]["rollback_to_version_id"] == \
            st["version"]["version_id"]
        assert rolled["health_check"]["rollback_reason"] == "health failed"

    _run(_go)


# ---- 5. Registry EgressGuard ---------------------------------------------------
def test_registry_egress_denied() -> None:
    def _go():
        session = _sess()
        st = _stack(session, registry="http://127.0.0.1:5000")
        dep = _approved(session, st)
        with pytest.raises(ApiError) as exc:
            ContainerService().start_deployment(
                session, dep["deployment_id"],
                checkpoint={"step": "pull", "token": "t1"}, operator=OPERATOR)
        assert exc.value.code == "DS-1002"

    _run(_go)


# ---- 6. 取消需二次审批 ---------------------------------------------------------
def test_cancel_requires_second_approval() -> None:
    def _go():
        session = _sess()
        st = _stack(session)
        svc = ContainerService()
        dep = _approved(session, st)
        assert dep["status"] == ST_APPROVED
        req = svc.request_cancel(session, dep["deployment_id"], applicant=APPLICANT)
        assert req["approval_type"] == "DEPLOY_CANCEL" and req["status"] == "PENDING"
        with pytest.raises(ApiError) as exc:
            svc.request_cancel(session, dep["deployment_id"], applicant=APPLICANT)
        assert exc.value.code == "COMMON-0409"
        done = svc.decide_deployment(
            session, dep["deployment_id"], approval_id=req["approval_id"],
            approver=APPROVER, decision="APPROVED")
        assert done["status"] == ST_CANCELED
        assert len(done["approvals"]) == 2

    _run(_go)


# ---- 7. REST 全链路 ------------------------------------------------------------
def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 9, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm)


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(container_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"container:read", "container:manage"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_container_rest(monkeypatch) -> None:
    monkeypatch.setattr(ContainerService, "_check_registry",
                        staticmethod(lambda url, op: None))
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_token()}"}
        project = api.post("/api/v1/container-projects", headers=hdr, json={
            "code": f"TESTCTR-R-{uuid.uuid4().hex[:8]}", "name": "rest",
            "registry_url": "https://registry.example.com"})
        assert project.status_code == 200, project.text
        pid = project.json()["data"]["project_id"]

        version = api.post(f"/api/v1/container-projects/{pid}/versions",
                           headers=hdr, json={
                               "version_tag": "v1", "image_digest": "sha256:rest"})
        assert version.status_code == 200, version.text
        vid = version.json()["data"]["version_id"]

        env = api.post("/api/v1/deploy-environments", headers=hdr, json={
            "code": f"TESTCTR-RE-{uuid.uuid4().hex[:8]}", "name": "env",
            "executor_identity": "svc-deployer"})
        eid = env.json()["data"]["environment_id"]

        tpl = api.post("/api/v1/deploy-templates", headers=hdr, json={
            "code": f"TESTCTR-RT-{uuid.uuid4().hex[:8]}",
            "content": {"steps": ["up"]}})
        tid = tpl.json()["data"]["template_id"]

        dep = _run(lambda: ContainerService().create_deployment(
            _sess(), project_id=pid, version_id=vid,
            environment_id=eid, template_id=tid, requested_by=APPLICANT))
        d = dep
        did = d["deployment_id"]
        aid = d["approvals"][0]["approval_id"]

        approved = api.post(f"/api/v1/deployments/{did}/approval", headers=hdr,
                            json={"approval_id": aid, "decision": "APPROVED"})
        assert approved.status_code == 200, approved.text
        assert approved.json()["data"]["status"] == "APPROVED"

        bad = api.post(f"/api/v1/deployments/{did}/start", headers=hdr, json={
            "checkpoint": {}})
        assert bad.status_code == 422

        started = api.post(f"/api/v1/deployments/{did}/start", headers=hdr, json={
            "checkpoint": {"step": "pull", "token": "t"}})
        assert started.status_code == 200, started.text
        assert started.json()["data"]["status"] == "DEPLOYING"

        done = api.post(f"/api/v1/deployments/{did}/finish", headers=hdr, json={
            "health_ok": True, "health_check": {"http": 200}})
        assert done.status_code == 200, done.text
        assert done.json()["data"]["status"] == "SUCCEEDED"

        listed = api.get("/api/v1/deployments", headers=hdr)
        assert listed.status_code == 200
        assert any(r["deployment_id"] == did for r in listed.json()["data"])

        rolled = api.post(f"/api/v1/deployments/{did}/rollback", headers=hdr,
                          json={"reason": "manual"})
        assert rolled.status_code == 200, rolled.text
        assert rolled.json()["data"]["status"] == "ROLLED_BACK"

        unauth = api.get("/api/v1/container-projects")
        assert unauth.status_code in (401, 403)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 8. 迁移结构 ---------------------------------------------------------------
def test_container_migration(kingbase_engine) -> None:
    insp = inspect(kingbase_engine)
    assert {"project_id", "code", "registry_url", "asset_id", "credential_id"} <= {
        c["name"] for c in insp.get_columns("container_project")}
    assert {"version_id", "project_id", "version_tag", "image_digest",
            "build_meta_json"} <= {
        c["name"] for c in insp.get_columns("container_version")}
    assert {"environment_id", "code", "executor_identity",
            "constraints_json"} <= {
        c["name"] for c in insp.get_columns("deploy_environment")}
    assert {"template_id", "code", "version", "content_json"} <= {
        c["name"] for c in insp.get_columns("deploy_template")}
    assert {"deployment_id", "project_id", "version_id", "environment_id",
            "template_version_id", "status", "health_check_json",
            "rollback_of_deployment_id", "change_event_json",
            "checkpoint_json"} <= {
        c["name"] for c in insp.get_columns("deployment")}
    assert {"approval_id", "approval_type", "object_type", "object_id",
            "applicant_id", "approver_id", "decision", "status"} <= {
        c["name"] for c in insp.get_columns("approval_record")}
