"""智能体自主查询的全局策略与旧字段兼容（shared 层纯函数）。

- 全局策略默认开启：enabled=True、blocked_tables=[]、max_rows=200、timeout_s=10；
- 旧数据源级 `params_json.free_query` 仅保留 blocked_tables/max_rows/timeout_s：
  enabled 运行期忽略（由全局开关唯一决定），阻断表并集（大小写不敏感去重），
  行数/超时取全局与旧有效值的较小值后再收敛到合法上限；
- 本模块属 shared 层，不 import core/agent，只依赖 shared 错误定义。
"""

from __future__ import annotations

import re
from typing import Any

from backend.shared.common.errors import ApiError

DEFAULT_GLOBAL_FREE_QUERY: dict[str, Any] = {
    "enabled": True,
    "blocked_tables": [],
    "max_rows": 200,
    "timeout_s": 10,
}
FREE_QUERY_MAX_ROWS_CAP = 500
FREE_QUERY_TIMEOUT_CAP = 30
MAX_BLOCKED_TABLES = 200
BLOCKED_TABLE_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$"
_BLOCKED_TABLE_RE = re.compile(BLOCKED_TABLE_PATTERN)


def _is_int(value: Any) -> bool:
    """严格整数：拒绝 bool（Python 中 bool 是 int 子类）与非整数类型。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _invalid(field: str, reason: str, allowed: Any, **extra: Any) -> ApiError:
    details: dict[str, Any] = {
        "field": field,
        "reason": reason,
        "allowed": allowed,
    }
    details.update(extra)
    return ApiError("COMMON-0422", message="自主查询全局策略校验失败", details=details)


def clean_blocked_tables(
    raw: Any, *, max_items: int | None = MAX_BLOCKED_TABLES,
) -> list[str]:
    """清理阻断表清单：只保留 trim 后合法的单段/两段标识符，大小写不敏感去重。

    保留首次出现的拼写；非法项（非字符串、空串、超长、格式不符）直接忽略。
    """
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        value = item.strip()
        if not value or len(value) > 128:
            continue
        if not _BLOCKED_TABLE_RE.fullmatch(value):
            continue
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
        if max_items is not None and len(out) >= max_items:
            break
    return out


def normalize_global_policy(raw: Any) -> dict[str, Any]:
    """把已存储/外部传入的全局策略规范化为合法值；缺失或损坏字段回退默认值。

    读取路径使用：不因历史脏数据抛错，保证对话/工具查询可用；
    写入路径必须先经 validate_global_policy 严格校验。
    """
    data = raw if isinstance(raw, dict) else {}
    enabled = data.get("enabled", DEFAULT_GLOBAL_FREE_QUERY["enabled"])
    if not isinstance(enabled, bool):
        enabled = DEFAULT_GLOBAL_FREE_QUERY["enabled"]

    blocked_raw = data.get("blocked_tables", [])
    blocked = clean_blocked_tables(blocked_raw, max_items=MAX_BLOCKED_TABLES)

    max_rows = data.get("max_rows", DEFAULT_GLOBAL_FREE_QUERY["max_rows"])
    if not _is_int(max_rows):
        max_rows = DEFAULT_GLOBAL_FREE_QUERY["max_rows"]
    max_rows = max(1, min(int(max_rows), FREE_QUERY_MAX_ROWS_CAP))

    timeout_s = data.get("timeout_s", DEFAULT_GLOBAL_FREE_QUERY["timeout_s"])
    if not _is_int(timeout_s):
        timeout_s = DEFAULT_GLOBAL_FREE_QUERY["timeout_s"]
    timeout_s = max(1, min(int(timeout_s), FREE_QUERY_TIMEOUT_CAP))

    return {
        "enabled": enabled,
        "blocked_tables": blocked,
        "max_rows": max_rows,
        "timeout_s": timeout_s,
    }


def validate_global_policy(payload: Any) -> dict[str, Any]:
    """严格校验全局策略写入载荷；非法抛 COMMON-0422（details 含 field/reason/allowed）。"""
    if not isinstance(payload, dict):
        raise _invalid("policy", "must_be_object", ["object"])

    for key in ("enabled", "blocked_tables", "max_rows", "timeout_s"):
        if key not in payload:
            allowed: Any = {
                "enabled": [True, False],
                "blocked_tables": [0, MAX_BLOCKED_TABLES],
                "max_rows": [1, FREE_QUERY_MAX_ROWS_CAP],
                "timeout_s": [1, FREE_QUERY_TIMEOUT_CAP],
            }[key]
            raise _invalid(key, "required", allowed)

    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise _invalid("enabled", "must_be_bool", [True, False])

    blocked_raw = payload.get("blocked_tables")
    if not isinstance(blocked_raw, list):
        raise _invalid("blocked_tables", "must_be_list", "list")
    if len(blocked_raw) > MAX_BLOCKED_TABLES:
        raise _invalid(
            "blocked_tables", "too_many", [0, MAX_BLOCKED_TABLES],
            max_items=MAX_BLOCKED_TABLES,
        )
    blocked: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(blocked_raw):
        if not isinstance(item, str):
            raise _invalid(
                "blocked_tables", "item_must_be_string", BLOCKED_TABLE_PATTERN,
                index=index,
            )
        value = item.strip()
        if not value:
            raise _invalid(
                "blocked_tables", "empty_identifier", BLOCKED_TABLE_PATTERN,
                index=index,
            )
        if len(value) > 128:
            raise _invalid(
                "blocked_tables", "identifier_too_long", 128,
                index=index,
            )
        if not _BLOCKED_TABLE_RE.fullmatch(value):
            raise _invalid(
                "blocked_tables", "invalid_identifier", BLOCKED_TABLE_PATTERN,
                index=index,
            )
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        blocked.append(value)

    max_rows = payload.get("max_rows")
    if not _is_int(max_rows):
        raise _invalid("max_rows", "must_be_integer", [1, FREE_QUERY_MAX_ROWS_CAP])
    if not 1 <= max_rows <= FREE_QUERY_MAX_ROWS_CAP:
        raise _invalid("max_rows", "out_of_range", [1, FREE_QUERY_MAX_ROWS_CAP])

    timeout_s = payload.get("timeout_s")
    if not _is_int(timeout_s):
        raise _invalid("timeout_s", "must_be_integer", [1, FREE_QUERY_TIMEOUT_CAP])
    if not 1 <= timeout_s <= FREE_QUERY_TIMEOUT_CAP:
        raise _invalid("timeout_s", "out_of_range", [1, FREE_QUERY_TIMEOUT_CAP])

    return {
        "enabled": enabled,
        "blocked_tables": blocked,
        "max_rows": max_rows,
        "timeout_s": timeout_s,
    }


def _blocked_sets(
    blocked_tables: list[str] | tuple[str, ...] | None,
) -> tuple[set[str], set[str]]:
    blocked = {
        str(item).strip().lower() for item in (blocked_tables or [])
        if str(item).strip()
    }
    blocked_bare = {item.rsplit(".", 1)[-1] for item in blocked if "." in item}
    return blocked, blocked_bare


def is_blocked_table(
    schema: str | None, table: str | None,
    blocked_tables: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """判断表是否命中阻断清单（忽略大小写；未写 schema 时按同名表从严拦截）。"""
    schema_l = str(schema or "").strip().lower()
    name_l = str(table or "").strip().lower()
    blocked, blocked_bare = _blocked_sets(blocked_tables)
    if schema_l and name_l and f"{schema_l}.{name_l}" in blocked:
        return True
    if name_l in blocked:
        return True
    if not schema_l and name_l in blocked_bare:
        return True
    return False


def merge_effective_policy(
    global_policy: dict[str, Any] | None,
    legacy_free_query: dict[str, Any] | None,
) -> dict[str, Any]:
    """合并全局策略与旧数据源 free_query，得到运行期有效策略。

    - enabled 仅取全局（旧 enabled 忽略，哪怕旧值为 false）；
    - blocked_tables = 全局 ∪ 旧清单（忽略旧无效项，大小写不敏感去重）；
    - max_rows / timeout_s = min(全局, 旧有效值) 后收敛到 1–500 / 1–30。
    """
    gp = normalize_global_policy(
        global_policy if global_policy is not None else DEFAULT_GLOBAL_FREE_QUERY)
    legacy = legacy_free_query if isinstance(legacy_free_query, dict) else {}

    blocked: list[str] = []
    seen: set[str] = set()
    legacy_blocked = clean_blocked_tables(
        legacy.get("blocked_tables"), max_items=MAX_BLOCKED_TABLES)
    for item in [*gp["blocked_tables"], *legacy_blocked]:
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        blocked.append(item)

    max_rows = int(gp["max_rows"])
    legacy_max = legacy.get("max_rows")
    if _is_int(legacy_max) and 1 <= legacy_max <= FREE_QUERY_MAX_ROWS_CAP:
        max_rows = min(max_rows, int(legacy_max))
    max_rows = max(1, min(max_rows, FREE_QUERY_MAX_ROWS_CAP))

    timeout_s = int(gp["timeout_s"])
    legacy_timeout = legacy.get("timeout_s")
    if _is_int(legacy_timeout) and 1 <= legacy_timeout <= FREE_QUERY_TIMEOUT_CAP:
        timeout_s = min(timeout_s, int(legacy_timeout))
    timeout_s = max(1, min(timeout_s, FREE_QUERY_TIMEOUT_CAP))

    return {
        "enabled": bool(gp["enabled"]),
        "blocked_tables": blocked,
        "max_rows": max_rows,
        "timeout_s": timeout_s,
    }


__all__ = [
    "BLOCKED_TABLE_PATTERN",
    "DEFAULT_GLOBAL_FREE_QUERY",
    "FREE_QUERY_MAX_ROWS_CAP",
    "FREE_QUERY_TIMEOUT_CAP",
    "MAX_BLOCKED_TABLES",
    "clean_blocked_tables",
    "is_blocked_table",
    "merge_effective_policy",
    "normalize_global_policy",
    "validate_global_policy",
]
