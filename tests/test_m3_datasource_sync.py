"""M3-01 数据源增量同步（复合游标/全量对比）测试（连真金仓；前缀 TESTM3DS）。

覆盖：HTTP keyset 游标推进与空页保留水位、复合游标查询参数、
全量对比摘要不变/变化、失败保留水位、TABLE SQL 构造与驱动拒绝、
水位表结构与审计。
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

from backend.core.api.v1.datasources import router as datasources_router
from backend.core.modules.datasource.models import Datasource
from backend.core.modules.datasource.service import (
    OBJECT_CURSOR_FIELDS,
    DataSourceService,
    _build_table_sync_sql,
    _filter_object_rows,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m3ds"


@pytest.fixture(autouse=True)
def _cleanup_testm3ds():
    """每条用例结束后删除本文件创建的 TESTM3DS 数据源（含水位行），不留残留。"""
    yield
    from backend.shared.persistence.base import _get_default_sessionmaker

    sm = _get_default_sessionmaker()
    with sm() as s, s.begin():
        s.execute(text(
            "DELETE FROM datasource_sync_state WHERE datasource_id IN "
            "(SELECT datasource_id FROM datasource WHERE created_by = :op)"),
            {"op": OPERATOR})
        s.execute(text(
            "DELETE FROM datasource WHERE created_by = :op"), {"op": OPERATOR})


def _run(fn):
    @transactional()
    def _inner():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _inner()


def _mk_ds(db, *, type_: str = "HTTP", params: dict, sync: dict) -> int:
    ds = Datasource(
        public_id="TESTM3DS" + uuid.uuid4().hex[:18],
        name=f"TESTM3DS-{uuid.uuid4().hex[:10]}",
        type=type_,
        params_json={**params, "sync": sync},
        egress_purpose="DATASOURCE",
        status="ACTIVE",
        created_by=OPERATOR,
    )
    db.add(ds)
    db.commit()
    return int(ds.datasource_id)


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Client:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, params=None, **kw):
        self.calls.append(dict(params or {}))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _Resp(item)


def _patch_client(monkeypatch, responses):
    from backend.shared.security import egress as egress_mod

    client = _Client(responses)
    monkeypatch.setattr(egress_mod.EgressGuard, "client",
                        lambda self, purpose, timeout_s: client)
    monkeypatch.setattr(egress_mod.EgressGuard, "check_url",
                        lambda self, url, purpose: None)
    return client


def _sync(ds_id: int, stream_key: str | None = None) -> dict:
    return _run(lambda s: DataSourceService.sync_incremental(
        s, ds_id, stream_key=stream_key, actor=OPERATOR))


def _states(ds_id: int) -> list:
    return _run(lambda s: DataSourceService.list_sync_states(s, ds_id))


def test_http_keyset_advances_and_empty_page_keeps_cursor(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ds_id = _mk_ds(db, params={"url": "https://example.invalid/api", "row_path": "items"},
                       sync={"cursor_fields": ["updated_at", "id"], "page_size": 2})
    client = _patch_client(monkeypatch, [
        {"items": [{"updated_at": "2026-12-02T10:00:00Z", "id": 1},
                   {"updated_at": "2026-12-02T10:01:00Z", "id": 2}]},
        {"items": [{"updated_at": "2026-12-02T10:02:00Z", "id": 3}]},
        {"items": []},
    ])

    first = _sync(ds_id)
    assert first["mode"] == "KEYSET" and first["rows_sampled"] == 2
    assert first["next_cursor"] == {"updated_at": "2026-12-02T10:01:00Z", "id": 2}
    assert first["advanced"] is True
    assert client.calls[0] == {"limit": 2}

    second = _sync(ds_id)
    assert second["next_cursor"] == {"updated_at": "2026-12-02T10:02:00Z", "id": 3}
    # 复合游标按字段名作为查询参数
    assert client.calls[1] == {"updated_at": "2026-12-02T10:01:00Z", "id": 2, "limit": 2}

    third = _sync(ds_id)
    assert third["rows_sampled"] == 0
    assert third["advanced"] is False
    assert third["next_cursor"] == {"updated_at": "2026-12-02T10:02:00Z", "id": 3}

    states = _states(ds_id)
    assert len(states) == 1
    assert states[0].stream_key == "default"
    assert states[0].cursor_json["cursor"]["id"] == 3
    assert states[0].revision == 4
    assert states[0].last_success_at is not None
    audit = _run(lambda s: s.execute(text(
        "SELECT count(*) FROM audit_log WHERE event_code='DATASOURCE_SYNC' "
        "AND object_id=:o"
    ), {"o": str(ds_id)}).scalar_one())
    assert audit == 3


def test_http_full_compare_digest(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ds_id = _mk_ds(db, params={"url": "https://example.invalid/api", "row_path": "items"},
                       sync={"page_size": 5})
    rows = [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]
    _patch_client(monkeypatch, [{"items": rows}, {"items": rows},
                                {"items": [{"id": 1, "v": "changed"}]}])
    first = _sync(ds_id)
    assert first["mode"] == "FULL" and first["changed"] is True
    second = _sync(ds_id)
    assert second["changed"] is False and second["advanced"] is False
    third = _sync(ds_id)
    assert third["changed"] is True
    state = _states(ds_id)[0]
    assert state.cursor_json["last_row_count"] == 1
    assert len(state.cursor_json["digest"]) == 64


def test_http_failure_keeps_cursor(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ds_id = _mk_ds(db, params={"url": "https://example.invalid/api", "row_path": "items"},
                       sync={"cursor_fields": ["id"]})
    _patch_client(monkeypatch, [{"items": [{"id": 7}]}, OSError("down")])
    ok = _sync(ds_id)
    assert ok["next_cursor"] == {"id": 7}
    with pytest.raises(ApiError) as exc:
        _sync(ds_id)
    assert exc.value.code == "DS-1002"
    state = _states(ds_id)[0]
    assert state.cursor_json["cursor"] == {"id": 7}
    assert state.revision == 2


def test_table_sync_sql_and_driver_guard(sessionmaker_, monkeypatch):
    sql, bound = _build_table_sync_sql(
        "public.orders", ["updated_at", "id"],
        {"updated_at": "2026-12-02T10:00:00", "id": 2}, 100,
    )
    assert sql.startswith('SELECT * FROM "public"."orders"')
    assert 'WHERE ("updated_at", "id") > (%s, %s)' in sql
    assert sql.endswith('ORDER BY "updated_at", "id" LIMIT %s')
    assert bound == ["2026-12-02T10:00:00", 2, 100]
    # MySQL 不认双引号（ERROR 1064），必须用反引号
    my_sql, my_bound = _build_table_sync_sql(
        "orders", ["updated_at", "id"],
        {"updated_at": "2026-12-02T10:00:00", "id": 2}, 100, "mysql",
    )
    assert my_sql.startswith("SELECT * FROM `orders`")
    assert "WHERE (`updated_at`, `id`) > (%s, %s)" in my_sql
    assert 'ORDER BY `updated_at`, `id` LIMIT %s' in my_sql
    assert '"' not in my_sql
    assert my_bound == ["2026-12-02T10:00:00", 2, 100]
    with pytest.raises(ApiError) as bad:
        _build_table_sync_sql('public.orders"; DROP TABLE x', [], {}, 10)
    assert bad.value.code == "COMMON-0422"

    with sessionmaker_() as db:
        ds_id = _mk_ds(db, type_="TABLE", params={
            "driver": "dameng", "host": "10.0.0.8", "port": 5236,
            "database": "ops", "user": "ro",
        }, sync={"table": "orders", "cursor_fields": ["id"]})
    with pytest.raises(ApiError) as exc:
        _sync(ds_id)
    assert exc.value.code == "COMMON-0501"
    assert exc.value.details["reason"] == "sync_driver_not_supported"


def test_object_sync_rows_filter():
    """对象存储按 (last_modified, name) 排序 + keyset 过滤（MinIO 不参与真实调用）。"""
    rows = [
        {"name": "b.csv", "last_modified": "2026-12-09T06:20:18+00:00"},
        {"name": "a.csv", "last_modified": "2026-12-09T06:20:18+00:00"},
        {"name": "c.csv", "last_modified": "2026-12-10T01:00:00+00:00"},
    ]
    fields = list(OBJECT_CURSOR_FIELDS)
    assert [r["name"] for r in _filter_object_rows(rows, fields, {})] == [
        "a.csv", "b.csv", "c.csv"]
    assert [r["name"] for r in _filter_object_rows(
        rows, fields, {"last_modified": "2026-12-09T06:20:18+00:00", "name": "b.csv"})] == [
        "c.csv"]
    assert _filter_object_rows(
        rows, fields, {"last_modified": "2026-12-10T01:00:00+00:00", "name": "c.csv"}) == []


def _admin_token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "jti": f"t-{uuid.uuid4().hex[:8]}",
         "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def test_sync_api_endpoints(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ds_id = _mk_ds(db, params={"url": "https://example.invalid/api", "row_path": "items"},
                       sync={"cursor_fields": ["id"]})
    _patch_client(monkeypatch, [{"items": [{"id": 5}]}])

    app = FastAPI()
    app.include_router(datasources_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(
                {"datasource:read", "datasource:write", "datasource:preview"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        client = TestClient(app, raise_server_exceptions=True)
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        before = client.get(f"/api/v1/datasources/{ds_id}/sync-state", headers=hdr)
        assert before.status_code == 200
        assert before.json()["data"] == []

        synced = client.post(f"/api/v1/datasources/{ds_id}/sync", headers=hdr, json={})
        assert synced.status_code == 200
        body = synced.json()["data"]
        assert body["stream_key"] == "default"
        assert body["next_cursor"] == {"id": 5}

        after = client.get(f"/api/v1/datasources/{ds_id}/sync-state", headers=hdr)
        rows = after.json()["data"]
        assert len(rows) == 1
        assert rows[0]["cursor_json"]["cursor"] == {"id": 5}
        assert rows[0]["revision"] == 2
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def test_sync_state_migration_structure(kingbase_engine):
    insp = inspect(kingbase_engine)
    cols = {c["name"] for c in insp.get_columns("datasource_sync_state")}
    assert {"sync_state_id", "datasource_id", "stream_key", "cursor_json",
            "revision", "last_success_at", "created_at", "updated_at"} <= cols
    uqs = {tuple(i["column_names"]) for i in insp.get_indexes("datasource_sync_state")}
    uqs |= {tuple(c["column_names"]) for c in insp.get_unique_constraints("datasource_sync_state")}
    assert ("datasource_id", "stream_key") in uqs
