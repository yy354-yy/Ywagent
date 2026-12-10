"""M4-06 外部工单 HTTP 适配器（连真金仓；前缀 TESTTKT / pytest-m4tkt）。

覆盖：目标 CRUD/CAS/HTTP endpoint 出站校验、字段映射、幂等头、成功回写
external_no/external_status、5xx 重试、409 结果不明、传输异常对账、APPEND 缺外部
单号不外出、OutboxPort 路由、REST 全链路。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.tickets import target_router
from backend.core.engines.task.outbox import DeliveryOutcome
from backend.core.modules.ticket.http_adapter import HttpTicketAdapter
from backend.core.modules.ticket.service import (
    TicketOutboxPort,
    WorkOrderService,
    resolve_ticket_target,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver
from backend.shared.security.egress import EgressDenied

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m4tkt"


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


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


# ---- 假出站 / 假 HTTP ----------------------------------------------------------
class _Guard:
    def check_url(self, url: str, *, purpose: str):  # noqa: ANN201
        if "internal.test" in url:
            raise EgressDenied("address denied")
        return None


class _Resp:
    def __init__(self, status_code: int, body: dict | None = None) -> None:
        self.status_code = status_code
        self._body = body or {}

    def json(self):  # noqa: ANN201
        return self._body


class _Client:
    def __init__(self, resp=None, error: Exception | None = None) -> None:
        self.resp = resp
        self.error = error
        self.requests: list[dict] = []

    def post(self, url, json=None, headers=None):  # noqa: ANN001, ANN201
        self.requests.append({"url": url, "json": json, "headers": headers})
        if self.error is not None:
            raise self.error
        return self.resp


@pytest.fixture(autouse=True)
def _fake_egress(monkeypatch):
    monkeypatch.setattr(
        "backend.shared.security.egress.guard_from_settings", lambda: _Guard())


def _mk_target(*, channel: str = "HTTP", params: dict | None = None) -> dict:
    code = f"TESTTKT-{_suffix()}"
    body = {"endpoint": "https://tickets.example.com/api",
            "severity_mapping": {"HIGH": "P1"}, "queue_mapping": {"HIGH": "OPS"},
            "duty_group_mapping": {"HIGH": "DBA"}, "queue": "DEFAULT"}
    body.update(params or {})
    return _run(lambda: WorkOrderService().create_target(
        _sess(), target_code=code, name=f"TESTTKT {code}", channel=channel,
        params=body, operator=OPERATOR))


def _mk_order(target_id: int, *, status: str = "PROCESSING",
              severity: str = "HIGH", external_no: str | None = None) -> int:
    def _go():
        session = _sess()
        tag = _suffix()
        incident_id = int(session.execute(text(
            "INSERT INTO public.incident (public_id, biz_no, title, status, "
            "evidence_revision, revision, review_status, latest_analysis_version, "
            "created_by, updated_by) VALUES (:pid, :bn, 'TESTTKT incident', 'ACTIVE', "
            "1, 1, 'PENDING', 1, :by, :by) RETURNING incident_id"
        ), {"pid": f"TESTTKT{tag}", "bn": f"TESTTKT-{tag}",
            "by": OPERATOR}).scalar_one())
        return int(session.execute(text(
            "INSERT INTO public.work_order (public_id, biz_no, incident_id, "
            "ticket_target_id, purpose, status, severity, title, payload_json, "
            "external_no, revision, created_by, updated_by) "
            "VALUES (:pid, :bn, :iid, :tid, 'CREATE', :st, :sev, 'TESTTKT order', "
            "CAST(:p AS json), :eno, 1, :by, :by) RETURNING work_order_id"
        ), {"pid": f"TESTTKT{tag}", "bn": f"TESTTKT-{tag}", "iid": incident_id,
            "tid": target_id, "st": status, "sev": severity,
            "p": '{"timeline": [], "conclusion_code": "TEST"}',
            "eno": external_no, "by": OPERATOR}).scalar_one())

    return _run(_go)


# ---- 1. 目标 CRUD / CAS / 出站校验 --------------------------------------------
def test_ticket_target_crud_and_validation() -> None:
    def _go():
        session = _sess()
        svc = WorkOrderService()
        created = _mk_target()
        assert created["channel"] == "HTTP"
        assert created["params"]["severity_mapping"] == {"HIGH": "P1"}
        assert resolve_ticket_target(
            session, {"policy": created["target_code"]})["channel"] == "HTTP"

        with pytest.raises(ApiError) as dup:
            svc.create_target(session, target_code=created["target_code"],
                              name="x", channel="HTTP",
                              params={"endpoint": "https://a.example.com"},
                              operator=OPERATOR)
        assert dup.value.code == "COMMON-0409"

        with pytest.raises(ApiError) as no_endpoint:
            svc.create_target(session, target_code=f"TESTTKT-{_suffix()}",
                              name="x", channel="HTTP", params={}, operator=OPERATOR)
        assert no_endpoint.value.code == "COMMON-0422"

        with pytest.raises(ApiError) as bad_map:
            svc.create_target(session, target_code=f"TESTTKT-{_suffix()}",
                              name="x", channel="HTTP",
                              params={"endpoint": "https://a.example.com",
                                      "severity_mapping": ["HIGH"]},
                              operator=OPERATOR)
        assert bad_map.value.code == "COMMON-0422"

        with pytest.raises(ApiError) as denied:
            svc.create_target(session, target_code=f"TESTTKT-{_suffix()}",
                              name="x", channel="HTTP",
                              params={"endpoint": "https://internal.test/api"},
                              operator=OPERATOR)
        assert denied.value.code == "DS-1002"

        updated = svc.update_target(session, created["target_id"],
                                    expected_revision=1,
                                    patch={"enabled": False,
                                           "params": {"queue": "NEW"}},
                                    operator=OPERATOR)
        assert updated["enabled"] is False and updated["revision"] == 2
        assert updated["params"]["queue"] == "NEW"

        with pytest.raises(ApiError) as stale:
            svc.update_target(session, created["target_id"], expected_revision=1,
                              patch={"enabled": True}, operator=OPERATOR)
        assert stale.value.code == "COMMON-1409"

        assert any(t["target_id"] == created["target_id"]
                   for t in svc.list_targets(session))
        assert svc.get_target(session, created["target_id"])["target_code"] == \
            created["target_code"]

    _run(_go)


# ---- 2. 适配器：映射 / 幂等头 / 成功回写 --------------------------------------
def test_http_adapter_mapping_and_writeback() -> None:
    target = _mk_target()
    order_id = _mk_order(target["target_id"])
    client = _Client(_Resp(201, {"external_no": "EXT-1001", "status": "OPEN"}))
    adapter = HttpTicketAdapter(client_factory=lambda _t: client)

    outcome = adapter.deliver(f"CREATE:TESTTKT-X:{target['target_code']}:CREATE",
                              {"work_order_id": order_id})
    assert outcome.status == "CONFIRMED" and outcome.external_ref == "EXT-1001"

    req = client.requests[0]
    assert req["url"] == "https://tickets.example.com/api"
    assert req["headers"]["X-Idempotency-Key"].startswith("CREATE:")
    assert req["json"]["operation"] == "CREATE"
    ticket = req["json"]["ticket"]
    assert ticket["severity"] == "P1"
    assert ticket["queue"] == "OPS"
    assert ticket["duty_group"] == "DBA"
    assert ticket["incident"]["biz_no"].startswith("TESTTKT-")

    def _go():
        row = _sess().execute(text(
            "SELECT external_no, external_status, external_synced_at "
            "FROM public.work_order WHERE work_order_id = :oid"
        ), {"oid": order_id}).one()
        assert row[0] == "EXT-1001" and row[1] == "OPEN" and row[2] is not None

    _run(_go)


# ---- 3. 重试 / 结果不明 / APPEND 守卫 -----------------------------------------
def test_http_adapter_statuses() -> None:
    target = _mk_target()
    order_id = _mk_order(target["target_id"], external_no="EXT-OLD")

    retry_client = _Client(_Resp(503, {"error": "busy"}))
    retry = HttpTicketAdapter(client_factory=lambda _t: retry_client).deliver(
        f"APPEND:TESTTKT-X:{target['target_code']}:APPEND:analysis_v2",
        {"work_order_id": order_id})
    assert retry.status == "RETRYABLE"

    conflict = HttpTicketAdapter(
        client_factory=lambda _t: _Client(_Resp(409, {"error": "dup"}))).deliver(
        f"APPEND:TESTTKT-X:{target['target_code']}:APPEND:analysis_v2",
        {"work_order_id": order_id})
    assert conflict.status == "UNKNOWN"

    conflict_ok = HttpTicketAdapter(
        client_factory=lambda _t: _Client(
            _Resp(409, {"external_no": "EXT-OLD", "status": "OPEN"}))).deliver(
        f"APPEND:TESTTKT-X:{target['target_code']}:APPEND:analysis_v2",
        {"work_order_id": order_id})
    assert conflict_ok.status == "CONFIRMED"

    timeout_client = _Client(error=TimeoutError("read timeout"))
    unknown = HttpTicketAdapter(
        client_factory=lambda _t: timeout_client).deliver(
        f"CLOSE:TESTTKT-X:{target['target_code']}:CLOSE:rev2",
        {"work_order_id": order_id})
    assert unknown.status == "UNKNOWN"

    # 未拿到外部单号时 APPEND/CLOSE 不外呼，直接对账
    fresh_id = _mk_order(target["target_id"], external_no=None)
    no_call_client = _Client(_Resp(200, {}))
    guard = HttpTicketAdapter(
        client_factory=lambda _t: no_call_client).deliver(
        f"APPEND:TESTTKT-X:{target['target_code']}:APPEND:analysis_v2",
        {"work_order_id": fresh_id})
    assert guard.status == "UNKNOWN"
    assert no_call_client.requests == []


# ---- 4. OutboxPort 路由 --------------------------------------------------------
def test_ticket_outbox_port_routes_http() -> None:
    class _Adapter:
        def deliver(self, operation_key, payload):  # noqa: ANN001, ANN201
            return DeliveryOutcome(status="CONFIRMED",
                                   external_ref=f"http:{operation_key}")

    port = TicketOutboxPort(http_adapter=_Adapter())
    out = port.deliver("TICKET", "TESTTKT-1",
                       "CREATE:TESTTKT-1:TESTTKT:CREATE",
                       {"channel": "HTTP", "work_order_id": 1})
    assert out.status == "CONFIRMED"
    missing = port.deliver("TICKET", "TESTTKT-1", "CREATE:X",
                           {"channel": "HTTP"})
    assert missing.status == "UNKNOWN"


# ---- 5. REST 全链路 ------------------------------------------------------------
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
    app.include_router(target_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"ticket:read", "ticket:manage"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_ticket_target_rest() -> None:
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_token()}"}
        code = f"TESTTKT-R-{_suffix()}"
        created = api.post("/api/v1/ticket-targets", headers=hdr, json={
            "target_code": code, "name": code, "channel": "HTTP",
            "params": {"endpoint": "https://tickets.example.com/api",
                       "severity_mapping": {"HIGH": "P1"}}})
        assert created.status_code == 200, created.text
        body = created.json()["data"]
        assert body["channel"] == "HTTP" and body["revision"] == 1

        listed = api.get("/api/v1/ticket-targets", headers=hdr)
        assert listed.status_code == 200
        assert any(t["target_id"] == body["target_id"]
                   for t in listed.json()["data"])

        patched = api.patch(f"/api/v1/ticket-targets/{body['target_id']}",
                            headers=hdr,
                            json={"enabled": False, "expected_revision": 1})
        assert patched.status_code == 200, patched.text
        assert patched.json()["data"]["revision"] == 2

        stale = api.patch(f"/api/v1/ticket-targets/{body['target_id']}",
                          headers=hdr,
                          json={"enabled": True, "expected_revision": 1})
        assert stale.status_code == 409

        unauth = api.get("/api/v1/ticket-targets")
        assert unauth.status_code in (401, 403)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
