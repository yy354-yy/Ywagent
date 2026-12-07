"""M4-14 Neo4j 连接管理（连真金仓；前缀 TESTGCN / pytest-gcn）。

覆盖：CRUD、重名/URI/凭据校验、CAS、默认连接唯一与不可删、存前试连不落库、
已保存连接测试回写 last_test_*、运行期解析（默认连接解密 / 未配置返回 None）、
默认图谱须 READY、迁移列、REST（401/403/正常链路）。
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

from backend.core.api.v1.graph_connections import router as graph_connection_router
from backend.core.infrastructure.neo4j.adapter import reset_driver_singleton
from backend.core.modules.identity.service import IdentityService
from backend.core.modules.topology import connection as connection_mod
from backend.core.modules.topology.connection import GraphConnectionService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-gcn"


def _run(fn):
    @transactional()
    def _inner():
        return fn()

    return _inner()


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


def _create(**kw) -> dict:
    kw.setdefault("name", f"TESTGCN-{_suffix()}")
    kw.setdefault("uri", "bolt://192.168.27.129:17687")
    kw.setdefault("username", "neo4j")
    kw.setdefault("password", "ywops-neo4j-2026")
    kw.setdefault("operator", OPERATOR)
    return _run(lambda: GraphConnectionService().create_connection(**kw))


def _mk_build(sessionmaker_, status: str = "READY") -> int:
    with sessionmaker_() as session, session.begin():
        return int(session.execute(text(
            "INSERT INTO public.graph_build (public_id, status, node_count, edge_count, "
            "orphan_flag, created_by, updated_by) "
            "VALUES (:p, :s, 0, 0, false, :by, :by) RETURNING build_id"
        ), {"p": f"TESTGCN{_suffix()}", "s": status, "by": OPERATOR}).scalar_one())


def _credential_count(ref: str) -> int:
    from backend.shared.persistence.base import current_session

    def _query() -> int:
        return int(current_session().execute(text(
            "SELECT count(*) FROM public.credential WHERE ref_key = :r"
        ), {"r": ref}).scalar_one())

    return _run(_query)


@pytest.fixture(autouse=True)
def _isolate_connections(kingbase_engine):
    """每个用例前清理本前缀连接/凭据，避免默认连接串扰与顺序依赖。"""
    with kingbase_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM public.graph_connection WHERE created_by = 'pytest-gcn'"))
        conn.execute(text(
            "DELETE FROM public.credential WHERE created_by = 'pytest-gcn'"))
    yield


@pytest.fixture(scope="module", autouse=True)
def _gcn_cleanup(kingbase_engine):
    yield
    with kingbase_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM public.graph_connection WHERE created_by = 'pytest-gcn'"))
        conn.execute(text(
            "DELETE FROM public.graph_build WHERE public_id LIKE 'TESTGCN%' "
            "OR created_by = 'pytest-gcn'"))
        conn.execute(text(
            "DELETE FROM public.credential WHERE created_by = 'pytest-gcn'"))
        conn.execute(text(
            "DELETE FROM public.audit_log WHERE created_by = 'pytest-gcn'"))
    reset_driver_singleton()


# ---- 1. CRUD 与校验 ----------------------------------------------------------
def test_create_list_get_and_secret_isolation(sessionmaker_):
    created = _create(database="neo4j", password="secret-1")
    assert created["name"].startswith("TESTGCN-")
    assert created["is_default"] is False
    assert created["credential_configured"] is True
    assert "password" not in created and "secret" not in str(created)

    def _secret_rows():
        from backend.shared.persistence.base import current_session

        session = current_session()
        ref = session.execute(text(
            "SELECT credential_ref FROM public.graph_connection "
            "WHERE connection_id = :i"), {"i": created["connection_id"]}).scalar_one()
        plain = session.execute(text(
            "SELECT cipher_text::text FROM public.credential WHERE ref_key = :r"
        ), {"r": ref}).scalar_one()
        return ref, plain

    ref, plain = _run(_secret_rows)
    assert ref == f"graph-conn:{created['public_id']}"
    assert "secret-1" not in plain          # 表内与凭据表均无明文

    listed = _run(lambda: GraphConnectionService().list_connections())
    assert any(row["connection_id"] == created["connection_id"] for row in listed)
    detail = _run(lambda: GraphConnectionService().get_connection(
        created["connection_id"]))
    assert detail["database"] == "neo4j"


def test_create_validation(sessionmaker_):
    with pytest.raises(ApiError) as dup:
        name = _create()["name"]
        _create(name=name)
    assert dup.value.code == "COMMON-0409"

    base = {"name": f"TESTGCN-{_suffix()}", "username": "neo4j",
            "password": "x", "operator": OPERATOR}
    for bad_uri in ("ftp://127.0.0.1:7474", "bolt://", "not-a-uri", "http://"):
        with pytest.raises(ApiError) as uri_exc:
            _run(lambda u=bad_uri: GraphConnectionService().create_connection(
                uri=u, **base))
        assert uri_exc.value.code == "COMMON-0422"
        assert uri_exc.value.details["field"] == "uri"

    with pytest.raises(ApiError) as no_secret:
        _run(lambda: GraphConnectionService().create_connection(
            name=f"TESTGCN-{_suffix()}", uri="bolt://127.0.0.1:1",
            username="neo4j", operator=OPERATOR))
    assert no_secret.value.code == "COMMON-0422"
    assert no_secret.value.details["reason"] == "password_or_credential_required"

    with pytest.raises(ApiError) as missing_ref:
        _run(lambda: GraphConnectionService().create_connection(
            name=f"TESTGCN-{_suffix()}", uri="bolt://127.0.0.1:1",
            username="neo4j", credential_ref="TESTGCN-missing",
            operator=OPERATOR))
    assert missing_ref.value.code == "COMMON-0404"


def test_credential_ref_reuse_and_password_rotation(sessionmaker_):
    ref = f"TESTGCN-ref-{_suffix()}"
    _run(lambda: IdentityService().put_credential(
        ref, "vault-secret", cred_type="PASSWORD", owner_module="topology",
        created_by=OPERATOR))
    created = _create(password=None, credential_ref=ref)
    assert created["credential_configured"] is True

    _run(lambda: GraphConnectionService().update_connection(
        created["connection_id"], {"password": "rotated-secret"},
        expected_revision=created["revision"], operator=OPERATOR))
    assert _credential_count(f"graph-conn:{created['public_id']}") == 1
    assert _run(lambda: IdentityService().inject_credential(
        f"graph-conn:{created['public_id']}")) == "rotated-secret"


def test_update_cas_and_default_uniqueness():
    first = _create(make_default=True)
    second = _create(make_default=True)
    listed = _run(lambda: GraphConnectionService().list_connections())
    by_id = {row["connection_id"]: row for row in listed}
    assert by_id[first["connection_id"]]["is_default"] is False
    assert by_id[second["connection_id"]]["is_default"] is True
    assert listed[0]["connection_id"] == second["connection_id"]   # 默认在前

    activated = _run(lambda: GraphConnectionService().activate_connection(
        first["connection_id"], operator=OPERATOR))
    assert activated["is_default"] is True
    listed = _run(lambda: GraphConnectionService().list_connections())
    assert [row["is_default"] for row in listed].count(True) == 1

    with pytest.raises(ApiError) as conflict:
        _run(lambda: GraphConnectionService().update_connection(
            second["connection_id"], {"database": "neo4j"},
            expected_revision=second["revision"] - 1, operator=OPERATOR))
    assert conflict.value.code == "COMMON-1409"

    updated = _run(lambda: GraphConnectionService().update_connection(
        second["connection_id"], {"database": "graphdb", "status": "DISABLED"},
        expected_revision=second["revision"], operator=OPERATOR))
    assert updated["database"] == "graphdb"
    assert updated["status"] == "DISABLED"
    assert updated["revision"] == second["revision"] + 1

    with pytest.raises(ApiError) as bad_status:
        _run(lambda: GraphConnectionService().update_connection(
            second["connection_id"], {"status": "WEIRD"},
            expected_revision=updated["revision"], operator=OPERATOR))
    assert bad_status.value.code == "COMMON-0422"


def test_delete_default_refused_then_allowed():
    default = _create(make_default=True)
    other = _create()
    with pytest.raises(ApiError) as refused:
        _run(lambda: GraphConnectionService().delete_connection(
            default["connection_id"], operator=OPERATOR))
    assert refused.value.code == "COMMON-0422"
    assert refused.value.details["reason"] == "default_connection_in_use"

    _run(lambda: GraphConnectionService().activate_connection(
        other["connection_id"], operator=OPERATOR))
    result = _run(lambda: GraphConnectionService().delete_connection(
        default["connection_id"], operator=OPERATOR))
    assert result["deleted"] is True
    assert _credential_count(f"graph-conn:{default['public_id']}") == 0
    with pytest.raises(ApiError) as gone:
        _run(lambda: GraphConnectionService().get_connection(
            default["connection_id"]))
    assert gone.value.code == "COMMON-0404"


def test_default_build_must_be_ready(sessionmaker_):
    ready = _mk_build(sessionmaker_, "READY")
    building = _mk_build(sessionmaker_, "BUILDING")
    created = _create(make_default=True, default_build_id=ready)
    assert created["default_build_id"] == ready
    assert _run(lambda: GraphConnectionService().default_build_id()) == ready

    with pytest.raises(ApiError) as not_ready:
        _create(default_build_id=building)
    assert not_ready.value.code == "COMMON-0422"
    assert not_ready.value.details["reason"] == "build_not_ready"


# ---- 2. 试连与运行期解析 ------------------------------------------------------
def test_test_params_does_not_persist(monkeypatch):
    calls: list[dict] = []

    def _fake(uri, username, password, database=None):
        calls.append({"uri": uri, "username": username, "password": password,
                      "database": database})
        return {"ok": True, "latency_ms": 3, "error": None}

    monkeypatch.setattr(connection_mod, "_test_neo4j", _fake)
    before = len(_run(lambda: GraphConnectionService().list_connections()))
    result = _run(lambda: GraphConnectionService().test_params(
        uri="bolt://127.0.0.1:1", username="neo4j", password="probe-secret",
        database="neo4j"))
    assert result["ok"] is True
    assert calls[0]["password"] == "probe-secret"
    # 存前试连不落库：连接总数保持不变（库里可能有真实连接，不能断言为空）
    assert len(_run(lambda: GraphConnectionService().list_connections())) == before
    assert _credential_count("probe-secret") == 0


def test_saved_connection_test_writes_back(monkeypatch):
    monkeypatch.setattr(connection_mod, "_test_neo4j", lambda *a, **k: {
        "ok": False, "latency_ms": 7, "error": "unreachable"})
    created = _create()
    result = _run(lambda: GraphConnectionService().test_connection(
        created["connection_id"], operator=OPERATOR))
    assert result["test"]["ok"] is False
    assert result["last_test_ok"] is False
    assert result["last_test_error"] == "unreachable"
    assert result["last_test_latency_ms"] == 7
    assert result["last_test_at"] is not None
    assert result["revision"] == created["revision"]      # 测试不递增 revision


def test_runtime_connection_resolves_default(monkeypatch):
    assert _run(lambda: GraphConnectionService().runtime_connection()) is None
    assert _run(lambda: GraphConnectionService().default_build_id()) is None

    created = _create(password="runtime-secret", database="neo4j")
    assert _run(lambda: GraphConnectionService().runtime_connection()) is None

    _run(lambda: GraphConnectionService().activate_connection(
        created["connection_id"], operator=OPERATOR))
    resolved = _run(lambda: GraphConnectionService().runtime_connection())
    assert resolved is not None
    assert resolved["public_id"] == created["public_id"]
    assert resolved["uri"] == "bolt://192.168.27.129:17687"
    assert resolved["user"] == "neo4j"
    assert resolved["password"] == "runtime-secret"
    assert resolved["database"] == "neo4j"


def test_real_neo4j_connectivity():
    from backend.settings import get_settings

    cfg = get_settings()
    result = connection_mod._test_neo4j(cfg.neo4j_uri, cfg.neo4j_user,
                                        cfg.neo4j_password)
    assert result["ok"] is True, result["error"]


# ---- 3. 迁移与 REST ----------------------------------------------------------
def test_graph_connection_migration_structure(kingbase_engine):
    columns = {c["name"] for c in
               inspect(kingbase_engine).get_columns("graph_connection")}
    assert {"connection_id", "public_id", "name", "uri", "username",
            "credential_ref", "database", "default_build_id", "is_default",
            "status", "last_test_at", "last_test_ok", "last_test_error",
            "last_test_latency_ms", "revision"} <= columns
    indexes = {i["name"] for i in
               inspect(kingbase_engine).get_indexes("graph_connection")}
    assert "ix_graph_connection_default" in indexes


def _token(user_id: int, username: str = OPERATOR) -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": user_id, "perm_version": 1, "username": username,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _api_client(permissions: frozenset[str] | None = None) -> TestClient:
    app = FastAPI()
    app.include_router(graph_connection_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=(permissions if permissions is not None
                              else frozenset({"topology:publish"})),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_graph_connection_rest(sessionmaker_, monkeypatch):
    monkeypatch.setattr(connection_mod, "_test_neo4j", lambda *a, **k: {
        "ok": True, "latency_ms": 2, "error": None})
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_token(1)}"}
        name = f"TESTGCN-rest-{_suffix()}"

        pre = api.post("/api/v1/graph-connections/test", headers=hdr, json={
            "uri": "bolt://127.0.0.1:1", "username": "neo4j",
            "password": "probe"})
        assert pre.status_code == 200, pre.text
        assert pre.json()["data"]["ok"] is True

        created = api.post("/api/v1/graph-connections", headers=hdr, json={
            "name": name, "uri": "bolt://192.168.27.129:17687",
            "username": "neo4j", "password": "secret", "make_default": True})
        assert created.status_code == 200, created.text
        row = created.json()["data"]
        assert row["is_default"] is True

        listed = api.get("/api/v1/graph-connections", headers=hdr)
        assert listed.status_code == 200
        assert any(item["connection_id"] == row["connection_id"]
                   for item in listed.json()["data"])

        tested = api.post(
            f"/api/v1/graph-connections/{row['connection_id']}/test", headers=hdr)
        assert tested.status_code == 200, tested.text
        assert tested.json()["data"]["last_test_ok"] is True

        patched = api.put(f"/api/v1/graph-connections/{row['connection_id']}",
                          headers=hdr, json={"database": "neo4j",
                                             "expected_revision": row["revision"]})
        assert patched.status_code == 200, patched.text
        assert patched.json()["data"]["database"] == "neo4j"

        stale = api.put(f"/api/v1/graph-connections/{row['connection_id']}",
                        headers=hdr, json={"database": "x",
                                           "expected_revision": row["revision"]})
        assert stale.status_code == 409
        assert stale.json()["code"] == "COMMON-1409"

        no_auth = api.get("/api/v1/graph-connections")
        assert no_auth.status_code == 401
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def test_graph_connection_rest_forbidden():
    api = _api_client(permissions=frozenset())
    try:
        response = api.get("/api/v1/graph-connections",
                           headers={"Authorization": f"Bearer {_token(1)}"})
        assert response.status_code == 403
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
