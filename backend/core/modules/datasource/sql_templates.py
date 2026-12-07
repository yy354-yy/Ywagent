"""SQL 模板校验与结果投影（M2-AG-06；02 §3.4、06 §12.15）。

职责仅限纯函数：
- 保存时用 sqlglot 解析，只允许单条 SELECT（含 CTE），拒绝 DML/DDL、多语句、
  注释、`SELECT INTO`、锁读与非命名占位符；
- 参数先用 JSON Schema（Draft 2020-12）校验，不合法 → DS-1004；
- 结果脱敏与 JSON 化（时间/Decimal/二进制不外泄原始对象）。
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import sqlglot
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from sqlglot import exp
from sqlglot.errors import ParseError

from backend.shared.common.errors import ApiError

DEFAULT_MAX_ROWS = 200
MAX_ROWS_LIMIT = 1000
DEFAULT_TIMEOUT_S = 10
MAX_TIMEOUT_S = 60
MASK = "******"
PLACEHOLDER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
COMMENT_MARKERS = ("--", "/*", "*/")
# 智能体自主查询：系统库/系统表一律不可见（即使配置漏了禁止表）。
SYSTEM_SCHEMAS = frozenset({
    "pg_catalog", "information_schema", "mysql", "performance_schema", "sys",
})
FREE_QUERY_MAX_ROWS_CAP = 500
FREE_QUERY_TIMEOUT_CAP = 30

_FORBIDDEN_NODES = tuple(
    node for node in (
        getattr(exp, name, None) for name in (
            "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter",
            "Command", "Transaction", "Commit", "Rollback", "Grant", "Revoke",
            "Lock", "Parameter",
        )
    ) if node is not None
)


def _invalid(field: str, reason: str) -> ApiError:
    return ApiError("COMMON-0422", details={"field": field, "reason": reason})


def _parse_single_select(sql_text: str, dialect: str = "postgres") -> exp.Select:
    text = (sql_text or "").strip()
    if not text:
        raise _invalid("sql_text", "empty")
    if any(marker in text for marker in COMMENT_MARKERS):
        raise _invalid("sql_text", "comments_not_allowed")
    try:
        statements = sqlglot.parse(
            text, read=dialect, error_level=sqlglot.ErrorLevel.RAISE,
        )
    except ParseError as exc:
        raise _invalid("sql_text", f"parse_error:{exc}") from exc
    if len(statements) != 1:
        raise _invalid("sql_text", "single_statement_required")
    stmt = statements[0]
    if not isinstance(stmt, exp.Select):
        raise _invalid("sql_text", "select_only")
    if stmt.args.get("into") is not None:
        raise _invalid("sql_text", "select_into_not_allowed")
    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise _invalid("sql_text", f"forbidden_node:{type(node).__name__}")
    return stmt


def template_placeholders(sql_text: str) -> list[str]:
    """模板中的命名占位符（保持出现顺序，去重）；非命名占位符直接拒绝。"""
    stmt = _parse_single_select(sql_text)
    names: list[str] = []
    for placeholder in stmt.find_all(exp.Placeholder):
        name = str(placeholder.name or "")
        if not PLACEHOLDER_RE.match(name):
            raise _invalid("sql_text", "named_placeholders_only")
        if name not in names:
            names.append(name)
    return names


def validate_template_sql(sql_text: str) -> list[str]:
    """保存时校验：返回命名占位符清单；不合法抛 COMMON-0422。"""
    return template_placeholders(sql_text)


def _normalized_table(schema: str | None, name: str) -> str:
    return f"{str(schema).strip().lower()}.{str(name).strip().lower()}" \
        if schema else str(name).strip().lower()


def _blocked_sets(blocked_tables: list[str] | tuple[str, ...] | None) -> tuple[set[str], set[str]]:
    blocked = {
        str(item).strip().lower() for item in (blocked_tables or [])
        if str(item).strip()
    }
    blocked_bare = {item.rsplit(".", 1)[-1] for item in blocked if "." in item}
    return blocked, blocked_bare


def assert_table_allowed(
    schema: str | None, name: str,
    blocked_tables: list[str] | tuple[str, ...] | None = None,
) -> None:
    """元数据工具（list_columns）与 SQL 防线共用：系统表/黑名单表一律拒绝。"""
    schema_l = str(schema or "").strip().lower()
    name_l = str(name or "").strip().lower()
    if schema_l in SYSTEM_SCHEMAS or name_l in SYSTEM_SCHEMAS:
        raise _invalid("table", "system_table_not_allowed")
    blocked, blocked_bare = _blocked_sets(blocked_tables)
    if schema_l and name_l and f"{schema_l}.{name_l}" in blocked:
        raise _invalid("table", "table_blocked")
    if name_l in blocked or (not schema_l and name_l in blocked_bare):
        raise _invalid("table", "table_blocked")


def validate_free_sql(
    sql_text: str, blocked_tables: list[str] | tuple[str, ...] | None = None,
    *, dialect: str = "postgres",
) -> str:
    """智能体自由查询的 SQL 防线：单条 SELECT、无占位符/注释、禁止系统表与黑名单表。

    返回规范化后的 SQL（去首尾空白）。任何不合法 → COMMON-0422。
    """
    stmt = _parse_single_select(sql_text, dialect=dialect)
    if next(iter(stmt.find_all(exp.Placeholder)), None) is not None:
        raise _invalid("sql_text", "placeholders_not_allowed")
    # 未写 schema 的查询无法确定默认模式；黑名单里任何 schema.table 的同名表
    # 都按“可能命中”处理（宁可多拦，避免漏掉敏感表）。
    for table in stmt.find_all(exp.Table):
        assert_table_allowed(
            str(table.db or "") or None, str(table.name or ""), blocked_tables)
    return str(sql_text).strip()


def validate_template_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    """参数 Schema 必须是合法 Draft 2020-12 object Schema。"""
    if not isinstance(schema, dict):
        raise _invalid("params_schema_json", "must_be_object")
    if schema.get("type") != "object":
        raise _invalid("params_schema_json", "type_must_be_object")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise _invalid("params_schema_json", f"invalid_schema:{exc.message}") from exc
    return schema


def validate_template_definition(
    sql_text: str, schema: dict[str, Any] | None,
) -> list[str]:
    """SQL + Schema 联合校验：每个占位符必须在 properties 中声明。"""
    placeholders = validate_template_sql(sql_text)
    schema = validate_template_schema(schema)
    declared = set((schema.get("properties") or {}).keys())
    undeclared = [name for name in placeholders if name not in declared]
    if undeclared:
        raise ApiError("COMMON-0422", details={
            "field": "params_schema_json",
            "reason": "undeclared_placeholders",
            "placeholders": undeclared,
        })
    return placeholders


def bind_params(
    schema: dict[str, Any], sql_text: str, params: dict[str, Any] | None,
) -> dict[str, Any]:
    """JSON Schema 校验 + 为缺失的可选占位符补 None（驱动要求全部绑定）。"""
    values = dict(params or {})
    try:
        Draft202012Validator(schema).validate(values)
    except ValidationError as exc:
        path = ".".join(str(p) for p in exc.absolute_path) or "$"
        raise ApiError("DS-1004", details={
            "path": path, "reason": exc.message[:200],
        }) from exc
    properties = schema.get("properties") or {}
    for name in template_placeholders(sql_text):
        if name not in values:
            values[name] = (properties.get(name) or {}).get("default")
    return values


def mask_result_row(row: dict[str, Any], columns: list[str] | None) -> dict[str, Any]:
    """按脱敏列清单掩码（列名不区分大小写）；未命中的列原样返回。"""
    masked = {str(c).lower() for c in (columns or [])}
    return {
        key: (MASK if str(key).lower() in masked and value is not None else jsonable(value))
        for key, value in row.items()
    }


def jsonable(value: Any) -> Any:
    """工具结果必须是可 JSON 序列化的值（不把驱动对象直接交给模型/SSE）。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "<binary>"
    return str(value)
