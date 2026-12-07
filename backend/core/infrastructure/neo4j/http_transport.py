"""Neo4j HTTP Transaction API 传输层（M4-20）。

Bolt 驱动只接受 `bolt://` / `neo4j://` 系 scheme；内网或托管环境常只开放
HTTP 端口（Neo4j 4/5 默认 7474）。这里提供 GraphAdapter 所需的最小会话子集，
让 `http://` / `https://` 连接与 bolt 行为一致：

- `session.run(...).data()` / `.single()` / `.consume()`
- `session.execute_write(fn)`：回调内的语句攒成一个事务，一次 POST
- 上下文管理（`with`）

协议：`POST {base}/db/{database}/tx/commit`，请求体
`{"statements": [{"statement": ..., "parameters": {...}}]}`；Neo4j 3.x 自动
回退到 `/db/data/transaction/commit`。连接/协议错误统一转 `TOP-1002`。

说明：这是 **Neo4j 的 HTTP 接口**，不等于通用图数据库协议。NebulaGraph /
TigerGraph 等使用各自协议，需单独的适配器。
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from backend.shared.common.errors import ApiError

HTTP_SCHEMES = ("http", "https")
DEFAULT_DATABASE = "neo4j"
DEFAULT_TIMEOUT = 30.0

# 已解析成功的地址缓存：{(uri, database): url}
_resolved_urls: dict[tuple[str, str | None], str] = {}


def is_http_uri(uri: str | None) -> bool:
    """URI 是否为 HTTP(S) 传输（非 Bolt）。"""
    try:
        return urlparse(str(uri or "").strip()).scheme.lower() in HTTP_SCHEMES
    except ValueError:
        return False


def _base_url(uri: str) -> str:
    """去掉结尾斜杠与 `/browser`，保留用户可能已写的 `/db/<name>` 路径。"""
    parsed = urlparse(str(uri or "").strip())
    path = (parsed.path or "").rstrip("/")
    if path.endswith("/browser"):
        path = path[: -len("/browser")]
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


def tx_url_candidates(uri: str, database: str | None = None) -> list[str]:
    """事务提交地址候选：优先 Neo4j 4/5，404 时回落 3.x 端点。"""
    base = _base_url(uri)
    if "/db/" in base:
        return [f"{base}/tx/commit"]
    db = (str(database).strip() if database else "") or DEFAULT_DATABASE
    return [
        f"{base}/db/{db}/tx/commit",
        f"{base}/db/data/transaction/commit",
    ]


class HttpResult:
    """neo4j.Result 的最小只读投影（adapter 只用到这三个方法）。"""

    def __init__(self, rows: list[dict[str, Any]], columns: list[str] | None = None) -> None:
        self._rows = rows
        self.columns = columns or []

    def data(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def single(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def consume(self) -> None:
        return None

    def __iter__(self):
        return iter(self._rows)

    def __len__(self) -> int:
        return len(self._rows)


class HttpSession:
    """Neo4j HTTP Transaction API 会话（对应 neo4j.Session 的子集）。"""

    def __init__(
        self, uri: str, user: str, password: str, database: str | None = None,
        *, timeout: float = DEFAULT_TIMEOUT, transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._uri = uri
        self._auth = (user, password)
        self._database = database
        self._client = httpx.Client(trust_env=False, timeout=timeout, transport=transport)
        self._buffer: list[tuple[str, dict[str, Any]]] | None = None
        self._candidates: list[str] = []
        self._url: str | None = _resolved_urls.get((uri, database))

    # ---- 上下文 -------------------------------------------------------------
    def __enter__(self) -> "HttpSession":
        return self

    def __exit__(self, *exc: Any) -> bool:
        self.close()
        return False

    def close(self) -> None:
        self._client.close()

    # ---- 语句 ---------------------------------------------------------------
    def run(self, cypher: str, **params: Any) -> HttpResult:
        if self._buffer is not None:      # execute_write 的事务缓冲
            self._buffer.append((cypher, params))
            return HttpResult([])
        return self._execute([(cypher, params)])

    def execute_write(self, fn: Any) -> Any:
        """回调内所有语句攒成一个事务提交（与 bolt 的 execute_write 对齐）。"""
        self._buffer = []
        try:
            result = fn(self)
        finally:
            statements, self._buffer = self._buffer, None
        self._execute(statements)
        return result

    # ---- HTTP ---------------------------------------------------------------
    def _resolve_url(self) -> str:
        if not self._url:
            self._candidates = tx_url_candidates(self._uri, self._database)
            self._url = self._candidates[0]
        return self._url

    def _execute(self, statements: list[tuple[str, dict[str, Any]]]) -> HttpResult:
        payload = {
            "statements": [
                {"statement": statement, "parameters": params or {}}
                for statement, params in statements
            ]
        }
        url = self._resolve_url()
        attempt = 0
        while True:
            try:
                response = self._client.post(url, json=payload, auth=self._auth)
            except httpx.HTTPError as exc:
                raise ApiError("TOP-1002", details={
                    "reason": "http_transport_unreachable",
                    "error": f"{type(exc).__name__}: {exc}"[:300],
                    "url": url,
                }) from exc
            # Neo4j 3.x 没有 /db/{name}/tx/commit：404 时换候选项重试一次
            if response.status_code == 404 and attempt + 1 < len(self._candidates):
                attempt += 1
                url = self._candidates[attempt]
                self._url = url
                continue
            break

        if response.status_code in (401, 403):
            raise ApiError("TOP-1002", details={
                "reason": "http_auth_failed",
                "status": response.status_code,
                "error": response.text[:200],
                "url": url,
            })
        if response.status_code >= 400:
            raise ApiError("TOP-1002", details={
                "reason": "http_status",
                "status": response.status_code,
                "error": response.text[:300],
                "url": url,
            })
        try:
            body = response.json()
        except ValueError as exc:
            raise ApiError("TOP-1002", details={
                "reason": "http_invalid_response",
                "error": response.text[:200],
                "url": url,
            }) from exc

        errors = body.get("errors") or []
        if errors:
            first = errors[0] or {}
            raise ApiError("TOP-1002", details={
                "reason": "cypher_error",
                "code": first.get("code"),
                "error": str(first.get("message") or "")[:300],
            })

        results = body.get("results") or []
        if not results:
            return HttpResult([])
        last = results[-1] or {}
        columns = list(last.get("columns") or [])
        rows = [
            dict(zip(columns, item.get("row") or []))
            for item in (last.get("data") or [])
        ]
        _resolved_urls[(self._uri, self._database)] = url
        return HttpResult(rows, columns)


def probe(
    uri: str, user: str, password: str, database: str | None = None,
    *, timeout: float = 10.0, transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """连通性测试：跑 `RETURN 1`，返回与 bolt 试连一致的 {ok, latency_ms, error}。"""
    started = time.perf_counter()
    session = None
    try:
        session = HttpSession(uri, user, password, database, timeout=timeout,
                              transport=transport)
        result = session.run("RETURN 1 AS ok").single()
        if not result:
            raise RuntimeError("empty_result")
        return {"ok": True,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": None}
    except Exception as exc:  # noqa: BLE001 - 试连失败统一转可展示文案
        message = getattr(exc, "details", None)
        if isinstance(message, dict):
            message = message.get("error") or message.get("reason")
        return {"ok": False,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": str(message or exc).strip()[:512] or type(exc).__name__}
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001, S110 - 关闭失败不掩盖测试结果
                pass
