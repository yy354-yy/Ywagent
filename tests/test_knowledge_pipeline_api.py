"""知识流水线 API 路由（m4_0033）：严格参数校验（COMMON-0422，非通用 422）。

不依赖数据库：所有用例在参数校验阶段即被拦截，断言 Service 未被调用。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import backend.shared.security.deps as deps
from backend.core.api.v1 import knowledge as knowledge_api_mod
from backend.shared.common.errors import ApiError


def _make_app(monkeypatch, called: list[str], *,
              permission_codes=frozenset({"knowledge:manage", "knowledge:read"})):
    from types import SimpleNamespace

    monkeypatch.setattr(
        deps, "_resolve_request_identity",
        lambda request: SimpleNamespace(
            username="pytest-kp", user_id=88,
            permission_codes=permission_codes,
        ),
    )

    def _fake_svc():
        called.append("svc")
        raise AssertionError("service should not be called for invalid request")

    monkeypatch.setattr(knowledge_api_mod, "_svc", _fake_svc)
    app = FastAPI()

    @app.exception_handler(ApiError)
    async def _handle(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    app.include_router(knowledge_api_mod.router, prefix="/api/v1")
    return app


@pytest.fixture()
def client(monkeypatch):
    called: list[str] = []
    app = _make_app(monkeypatch, called)
    return TestClient(app, raise_server_exceptions=True), called


def _expect(resp, *, status=422, code="COMMON-0422", field=None, reason=None):
    assert resp.status_code == status, resp.text
    payload = resp.json()
    assert payload["code"] == code, payload
    details = payload.get("details") or {}
    if field is not None:
        assert details.get("field") == field, payload
    if reason is not None:
        assert details.get("reason") == reason, payload
    return payload


# ── POST /pipelines：严格 body/字段校验 ───────────────────────────────────────
def test_create_pipeline_body_validation(client):
    http, called = client
    path = "/api/v1/knowledge/pipelines"

    resp = http.post(path)
    _expect(resp, field="body", reason="required")

    for raw in (b"{bad", b"[1,2]", b'"text"', b"null"):
        resp = http.post(path, content=raw,
                         headers={"Content-Type": "application/json"})
        expected_reason = "invalid_json" if raw == b"{bad" else "must_be_object"
        _expect(resp, field="body", reason=expected_reason)

    _expect(http.post(path, json={}), field="name", reason="required")
    _expect(http.post(path, json={"name": "A", "extra": 1}),
            field="extra", reason="unknown_field")
    _expect(http.post(path, json={"name": 123}),
            field="name", reason="must_be_string")
    _expect(http.post(path, json={"name": "   "}),
            field="name", reason="required")
    _expect(http.post(path, json={"name": "x" * 129}),
            field="name", reason="too_long")
    _expect(http.post(path, json={"name": "A", "description": 1}),
            field="description", reason="must_be_string_or_null")
    _expect(http.post(path, json={"name": "A", "description": "x" * 513}),
            field="description", reason="too_long")
    _expect(http.post(path, json={"name": "A", "model_route_key": 1}),
            field="model_route_key", reason="must_be_string_or_null")
    _expect(http.post(path, json={"name": "A", "model_route_key": "x" * 65}),
            field="model_route_key", reason="too_long")
    _expect(http.post(path, json={"name": "A", "enabled": "yes"}),
            field="enabled", reason="must_be_bool")
    _expect(http.post(path, json={"name": "A", "is_default": "yes"}),
            field="is_default", reason="must_be_bool")
    _expect(http.post(path, json={"name": "A", "isDefault": 1}),
            field="is_default", reason="must_be_bool")
    _expect(http.post(path, json={"name": "A", "isDefault": True,
                                  "is_default": False}),
            field="is_default", reason="duplicate_field")
    _expect(http.post(path, json={"name": "A", "modelRouteKey": 1}),
            field="model_route_key", reason="must_be_string_or_null")
    _expect(http.post(path, json={"name": "A", "status": 1}),
            field="status", reason="must_be_string")
    _expect(http.post(path, json={"name": "A", "policy": []}),
            field="policy", reason="must_be_object")
    _expect(http.post(path, json={"name": "A", "policy_json": "x"}),
            field="policy_json", reason="must_be_object")
    _expect(http.post(path, json={"name": "A", "clean_config": []}),
            field="clean_config", reason="must_be_object")
    _expect(http.post(path, json={"name": "A", "cleanConfig": "STANDARD"}),
            field="clean_config", reason="must_be_object")
    _expect(http.post(path, json={
        "name": "A", "clean_config": {"strategy": "NONE"},
        "cleanConfig": {"strategy": "STANDARD"},
    }), field="clean_config", reason="duplicate_field")
    _expect(http.post(path, json={
        "name": "A", "policy": {"chunk_size_min": 64},
        "policy_json": {"chunk_size_min": 128},
    }), field="policy", reason="conflict_with_policy_json")
    assert called == []


# ── PUT /pipelines/{id}：路径/CAS/body 严格校验 ───────────────────────────────
def test_update_pipeline_path_body_and_cas_validation(client):
    http, called = client
    base = "/api/v1/knowledge/pipelines"

    for bad in ("abc", "0", "-1", "1.5"):
        resp = http.put(f"{base}/{bad}", json={"description": "x"})
        _expect(resp, field="pipeline_id", reason="must_be_positive_integer")

    path = f"{base}/1"
    resp = http.put(path)
    _expect(resp, field="body", reason="required")
    for raw in (b"{bad", b"[1]", b"1"):
        resp = http.put(path, content=raw,
                        headers={"Content-Type": "application/json"})
        expected_reason = "invalid_json" if raw == b"{bad" else "must_be_object"
        _expect(resp, field="body", reason=expected_reason)

    # 冻结口径：PUT 必须携带 expected_revision（缺失即 0422）
    _expect(http.put(path, json={}), field="expected_revision", reason="required")
    _expect(http.put(path, json={"description": "x"}),
            field="expected_revision", reason="required")
    _expect(http.put(path, json={"bogus": 1, "expected_revision": 1}),
            field="bogus", reason="unknown_field")
    _expect(http.put(path, json={"name": 1, "expected_revision": 1}),
            field="name", reason="must_be_string")
    _expect(http.put(path, json={"enabled": 1, "expected_revision": 1}),
            field="enabled", reason="must_be_bool")
    _expect(http.put(path, json={"isDefault": "yes", "expected_revision": 1}),
            field="is_default", reason="must_be_bool")
    _expect(http.put(path, json={"isDefault": True, "is_default": True,
                                 "expected_revision": 1}),
            field="is_default", reason="duplicate_field")
    _expect(http.put(path, json={"clean_config": "STANDARD",
                                 "expected_revision": 1}),
            field="clean_config", reason="must_be_object")
    _expect(http.put(path, json={"cleanConfig": {"strategy": "NONE"},
                                 "expected_revision": 1,
                                 "clean_config": {"strategy": "NONE"}}),
            field="clean_config", reason="duplicate_field")
    _expect(http.put(path, json={"expectedRevision": 0, "description": "x"}),
            field="expected_revision", reason="must_be_positive_integer")

    for bad in (0, -1, "1", True, 1.5):
        _expect(http.put(path, json={"description": "x", "expected_revision": bad}),
                field="expected_revision", reason="must_be_positive_integer")

    resp = http.put(f"{path}?expected_revision=abc", json={"description": "x"})
    _expect(resp, field="expected_revision", reason="must_be_positive_integer")

    resp = http.put(f"{path}?expected_revision=2",
                    json={"description": "x", "expected_revision": 1})
    _expect(resp, field="expected_revision",
            reason="conflict_between_query_and_body")
    assert called == []


# ── GET /pipelines/{id} / runs 路径与查询严格校验 ──────────────────────────────
def test_get_pipeline_and_run_path_query_validation(client):
    http, called = client
    for bad in ("abc", "0", "-2"):
        _expect(http.get(f"/api/v1/knowledge/pipelines/{bad}"),
                field="pipeline_id", reason="must_be_positive_integer")
        _expect(http.get(f"/api/v1/knowledge/pipelines/runs/{bad}"),
                field="run_id", reason="must_be_positive_integer")
        _expect(http.post(f"/api/v1/knowledge/pipelines/runs/{bad}/retry"),
                field="run_id", reason="must_be_positive_integer")
        _expect(http.post(f"/api/v1/knowledge/pipelines/runs/{bad}/replan"),
                field="run_id", reason="must_be_positive_integer")
        _expect(http.delete(f"/api/v1/knowledge/pipelines/{bad}"),
                field="pipeline_id", reason="must_be_positive_integer")

    runs = "/api/v1/knowledge/pipelines/runs"
    for query, field in (
        ("pipeline_id=0", "pipeline_id"),
        ("document_id=abc", "document_id"),
        ("doc_version_id=-1", "doc_version_id"),
        ("page=0", "page"),
        ("page=abc", "page"),
        ("page_size=0", "page_size"),
        ("page_size=abc", "page_size"),
        ("page_size=201", "page_size"),
        ("status=NOPE", "status"),
        ("stage=NOPE", "stage"),
    ):
        _expect(http.get(f"{runs}?{query}"), field=field)
    assert called == []


# ── POST /documents：可选 pipeline_id multipart 严格解析 ───────────────────────
def test_upload_pipeline_id_form_validation(client):
    http, called = client
    path = "/api/v1/knowledge/documents"
    files = {"file": ("a.md", b"# hello", "text/markdown")}
    for bad in ("abc", "0", "-5", "1.5", " 1x "):
        resp = http.post(path, files=files, data={"pipeline_id": bad})
        _expect(resp, field="pipeline_id", reason="must_be_positive_integer")

    # 空文件保持既有 COMMON-0422 行为
    resp = http.post(path, files={"file": ("a.md", b"", "text/markdown")},
                     data={"pipeline_id": "1"})
    _expect(resp, field="file", reason="empty file")
    assert called == []


# ── POST /documents/{id}/reprocess：replan 查询/体严格校验 ─────────────────────
def test_reprocess_replan_validation(client):
    http, called = client
    path = "/api/v1/knowledge/documents/1/reprocess"

    _expect(http.post(f"{path}?replan=maybe"), field="replan", reason="must_be_bool")
    _expect(http.post(path, content=b"[1]",
                      headers={"Content-Type": "application/json"}),
            field="body", reason="must_be_object")
    _expect(http.post(path, json={"bogus": 1}),
            field="bogus", reason="unknown_field")
    _expect(http.post(path, json={"replan": "true"}),
            field="replan", reason="must_be_bool")
    _expect(http.post(f"{path}?replan=true", json={"replan": False}),
            field="replan", reason="conflict_between_query_and_body")
    assert called == []


# ── 权限：无知识权限不得读取流水线选项 ─────────────────────────────────────────
def test_reprocess_replan_published_returns_kn1003(monkeypatch):
    import backend.shared.persistence.base as base
    from types import SimpleNamespace

    class _Svc:
        def reprocess(self, session, doc_id, *, created_by, replan):  # noqa: ANN001, ANN201
            assert replan is True and doc_id == 1
            raise ApiError("KN-1003", details={
                "doc_id": doc_id, "status": "PUBLISHED", "action": "replan",
                "hint": "已发布文档不可直接重新规划"})

    monkeypatch.setattr(
        deps, "_resolve_request_identity",
        lambda request: SimpleNamespace(
            username="pytest-kp", user_id=88,
            permission_codes=frozenset({"knowledge:manage", "knowledge:read"})))
    monkeypatch.setattr(knowledge_api_mod, "_svc", lambda: _Svc())
    monkeypatch.setattr(
        knowledge_api_mod, "transactional",
        lambda *a, **k: (lambda fn: fn))
    monkeypatch.setattr(base, "current_session", lambda: None)
    app = FastAPI()

    @app.exception_handler(ApiError)
    async def _handle(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    app.include_router(knowledge_api_mod.router, prefix="/api/v1")
    http = TestClient(app, raise_server_exceptions=True)
    resp = http.post("/api/v1/knowledge/documents/1/reprocess",
                     json={"replan": True})
    assert resp.status_code == 409, resp.text
    payload = resp.json()
    assert payload["code"] == "KN-1003"
    assert payload["details"]["action"] == "replan"
    assert payload["details"]["status"] == "PUBLISHED"


def test_pipeline_routes_require_permission(monkeypatch):
    called: list[str] = []
    app = _make_app(monkeypatch, called, permission_codes=frozenset())
    http = TestClient(app, raise_server_exceptions=True)
    resp = http.get("/api/v1/knowledge/pipelines/options")
    assert resp.status_code in (401, 403), resp.text
    assert resp.json()["code"].startswith("AUTH-")
    assert called == []
