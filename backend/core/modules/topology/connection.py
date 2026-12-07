"""Neo4j 连接管理（M4-14）：配置 CRUD、存前试连、运行期解析。

- 密码只进密钥库（`credential.ref_key = graph-conn:{public_id}`），表内只存引用；
- `is_default` 标记运行期连接，服务层保证唯一；`default_build_id` 仅影响拓扑浏览
  的默认选择，不改变 release_active_pointer 与诊断取数；
- `runtime_connection()` 由组合根注入 GraphAdapter，按当前默认连接解密；
  GraphAdapter 以连接签名热切换 driver，无需重启；
- 未配置/表未迁移时返回 None，GraphAdapter 回落环境变量（保持旧行为）。
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select, text

from backend.core.modules.audit.service import record
from backend.core.modules.identity.service import IdentityService
from backend.core.modules.topology.models import GraphBuild, GraphConnection
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import current_session, transactional

ALLOWED_SCHEMES = (
    "bolt", "bolt+s", "bolt+ssc", "neo4j", "neo4j+s", "neo4j+ssc",
    # 内网/托管环境只开放 HTTP 端口时（Neo4j HTTP Transaction API）
    "http", "https",
)


def _credential_ref(public_id: str) -> str:
    return f"graph-conn:{public_id}"


def _normalize_uri(uri: str) -> str:
    value = str(uri or "").strip()
    if not value:
        raise ApiError("COMMON-0422", details={"field": "uri", "reason": "required"})
    parsed = urlparse(value)
    if parsed.scheme not in ALLOWED_SCHEMES or not parsed.hostname:
        raise ApiError("COMMON-0422", details={
            "field": "uri", "reason": "invalid_neo4j_uri",
            "allowed_schemes": list(ALLOWED_SCHEMES)})
    return value


def _normalize_name(name: str) -> str:
    value = str(name or "").strip()
    if not value:
        raise ApiError("COMMON-0422", details={"field": "name", "reason": "required"})
    if len(value) > 128:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "too_long", "max": 128})
    return value


def _normalize_username(username: str) -> str:
    value = str(username or "").strip() or "neo4j"
    if len(value) > 128:
        raise ApiError("COMMON-0422", details={
            "field": "username", "reason": "too_long", "max": 128})
    return value


def _safe_error(exc: BaseException) -> str:
    return str(exc).strip()[:512] or type(exc).__name__


def _test_neo4j(uri: str, username: str, password: str,
                database: str | None = None) -> dict[str, Any]:
    """真实连接测试：Bolt 走 verify_connectivity；HTTP(S) 走 Transaction API。"""
    from backend.core.infrastructure.neo4j.http_transport import is_http_uri, probe

    if is_http_uri(uri):
        return probe(uri, username, password, database)

    from neo4j import GraphDatabase

    started = time.perf_counter()
    driver = None
    try:
        driver = GraphDatabase.driver(uri, auth=(username, password))
        driver.verify_connectivity()
        if database:
            with driver.session(database=database) as session:
                session.run("RETURN 1 AS ok").consume()
        return {"ok": True, "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": None}
    except Exception as exc:  # noqa: BLE001 - 连接失败统一转可展示文案
        return {"ok": False, "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": _safe_error(exc)}
    finally:
        if driver is not None:
            try:
                driver.close()
            except Exception:  # noqa: BLE001, S110 - 关闭失败不掩盖测试结果
                pass


class GraphConnectionService:
    """Neo4j 连接配置与运行期解析（Router 只调本类）。"""

    # ---- 查询 ---------------------------------------------------------------
    @transactional()
    def list_connections(self) -> list[dict[str, Any]]:
        session = current_session()
        assert session is not None
        rows = session.execute(
            select(GraphConnection).order_by(
                GraphConnection.is_default.desc(), GraphConnection.connection_id)
        ).scalars().all()
        return [self._view(row) for row in rows]

    @transactional()
    def get_connection(self, connection_id: int) -> dict[str, Any]:
        return self._view(self._row(current_session(), int(connection_id)))

    # ---- 写入 ---------------------------------------------------------------
    @transactional()
    def create_connection(
        self, *, name: str, uri: str, username: str = "neo4j",
        password: str | None = None, credential_ref: str | None = None,
        database: str | None = None, default_build_id: int | None = None,
        make_default: bool = False, operator: str = "api",
    ) -> dict[str, Any]:
        session = current_session()
        assert session is not None
        name = _normalize_name(name)
        uri = _normalize_uri(uri)
        username = _normalize_username(username)
        database = (str(database).strip() or None) if database else None
        self._assert_unique_name(session, name)

        public_id = new_public_id()
        if password:
            ref = _credential_ref(public_id)
            IdentityService().put_credential(
                ref, password, cred_type="PASSWORD", owner_module="topology",
                name=f"Neo4j {name}", created_by=operator)
        elif credential_ref:
            ref = str(credential_ref).strip()
            IdentityService().inject_credential(ref)   # 存在性/过期校验（明文丢弃）
        else:
            raise ApiError("COMMON-0422", details={
                "field": "password", "reason": "password_or_credential_required"})

        if default_build_id is not None:
            self._assert_build(session, int(default_build_id))
        if make_default:
            self._clear_default(session)

        row = GraphConnection(
            public_id=public_id, name=name, uri=uri, username=username,
            credential_ref=ref, database=database,
            default_build_id=(int(default_build_id) if default_build_id is not None else None),
            is_default=bool(make_default), status="ACTIVE",
            created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        record(
            session, event_code="graph_connection_created",
            subject_type="GRAPH_CONNECTION", subject_id=row.public_id,
            object_type="graph_connection", object_id=str(row.connection_id),
            detail={"name": name, "uri": uri, "database": database,
                    "is_default": bool(make_default)},
            created_by=operator,
        )
        return self._view(row)

    @transactional()
    def update_connection(
        self, connection_id: int, values: dict[str, Any], *,
        expected_revision: int, operator: str = "api",
    ) -> dict[str, Any]:
        session = current_session()
        assert session is not None
        row = self._row(session, int(connection_id))
        if int(row.revision) != int(expected_revision):
            raise ApiError("COMMON-1409", details={
                "resource": "graph_connection", "id": str(connection_id),
                "expected_revision": int(expected_revision),
                "actual_revision": int(row.revision)})

        allowed = {k: v for k, v in values.items() if k in (
            "name", "uri", "username", "database", "default_build_id",
            "password", "credential_ref", "status")}
        if not allowed:
            raise ApiError("COMMON-0422", details={"field": "graph_connection"})

        if "name" in allowed:
            allowed["name"] = _normalize_name(allowed["name"])
            self._assert_unique_name(session, allowed["name"],
                                     exclude_id=int(connection_id))
        if "uri" in allowed:
            allowed["uri"] = _normalize_uri(allowed["uri"])
        if "username" in allowed:
            allowed["username"] = _normalize_username(allowed["username"])
        if "database" in allowed:
            value = str(allowed["database"]).strip() if allowed["database"] else ""
            allowed["database"] = value or None
        if "status" in allowed and allowed["status"] not in ("ACTIVE", "DISABLED"):
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": ["ACTIVE", "DISABLED"]})
        if "default_build_id" in allowed:
            value = allowed["default_build_id"]
            allowed["default_build_id"] = None if value is None else int(value)
            if allowed["default_build_id"] is not None:
                self._assert_build(session, allowed["default_build_id"])

        if "password" in allowed:
            password = str(allowed.pop("password") or "")
            if not password:
                raise ApiError("COMMON-0422", details={
                    "field": "password", "reason": "empty"})
            target_ref = (row.credential_ref
                          if str(row.credential_ref).startswith("graph-conn:")
                          else _credential_ref(row.public_id))
            if target_ref != row.credential_ref:
                IdentityService().put_credential(
                    target_ref, password, cred_type="PASSWORD", owner_module="topology",
                    name=f"Neo4j {row.name}", created_by=operator)
                row.credential_ref = target_ref
            else:
                IdentityService().rotate_credential(target_ref, password, actor=operator)
        if "credential_ref" in allowed:
            ref = str(allowed.pop("credential_ref") or "").strip()
            if not ref:
                raise ApiError("COMMON-0422", details={
                    "field": "credential_ref", "reason": "empty"})
            IdentityService().inject_credential(ref)
            row.credential_ref = ref

        for key, value in allowed.items():
            setattr(row, key, value)
        row.revision = int(row.revision) + 1
        row.updated_at = utcnow()
        row.updated_by = operator
        session.flush()
        record(
            session, event_code="graph_connection_updated",
            subject_type="GRAPH_CONNECTION", subject_id=row.public_id,
            object_type="graph_connection", object_id=str(row.connection_id),
            detail={"fields": sorted(allowed.keys())}, created_by=operator,
        )
        return self._view(row)

    @transactional()
    def activate_connection(self, connection_id: int, *, operator: str = "api") -> dict[str, Any]:
        """设为运行期默认连接（唯一默认；同时恢复 ACTIVE）。"""
        session = current_session()
        assert session is not None
        row = self._row(session, int(connection_id))
        self._clear_default(session)
        row.is_default = True
        row.status = "ACTIVE"
        row.revision = int(row.revision) + 1
        row.updated_at = utcnow()
        row.updated_by = operator
        session.flush()
        record(
            session, event_code="graph_connection_activated",
            subject_type="GRAPH_CONNECTION", subject_id=row.public_id,
            object_type="graph_connection", object_id=str(row.connection_id),
            detail={"name": row.name}, created_by=operator,
        )
        return self._view(row)

    @transactional()
    def delete_connection(self, connection_id: int, *, operator: str = "api") -> dict[str, Any]:
        session = current_session()
        assert session is not None
        row = self._row(session, int(connection_id))
        if row.is_default:
            raise ApiError("COMMON-0422", details={
                "field": "graph_connection", "reason": "default_connection_in_use",
                "hint": "先把其他连接设为默认，再删除当前连接"})
        ref = str(row.credential_ref)
        public_id = row.public_id
        session.delete(row)
        session.flush()
        if ref.startswith("graph-conn:"):
            IdentityService().delete_credential_by_ref(ref, actor=operator)
        record(
            session, event_code="graph_connection_deleted",
            subject_type="GRAPH_CONNECTION", subject_id=public_id,
            object_type="graph_connection", object_id=str(connection_id),
            detail={}, created_by=operator,
        )
        return {"connection_id": int(connection_id), "deleted": True}

    # ---- 测试 ---------------------------------------------------------------
    @transactional()
    def test_params(
        self, *, uri: str, username: str = "neo4j", password: str | None = None,
        credential_ref: str | None = None, database: str | None = None,
    ) -> dict[str, Any]:
        """存前试连：不落库、不写 last_test_*。"""
        uri = _normalize_uri(uri)
        username = _normalize_username(username)
        if password:
            secret = password
        elif credential_ref:
            secret = IdentityService().inject_credential(str(credential_ref).strip())
        else:
            raise ApiError("COMMON-0422", details={
                "field": "password", "reason": "password_or_credential_required"})
        result = _test_neo4j(uri, username, secret,
                            (str(database).strip() or None) if database else None)
        return {"uri": uri, "database": database, **result}

    @transactional()
    def test_connection(self, connection_id: int, *, operator: str = "api") -> dict[str, Any]:
        """测试已保存连接：更新 last_test_*（不递增 revision）。"""
        session = current_session()
        assert session is not None
        row = self._row(session, int(connection_id))
        try:
            secret = IdentityService().inject_credential(str(row.credential_ref))
        except ApiError as exc:
            raise ApiError("TOP-1002", details={
                "reason": "credential_unavailable",
                "connection": row.public_id, "cause": exc.code}) from exc
        result = _test_neo4j(row.uri, row.username, secret, row.database)
        row.last_test_at = utcnow()
        row.last_test_ok = bool(result["ok"])
        row.last_test_error = result["error"]
        row.last_test_latency_ms = int(result["latency_ms"])
        row.updated_at = utcnow()
        row.updated_by = operator
        session.flush()
        record(
            session, event_code="graph_connection_tested",
            subject_type="GRAPH_CONNECTION", subject_id=row.public_id,
            object_type="graph_connection", object_id=str(row.connection_id),
            result="SUCCESS" if result["ok"] else "FAILED",
            detail={"ok": result["ok"], "latency_ms": result["latency_ms"]},
            created_by=operator,
        )
        return {**self._view(row), "test": result}

    # ---- 运行期解析（组合根注入 GraphAdapter） --------------------------------
    @transactional()
    def runtime_connection(self) -> dict[str, Any] | None:
        """默认连接 → GraphAdapter 运行参数；未配置/未迁移返回 None。"""
        session = current_session()
        assert session is not None
        exists = session.execute(text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = 'graph_connection'"
        )).scalar()
        if not exists:
            return None
        row = session.execute(
            select(GraphConnection).where(
                GraphConnection.is_default.is_(True),
                GraphConnection.status == "ACTIVE",
            ).order_by(GraphConnection.connection_id).limit(1)
        ).scalars().first()
        if row is None:
            return None
        try:
            password = IdentityService().inject_credential(str(row.credential_ref))
        except ApiError as exc:
            raise ApiError("TOP-1002", details={
                "reason": "credential_unavailable",
                "connection": row.public_id, "cause": exc.code}) from exc
        return {
            "connection_id": int(row.connection_id),
            "public_id": row.public_id,
            "uri": row.uri, "user": row.username, "password": password,
            "database": row.database,
        }

    @transactional()
    def default_build_id(self) -> int | None:
        """默认连接上配置的拓扑浏览默认图谱（无配置返回 None）。"""
        session = current_session()
        assert session is not None
        exists = session.execute(text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = 'graph_connection'"
        )).scalar()
        if not exists:
            return None
        value = session.execute(
            select(GraphConnection.default_build_id).where(
                GraphConnection.is_default.is_(True),
                GraphConnection.status == "ACTIVE",
            ).order_by(GraphConnection.connection_id).limit(1)
        ).scalar()
        return int(value) if value is not None else None

    # ---- 内部 ---------------------------------------------------------------
    @staticmethod
    def _row(session: Any, connection_id: int) -> GraphConnection:
        row = session.get(GraphConnection, int(connection_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "graph_connection", "id": connection_id})
        return row

    @staticmethod
    def _assert_unique_name(session: Any, name: str, *, exclude_id: int | None = None) -> None:
        stmt = select(GraphConnection.connection_id).where(GraphConnection.name == name)
        if exclude_id is not None:
            stmt = stmt.where(GraphConnection.connection_id != int(exclude_id))
        if session.execute(stmt).first() is not None:
            raise ApiError("COMMON-0409", details={
                "field": "name", "value": name, "reason": "duplicate"})

    @staticmethod
    def _assert_build(session: Any, build_id: int) -> None:
        build = session.get(GraphBuild, int(build_id))
        if build is None:
            raise ApiError("COMMON-0404", details={
                "resource": "graph_build", "id": build_id})
        if build.status != "READY":
            raise ApiError("COMMON-0422", details={
                "field": "default_build_id", "reason": "build_not_ready",
                "status": build.status})

    @staticmethod
    def _clear_default(session: Any) -> None:
        for row in session.execute(
            select(GraphConnection).where(GraphConnection.is_default.is_(True))
        ).scalars().all():
            row.is_default = False
            row.updated_at = utcnow()

    @staticmethod
    def _view(row: GraphConnection) -> dict[str, Any]:
        return {
            "connection_id": int(row.connection_id),
            "public_id": row.public_id,
            "name": row.name,
            "uri": row.uri,
            "username": row.username,
            "database": row.database,
            "default_build_id": (int(row.default_build_id)
                                 if row.default_build_id is not None else None),
            "is_default": bool(row.is_default),
            "status": row.status,
            "credential_configured": bool(row.credential_ref),
            "last_test_at": row.last_test_at,
            "last_test_ok": row.last_test_ok,
            "last_test_error": row.last_test_error,
            "last_test_latency_ms": (int(row.last_test_latency_ms)
                                     if row.last_test_latency_ms is not None else None),
            "revision": int(row.revision),
        }
