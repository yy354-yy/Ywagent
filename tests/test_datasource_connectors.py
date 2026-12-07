"""数据源连接器补齐（凭据写入 / 存前试连 / TABLE·OBJECT 真实探测）集成测试。

覆盖（金仓实库；前缀 TESTDS，操作账号 pytest-dsconn）：
- POST/GET/DELETE /api/v1/credentials：只回元信息、库中无明文、审计留痕、越权 403
- POST /api/v1/datasources/test：HTTP / TABLE 试连成功、失败不落库、不写 last_test_*
- OBJECT 参数校验：endpoint 必填、禁明文密钥、EgressGuard 拒绝
- 已保存数据源的 test_connection：TABLE 走真实 SELECT 1（不再是占位实现）、OBJECT 失败登记 FAILED
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import ORJSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.credentials import router as credentials_router
from backend.core.api.v1.datasources import router as datasources_router
from backend.core.modules.datasource.models import Datasource
from backend.core.modules.datasource.service import DataSourceService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-dsconn"
ALL_CODES = frozenset({
    "credential:manage", "datasource:read", "datasource:write", "datasource:preview",
})
TABLE_PARAMS = {
    "driver": "postgresql", "host": "10.9.9.9", "port": 5432,
    "database": "biz", "user": "ro",
}
OBJECT_PARAMS = {"endpoint": "http://10.9.9.10:9000", "bucket": "biz-bucket",
                 "access_key": "AK-TESTDS"}


# ── 夹具与工具 ─────────────────────────────────────────────────────────────
def _run(fn):
    @transactional()
    def _inner():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _inner()


def _token(claims_extra: dict | None = None) -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    claims = {"user_id": 1, "perm_version": 1, "username": OPERATOR,
              "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600}
    claims.update(claims_extra or {})
    return jwt.encode(claims, cfg.jwt_secret, algorithm=cfg.jwt_algorithm)


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(credentials_router, prefix="/api/v1")
    app.include_router(datasources_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request: Request, exc: ApiError) -> ORJSONResponse:
        return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())

    return app


@pytest.fixture()
def client(sessionmaker_):
    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=ALL_CODES,
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        yield TestClient(_app(), raise_server_exceptions=True)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


@pytest.fixture(autouse=True)
def _allow_egress(monkeypatch):
    """默认可出站；需要拒绝的用例在用例内覆盖。"""
    from backend.shared.security import egress as egress_mod

    monkeypatch.setattr(egress_mod.EgressGuard, "check_url",
                        lambda self, url, purpose: None)
    monkeypatch.setattr(egress_mod.EgressGuard, "check_host",
                        lambda self, host, port, purpose: None)


def _auth() -> dict:
    return {"Authorization": f"Bearer {_token()}"}


def _mk_ds(type_: str, params: dict) -> int:
    def _inner(s):
        ds = DataSourceService.create(
            s, name=f"TESTDS-{type_.lower()}-{uuid.uuid4().hex[:8]}",
            type_=type_, params=params, created_by=OPERATOR,
        )
        return int(ds.datasource_id)

    return _run(_inner)


def _ds_count() -> int:
    return _run(lambda s: s.execute(text(
        "SELECT count(*) FROM public.datasource WHERE name LIKE 'TESTDS%'"
    )).scalar_one())


class _Resp:
    def __init__(self, status_code: int):
        self.status_code = status_code


class _HttpClient:
    def __init__(self, resp: _Resp | Exception):
        self._resp = resp
        self.calls: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, **kw):
        self.calls.append(url)
        if isinstance(self._resp, Exception):
            raise self._resp
        return self._resp


class _Cursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=None):
        self.conn.executed.append(sql)

    def fetchone(self):
        return (1,)

    def close(self):
        self.conn.cursor_closed = True


class _Conn:
    """最小 DB-API 连接替身：记录 SELECT 语句与关闭动作。"""

    def __init__(self):
        self.executed: list[str] = []
        self.cursor_closed = False
        self.rolled = False
        self.closed = False

    def cursor(self):
        return _Cursor(self)

    def rollback(self):
        self.rolled = True

    def close(self):
        self.closed = True


# ── 凭据写入 ───────────────────────────────────────────────────────────────
def test_credential_create_read_delete(client, sessionmaker_):
    secret = "S3cret-" + uuid.uuid4().hex[:8]
    created = client.post("/api/v1/credentials", headers=_auth(), json={
        "name": f"TESTDS-cred-{uuid.uuid4().hex[:6]}",
        "secret": secret, "cred_type": "DB_PASSWORD",
        "owner_module": "datasource",
    })
    assert created.status_code == 200, created.text
    body = created.json()["data"]
    cred_id = body["credential_id"]
    assert body["ref_key"].startswith("cred-")

    fetched = client.get(f"/api/v1/credentials/{cred_id}", headers=_auth())
    assert fetched.status_code == 200
    meta = fetched.json()["data"]
    assert meta["credential_id"] == cred_id
    assert meta["cred_type"] == "DB_PASSWORD"
    assert meta["expired"] is False
    assert "secret" not in meta and "cipher_text" not in meta

    # 落库为密文：明文不出现在密文字节里；解密可还原（内部路径）
    row = _run(lambda s: s.execute(text(
        "SELECT cipher_text FROM public.credential WHERE credential_id=:i"
    ), {"i": cred_id}).scalar_one())
    raw = bytes(row)
    assert secret.encode() not in raw and raw != secret.encode()

    from backend.core.modules.identity.service import IdentityService

    assert _run(lambda s: IdentityService().inject_credential_by_id(cred_id)) == secret

    audit = _run(lambda s: s.execute(text(
        "SELECT count(*) FROM public.audit_log WHERE event_code='CREDENTIAL_CREATE' "
        "AND object_id=:o AND created_by=:c"
    ), {"o": str(cred_id), "c": OPERATOR}).scalar_one())
    assert audit == 1

    deleted = client.delete(f"/api/v1/credentials/{cred_id}", headers=_auth())
    assert deleted.status_code == 200
    assert client.get(f"/api/v1/credentials/{cred_id}",
                      headers=_auth()).status_code == 404
    assert _run(lambda s: s.execute(text(
        "SELECT count(*) FROM public.audit_log WHERE event_code='CREDENTIAL_DELETE' "
        "AND object_id=:o"
    ), {"o": str(cred_id)}).scalar_one()) == 1


def test_credential_requires_permission(client):
    def _deny(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"datasource:read"}),
        )

    set_authorization_resolver(_deny)
    perm_cache.clear()
    resp = client.post("/api/v1/credentials", headers=_auth(), json={
        "name": "TESTDS-denied", "secret": "x",
    })
    assert resp.status_code == 403
    assert resp.json()["code"] == "AUTH-1403"


# ── 存前试连 /api/v1/datasources/test ─────────────────────────────────────
def test_test_params_http_ok_and_denied(client, monkeypatch):
    from backend.shared.security import egress as egress_mod

    ok_client = _HttpClient(_Resp(200))
    monkeypatch.setattr(egress_mod.EgressGuard, "client",
                        lambda self, purpose, timeout_s: ok_client)
    body = {"type": "HTTP", "params_json": {"url": "https://example.invalid/api"}}
    resp = client.post("/api/v1/datasources/test", headers=_auth(), json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["ok"] is True and data["message"] == "连接成功"
    assert isinstance(data["latency_ms"], int)
    assert ok_client.calls == ["https://example.invalid/api"]

    monkeypatch.setattr(egress_mod.EgressGuard, "client",
                        lambda self, purpose, timeout_s: _HttpClient(_Resp(503)))
    failed = client.post("/api/v1/datasources/test", headers=_auth(), json=body)
    assert failed.json()["data"]["ok"] is False
    assert "非 2xx" in failed.json()["data"]["message"]
    assert _ds_count() == 0  # 试连不落库


def test_test_params_table_select1_and_no_persist(client, monkeypatch):
    from backend.core.modules.datasource import service as ds_service

    conn = _Conn()
    monkeypatch.setattr(ds_service, "_connect_table_params",
                        lambda params, credential_ref, timeout_s: conn)

    body = {"type": "TABLE", "params_json": TABLE_PARAMS}
    resp = client.post("/api/v1/datasources/test", headers=_auth(), json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["ok"] is True, data
    assert conn.executed == ["SELECT 1"]
    assert conn.closed is True and conn.rolled is True
    assert _ds_count() == 0

    # 连接异常：ok=false，且不回显主机/账号
    def _boom(params, credential_ref, timeout_s):
        raise OSError("host 10.9.9.9 unreachable")

    monkeypatch.setattr(ds_service, "_connect_table_params", _boom)
    failed = client.post("/api/v1/datasources/test", headers=_auth(), json=body)
    assert failed.status_code == 200
    assert failed.json()["data"]["ok"] is False
    assert "10.9.9.9" not in failed.json()["data"]["message"]

    # 明文密码在试连阶段也被拒绝
    plain = client.post("/api/v1/datasources/test", headers=_auth(), json={
        "type": "TABLE", "params_json": {**TABLE_PARAMS, "password": "pw"},
    })
    assert plain.json()["data"]["ok"] is False


def test_object_param_validation_and_egress_denied(client, monkeypatch):
    from backend.shared.security import egress as egress_mod
    from backend.shared.security.egress import EgressDenied

    missing = client.post("/api/v1/datasources/test", headers=_auth(), json={
        "type": "OBJECT", "params_json": {"bucket": "b"},
    })
    assert missing.json()["data"]["ok"] is False

    plaintext = client.post("/api/v1/datasources/test", headers=_auth(), json={
        "type": "OBJECT", "params_json": {**OBJECT_PARAMS, "secret_key": "pw"},
    })
    assert plaintext.json()["data"]["ok"] is False

    def _deny(self, url, purpose):
        raise EgressDenied("private network not allowed")

    monkeypatch.setattr(egress_mod.EgressGuard, "check_url", _deny)
    denied = _run(lambda s: DataSourceService.test_params(
        s, type_="OBJECT", params=OBJECT_PARAMS, actor=OPERATOR))
    assert denied["ok"] is False
    assert denied["message"] == "目标不可达或不被允许"
    assert _ds_count() == 0

    # 直接走 Service 校验入口：对外仍是 DS-1002 拒绝
    with pytest.raises(ApiError) as exc:
        _run(lambda s: DataSourceService.create(
            s, name=f"TESTDS-obj-{uuid.uuid4().hex[:8]}", type_="OBJECT",
            params=OBJECT_PARAMS, created_by=OPERATOR))
    assert exc.value.code == "DS-1002"
    assert exc.value.status_code == 403


# ── 已保存数据源的真实探测 ────────────────────────────────────────────────
def test_table_test_connection_runs_select1(client, monkeypatch):
    from backend.core.modules.datasource import service as ds_service

    conn = _Conn()
    monkeypatch.setattr(ds_service, "_connect_table_params",
                        lambda params, credential_ref, timeout_s: conn)
    ds_id = _mk_ds("TABLE", TABLE_PARAMS)

    resp = client.post(f"/api/v1/datasources/{ds_id}/test_connection", headers=_auth())
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["result"] == "OK"
    assert conn.executed == ["SELECT 1"]

    state = _run(lambda s: DataSourceService.get(s, ds_id))
    assert state.last_test_result == "OK" and state.last_test_at is not None


def test_object_test_connection_failure_is_persisted(client, monkeypatch):
    from backend.core.modules.datasource import service as ds_service

    ds_id = _mk_ds("OBJECT", OBJECT_PARAMS)

    def _probe_ok(params, credential_ref, timeout_s):
        return None

    monkeypatch.setattr(ds_service, "_probe_object", _probe_ok)
    ok = client.post(f"/api/v1/datasources/{ds_id}/test_connection", headers=_auth())
    assert ok.status_code == 200 and ok.json()["data"]["result"] == "OK"

    def _probe_missing_bucket(params, credential_ref, timeout_s):
        raise ApiError("DS-1001", details={"reason": "bucket_not_found"})

    monkeypatch.setattr(ds_service, "_probe_object", _probe_missing_bucket)
    failed = client.post(f"/api/v1/datasources/{ds_id}/test_connection", headers=_auth())
    assert failed.status_code == 403  # DS-1002 对外统一拒绝
    assert failed.json()["code"] == "DS-1002"

    state = _run(lambda s: DataSourceService.get(s, ds_id))
    assert state.last_test_result == "FAILED"


def test_create_object_datasource_via_api(client, monkeypatch):
    from backend.core.modules.datasource import service as ds_service

    monkeypatch.setattr(ds_service, "_probe_object", lambda *a, **k: None)
    resp = client.post("/api/v1/datasources", headers=_auth(), json={
        "name": f"TESTDS-minio-{uuid.uuid4().hex[:8]}",
        "type": "OBJECT", "params_json": OBJECT_PARAMS,
    })
    assert resp.status_code == 200, resp.text
    ds_id = resp.json()["data"]["datasource_id"]

    detail = client.get(f"/api/v1/datasources/{ds_id}", headers=_auth())
    assert detail.json()["data"]["type"] == "OBJECT"

    # TABLE 明文密码同样在创建阶段被拒
    bad = client.post("/api/v1/datasources", headers=_auth(), json={
        "name": f"TESTDS-bad-{uuid.uuid4().hex[:8]}",
        "type": "TABLE", "params_json": {**TABLE_PARAMS, "password": "pw"},
    })
    assert bad.status_code == 422
    assert bad.json()["code"] == "COMMON-0422"


def test_dataclass_datasource_row_untouched_by_dryrun(client, monkeypatch):
    """试连不改动已存在的同名数据源状态（隔离性回归）。"""
    ds_id = _mk_ds("HTTP", {"url": "https://example.invalid/api"})
    before = _run(lambda s: DataSourceService.get(s, ds_id))
    snapshot = (before.last_test_at, before.last_test_result, before.revision)

    from backend.core.modules.datasource import service as ds_service

    monkeypatch.setattr(ds_service, "_probe_target", lambda *a, **k: (True, ""))
    client.post("/api/v1/datasources/test", headers=_auth(), json={
        "type": "HTTP", "params_json": {"url": "https://example.invalid/api"},
    })
    after = _run(lambda s: s.get(Datasource, ds_id))
    assert (after.last_test_at, after.last_test_result, after.revision) == snapshot


# ── 出站策略目录（GET /api/v1/datasources/egress-options）─────────────────
def test_egress_options_are_chinese_and_report_networks(client, monkeypatch):
    """受控选项：中文标签、默认允许出站、私网段取自配置（前端据此提示内网可达性）。"""
    from backend.core.modules.datasource import service as ds_service
    from backend.shared.security.egress import EgressGuard

    monkeypatch.setattr(ds_service, "_guard", lambda: EgressGuard(
        private_allow={"DATASOURCE": ["192.168.27.0/24"]}))
    resp = client.get("/api/v1/datasources/egress-options", headers=_auth())
    assert resp.status_code == 200, resp.text
    rows = resp.json()["data"]
    assert [r["value"] for r in rows] == ["DATASOURCE", "DATASOURCE_PUBLIC"]
    default = rows[0]
    assert default["is_default"] is True
    assert default["public_only"] is False
    assert default["private_networks"] == ["192.168.27.0/24"]
    assert default["label"] == "允许出站（默认）"
    assert "192.168.27.0/24" in default["description"]
    public = rows[1]
    assert public["label"] == "仅允许公网目标"
    assert public["public_only"] is True
    assert public["private_networks"] == []


def test_egress_purpose_rejects_values_outside_contract(client):
    """purpose 大小写写错会静默变成"仅公网"，因此在契约层直接拒绝。"""
    resp = client.post("/api/v1/datasources/test", headers=_auth(), json={
        "type": "TABLE", "params_json": TABLE_PARAMS, "egress_purpose": "datasource",
    })
    assert resp.status_code == 422
    assert _ds_count() == 0
