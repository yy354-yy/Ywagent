"""Neo4j HTTP Transaction API 传输层单测（M4-20）。

不依赖真实 Neo4j：用 httpx.MockTransport 模拟 200/401/404 与 Cypher 错误，
验证 GraphAdapter 需要的会话子集语义与地址回落。
"""

from __future__ import annotations

import json

import httpx
import pytest

from backend.core.infrastructure.neo4j import http_transport as ht
from backend.shared.common.errors import ApiError


def _ok(columns: list[str], rows: list[list[object]]) -> httpx.Response:
    return httpx.Response(200, json={
        "results": [{"columns": columns, "data": [{"row": row} for row in rows]}],
        "errors": [],
    })


def test_is_http_uri():
    assert ht.is_http_uri("http://127.0.0.1:7474")
    assert ht.is_http_uri("HTTPS://example:7473")
    assert not ht.is_http_uri("bolt://127.0.0.1:7687")
    assert not ht.is_http_uri("neo4j+s://example")
    assert not ht.is_http_uri("")
    assert not ht.is_http_uri(None)


def test_tx_url_candidates():
    assert ht.tx_url_candidates("http://h:7474") == [
        "http://h:7474/db/neo4j/tx/commit",
        "http://h:7474/db/data/transaction/commit",
    ]
    assert ht.tx_url_candidates("http://h:7474/", "graphdb")[0] == (
        "http://h:7474/db/graphdb/tx/commit")
    # 用户已写 /db/<name>：直接用，不再拼一次
    assert ht.tx_url_candidates("http://h:7474/db/graphdb") == [
        "http://h:7474/db/graphdb/tx/commit"]
    # Browser 地址误填也能用
    assert ht.tx_url_candidates("http://h:7474/browser/")[0] == (
        "http://h:7474/db/neo4j/tx/commit")


def test_session_run_single_and_data():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.headers["authorization"].startswith("Basic ")
        seen.append(json.loads(request.content))
        return _ok(["ok", "name"], [[1, "运维"]])

    with ht.HttpSession("http://run.example:7474", "neo4j", "secret",
                        transport=httpx.MockTransport(handler)) as session:
        single = session.run("RETURN 1 AS ok", x=1).single()
        rows = session.run("MATCH (n) RETURN n").data()

    assert single == {"ok": 1, "name": "运维"}
    assert rows == [{"ok": 1, "name": "运维"}]
    assert seen[0]["statements"][0]["parameters"] == {"x": 1}


def test_execute_write_buffers_into_one_transaction():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return _ok(["c"], [[1]])

    def _tx(tx) -> dict:
        tx.run("MERGE (a {id: $id})", id=1)
        tx.run("MERGE (b {id: $id})", id=2)
        return {"node_count": 2}

    with ht.HttpSession("http://write.example:7474", "neo4j", "secret",
                        transport=httpx.MockTransport(handler)) as session:
        result = session.execute_write(_tx)

    assert result == {"node_count": 2}
    assert len(seen) == 1                      # 一个事务只发一次 HTTP
    assert [s["statement"] for s in seen[0]["statements"]] == [
        "MERGE (a {id: $id})", "MERGE (b {id: $id})"]


def test_cypher_error_maps_to_top_1002():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "results": [],
            "errors": [{"code": "Neo.ClientError.Statement.SyntaxError",
                        "message": "boom"}],
        })

    with pytest.raises(ApiError) as exc:
        with ht.HttpSession("http://err.example:7474", "neo4j", "secret",
                            transport=httpx.MockTransport(handler)) as session:
            session.run("BAD CYPHER").single()

    assert exc.value.code == "TOP-1002"
    assert exc.value.details["reason"] == "cypher_error"
    assert "boom" in exc.value.details["error"]


def test_auth_failure_is_explicit():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Unauthorized")

    with pytest.raises(ApiError) as exc:
        with ht.HttpSession("http://auth.example:7474", "neo4j", "bad",
                            transport=httpx.MockTransport(handler)) as session:
            session.run("RETURN 1")

    assert exc.value.code == "TOP-1002"
    assert exc.value.details["reason"] == "http_auth_failed"


def test_404_falls_back_to_three_x_endpoint():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/db/neo4j/tx/commit"):
            return httpx.Response(404, text="not found")
        return _ok(["ok"], [[1]])

    with ht.HttpSession("http://fallback.example:7474", "neo4j", "secret",
                        transport=httpx.MockTransport(handler)) as session:
        assert session.run("RETURN 1 AS ok").single() == {"ok": 1}

    assert calls[0].endswith("/db/neo4j/tx/commit")
    assert calls[1].endswith("/db/data/transaction/commit")


def test_probe_returns_ok_and_error():
    def ok_handler(request: httpx.Request) -> httpx.Response:
        return _ok(["ok"], [[1]])

    ok = ht.probe("http://probe.example:7474", "neo4j", "secret",
                  transport=httpx.MockTransport(ok_handler))
    assert ok["ok"] is True and ok["error"] is None

    def boom_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    bad = ht.probe("http://probe2.example:7474", "neo4j", "secret",
                   transport=httpx.MockTransport(boom_handler))
    assert bad["ok"] is False
    assert "ConnectError" in bad["error"]
