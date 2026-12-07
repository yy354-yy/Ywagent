"""数据源元数据浏览（库表 / 字段）——只读，不读取业务数据。

用途：图谱“关系接入”向导里选表、选字段，避免用户手写表名。
约束：
- 仅 TABLE 类型数据源；平台主库与出站策略复用 DataSourceService 的同一套检查；
- 只查 information_schema / 数据字典，`LIMIT` 上限 500，连接用完即回滚关闭；
- schema/table 标识符按驱动白名单正则校验，禁止拼接任意 SQL。
"""

from __future__ import annotations

import re
from typing import Any

from backend.core.modules.datasource.service import (
    _assert_not_platform_db,
    _check_table_target,
    _connect_table,
)
from backend.shared.common.errors import ApiError

MAX_TABLES = 500
DEFAULT_TABLES = 200
MAX_TABLE_NAME = 128
SYSTEM_OWNERS = ("SYS", "SYSDBA", "SYSAUDITOR", "SYSSSO", "CTISYS")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")


def _require_table_datasource(ds: Any) -> None:
    if str(ds.type) != "TABLE":
        raise ApiError("COMMON-0422", details={
            "field": "datasource_id", "reason": "must_be_table_datasource"})


def _require_ident(value: str, field: str) -> str:
    text = str(value or "").strip()
    if not IDENT_RE.match(text):
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "invalid_identifier"})
    return text


def _driver(ds: Any) -> str:
    return str((ds.params_json or {}).get("driver") or "postgresql").lower()


def list_tables(ds: Any, *, schema: str | None = None,
                limit: int = DEFAULT_TABLES) -> dict:
    """列出表：返回 [{schema, name}]；HTTP/OBJECT 数据源直接拒绝。"""
    _require_table_datasource(ds)
    _assert_not_platform_db(ds.params_json or {})
    _check_table_target(ds)
    limit = max(1, min(int(limit or DEFAULT_TABLES), MAX_TABLES))
    driver = _driver(ds)
    conn = _connect_table(ds, timeout_s=5)
    try:
        cursor = conn.cursor()
        try:
            rows = _query_tables(cursor, driver, schema, limit)
        finally:
            cursor.close()
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 元数据读取失败统一为连接不可用
        raise ApiError("DS-1001", details={"reason": "metadata_query_failed"}) from exc
    finally:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        conn.close()
    return {
        "datasource_id": int(ds.datasource_id),
        "driver": driver,
        "tables": [{"schema": str(r[0]), "name": str(r[1])} for r in rows],
    }


def list_columns(ds: Any, *, schema: str, table: str) -> dict:
    """列出字段：[{name, type, nullable}]，按 ordinal_position 排序。"""
    _require_table_datasource(ds)
    _assert_not_platform_db(ds.params_json or {})
    _check_table_target(ds)
    schema = _require_ident(schema, "schema")
    table = _require_ident(table, "table")
    driver = _driver(ds)
    conn = _connect_table(ds, timeout_s=5)
    try:
        cursor = conn.cursor()
        try:
            rows = _query_columns(cursor, driver, schema, table)
        finally:
            cursor.close()
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ApiError("DS-1001", details={"reason": "metadata_query_failed"}) from exc
    finally:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        conn.close()
    return {
        "datasource_id": int(ds.datasource_id),
        "schema": schema,
        "table": table,
        "columns": [
            {"name": str(r[0]), "type": str(r[1] or ""),
             "nullable": str(r[2] or "YES").upper() == "YES"}
            for r in rows
        ],
    }


def _query_tables(cursor: Any, driver: str, schema: str | None,
                  limit: int) -> list[tuple]:
    if driver in ("postgresql", "kingbase"):
        # 金仓沿用 PostgreSQL 目录，但系统模式是 sys/sys_*，与 pg_catalog 不同名。
        hidden = ("pg_catalog", "information_schema")
        if driver == "kingbase":
            hidden += ("sys", "sys_catalog", "sys_hm", "sysaudit", "sysmac")
        marks = ", ".join(["%s"] * len(hidden))
        sql = (
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_type = 'BASE TABLE' "
            f"AND table_schema NOT IN ({marks}) "
        )
        params: list[Any] = list(hidden)
        if schema:
            sql += "AND table_schema = %s "
            params.append(_require_ident(schema, "schema"))
        sql += "ORDER BY table_schema, table_name LIMIT %s"
        params.append(limit)
        cursor.execute(sql, params)
        return list(cursor.fetchall())
    if driver == "mysql":
        sql = (
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_type = 'BASE TABLE' "
        )
        params = []
        if schema:
            sql += "AND table_schema = %s "
            params.append(_require_ident(schema, "schema"))
        else:
            sql += "AND table_schema = DATABASE() "
        sql += "ORDER BY table_name LIMIT %s"
        params.append(limit)
        cursor.execute(sql, params)
        return list(cursor.fetchall())
    if driver == "dameng":
        sql = "SELECT OWNER, TABLE_NAME FROM ALL_TABLES "
        params = []
        if schema:
            sql += "WHERE OWNER = ? "
            params.append(_require_ident(schema, "schema").upper())
        else:
            marks = ", ".join(["?"] * len(SYSTEM_OWNERS))
            sql += f"WHERE OWNER NOT IN ({marks}) "
            params.extend(SYSTEM_OWNERS)
        sql += f"ORDER BY OWNER, TABLE_NAME LIMIT {limit}"
        cursor.execute(sql, params)
        return list(cursor.fetchall())
    raise ApiError("COMMON-0422", details={
        "field": "params_json.driver", "reason": "unsupported_for_metadata"})


def _query_columns(cursor: Any, driver: str, schema: str, table: str) -> list[tuple]:
    if driver in ("postgresql", "kingbase"):
        cursor.execute(
            "SELECT column_name, data_type, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position",
            [schema, table],
        )
        return list(cursor.fetchall())
    if driver == "mysql":
        cursor.execute(
            "SELECT column_name, column_type, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position",
            [schema, table],
        )
        return list(cursor.fetchall())
    if driver == "dameng":
        cursor.execute(
            "SELECT COLUMN_NAME, DATA_TYPE, NULLABLE FROM ALL_TAB_COLUMNS "
            "WHERE OWNER = ? AND TABLE_NAME = ? ORDER BY COLUMN_ID",
            [schema.upper(), table.upper()],
        )
        return list(cursor.fetchall())
    raise ApiError("COMMON-0422", details={
        "field": "params_json.driver", "reason": "unsupported_for_metadata"})


__all__ = ["list_tables", "list_columns"]
