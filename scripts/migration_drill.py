#!/usr/bin/env python3
"""主库迁移演练（M4-08；06 附录 A.1 / 达梦适配影响面.md）。

覆盖两条路线：
  A. 开发金仓 → 生产金仓：dump/restore + 迁移版本/表集合/行数/列数校验 + 回滚步骤
  B. 达梦（DM8）备选：10 项必改清单核对（实际切换需 DM 环境，脚本只做预检与留档）

子命令：
  plan      生成迁移演练手册（前置检查、dump/restore、校验、回滚、达梦清单）
  precheck  只读采集一个库的基线（版本、schema、Alembic、表/行/列/索引、风险列）
  compare   对比源/目标基线，输出差异报告与是否可切换的结论

用法：
  python scripts/migration_drill.py plan --out migration_plan.md
  python scripts/migration_drill.py precheck --dsn "$OPS_DB_DSN" --label source --out src.json
  python scripts/migration_drill.py precheck --dsn "$PROD_DB_DSN" --label target --out dst.json
  python scripts/migration_drill.py compare --source src.json --target dst.json \
      --target-dialect kingbase --out migration_report.md

退出码：0 通过；1 存在阻断差异；2 参数/文件错误。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

RISK_TYPES = ("ARRAY", "json", "jsonb", "USER-DEFINED")

DM_CHECKLIST: list[dict[str, str]] = [
    {"no": "1", "item": "方言注册", "where": "shared/persistence/dialects/dameng/ + migrations/env.py",
     "action": "新增 DM 方言并在 env.py 按 URL scheme 注册"},
    {"no": "2", "item": "原子领取 job", "where": "task/engine.py:259-291 等",
     "action": "验证 SKIP LOCKED/RETURNING；备选 CAS 领取后回查"},
    {"no": "3", "item": "时间运算", "where": "task/engine.py、outbox.py、alert/service.py 等",
     "action": "make_interval → DATEADD/NUMTODSINTERVAL，收口为常量"},
    {"no": "4", "item": "Upsert", "where": "metricstore/store.py、dialects/upsert.py、biz_no.py",
     "action": "ON CONFLICT → MERGE INTO ... USING (SELECT ... FROM DUAL)"},
    {"no": "5", "item": "数组列", "where": "assistant/models.py ARRAY(BigInteger)",
     "action": "改关联表或 JSON/CLOB，新迁移 + 回滚脚本"},
    {"no": "6", "item": "schema 前缀", "where": "m0~m1 迁移中的 public",
     "action": "建 PUBLIC 模式授权，或改 settings.db_schema"},
    {"no": "7", "item": "原生 DDL 标识列", "where": "m1_0003_metric_ds.py",
     "action": "GENERATED ... AS IDENTITY → IDENTITY(1,1)"},
    {"no": "8", "item": "时间默认值", "where": "迁移内 server_default=now()",
     "action": "改 CURRENT_TIMESTAMP（可脚本批量替换）"},
    {"no": "9", "item": "关键词检索索引", "where": "knowledge/search.py:89",
     "action": "无 GIN：走应用层倒排（lexemes + 普通索引）"},
    {"no": "10", "item": "行锁语义", "where": "alert/incident/knowledge/ticket/probe 等 with_for_update",
     "action": "验证 skip_locked；普通 FOR UPDATE DM 支持"},
]


def _iso() -> str:
    return datetime.now(UTC).isoformat()


def _dialect_of(dsn: str) -> str:
    """连接串主方言：kingbase+psycopg2 → kingbase。"""
    scheme = dsn.split(":", 1)[0] if ":" in dsn else dsn
    return scheme.split("+", 1)[0]


# ---------------------------------------------------------------------------
# precheck
# ---------------------------------------------------------------------------

def precheck(args: argparse.Namespace) -> int:
    from sqlalchemy import create_engine, text

    dsn = args.dsn
    dialect = _dialect_of(dsn)
    started = time.monotonic()
    data: dict[str, Any] = {
        "ts": _iso(),
        "label": args.label,
        "dialect": dialect,
        "dsn_masked": _mask(dsn),
        "available": False,
    }
    try:
        if dialect == "kingbase":
            import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401
        engine = create_engine(dsn, pool_pre_ping=True)
        exclude = {s.strip() for s in (args.exclude_tables or "").split(",") if s.strip()}
        with engine.connect() as conn:
            data["server_version"] = _scalar(conn, "SELECT version()", optional=True)
            data["current_schema"] = _scalar(conn, "SELECT current_schema()", optional=True)
            data["current_database"] = _scalar(
                conn, "SELECT current_database()", optional=True
            )
            data["timezone"] = _scalar(conn, "SHOW timezone", optional=True)
            data["alembic_version"] = _scalar(
                conn, "SELECT version_num FROM alembic_version", optional=True
            )
            tables = [r[0] for r in conn.execute(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_type = 'BASE TABLE' AND table_schema = current_schema() "
                "ORDER BY table_name"
            ))]
            details: dict[str, Any] = {}
            for name in tables:
                if name in exclude:
                    continue
                quoted = name.replace('"', '""')
                rows = int(conn.execute(
                    text(f'SELECT count(*) FROM "{quoted}"')
                ).scalar_one())
                cols = conn.execute(text(
                    "SELECT column_name, data_type, is_nullable, column_default "
                    "FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = :t "
                    "ORDER BY ordinal_position"
                ), {"t": name}).mappings().all()
                details[name] = {
                    "rows": rows,
                    "columns": len(cols),
                    "column_types": {c["column_name"]: c["data_type"] for c in cols},
                }
            data["tables"] = details
            data["table_count"] = len(details)
            data["total_rows"] = sum(d["rows"] for d in details.values())
            data["index_count"] = int(_scalar(
                conn,
                "SELECT count(*) FROM pg_indexes WHERE schemaname = current_schema()",
                optional=True,
            ) or 0)
            data["sequence_count"] = int(_scalar(
                conn,
                "SELECT count(*) FROM information_schema.sequences "
                "WHERE sequence_schema = current_schema()",
                optional=True,
            ) or 0)
            data["risk_columns"] = _risk_columns(conn)
            data["fk_count"] = int(_scalar(
                conn,
                "SELECT count(*) FROM information_schema.table_constraints "
                "WHERE constraint_type = 'FOREIGN KEY' AND constraint_schema = current_schema()",
                optional=True,
            ) or 0)
        engine.dispose()
        data["available"] = True
        data["elapsed_s"] = round(time.monotonic() - started, 3)
    except Exception as exc:  # noqa: BLE001 —— 采集失败要显式落盘
        data["reason"] = f"{type(exc).__name__}: {exc}"

    out = Path(args.out)
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "file": str(out), "label": data["label"], "dialect": dialect,
        "available": data["available"],
        "alembic_version": data.get("alembic_version"),
        "tables": data.get("table_count"),
        "rows": data.get("total_rows"),
        "reason": data.get("reason"),
    }, ensure_ascii=False, indent=2))
    return 0 if data["available"] else 1


def _mask(dsn: str) -> str:
    """隐藏连接串密码，避免日志泄露。"""
    if "@" not in dsn:
        return dsn
    head, tail = dsn.split("@", 1)
    if ":" in head:
        head = head.rsplit(":", 1)[0] + ":***"
    return f"{head}@{tail}"


def _scalar(conn: Any, sql: str, optional: bool = False) -> Any:
    from sqlalchemy import text

    try:
        return conn.execute(text(sql)).scalar_one_or_none()
    except Exception:  # noqa: BLE001 —— 可选项在目标库可能不存在
        if optional:
            return None
        raise


def _risk_columns(conn: Any) -> list[dict[str, str]]:
    """金仓→达梦风险列：数组/JSON/自定义类型。"""
    from sqlalchemy import text

    try:
        rows = conn.execute(text(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() "
            "AND data_type IN ('ARRAY', 'json', 'jsonb', 'USER-DEFINED') "
            "ORDER BY table_name, ordinal_position"
        )).mappings().all()
    except Exception:  # noqa: BLE001
        return []
    return [{"table": r["table_name"], "column": r["column_name"],
             "type": r["data_type"]} for r in rows]


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------

def compare(args: argparse.Namespace) -> int:
    src_path, dst_path = Path(args.source), Path(args.target)
    for path in (src_path, dst_path):
        if not path.is_file():
            print(f"基线文件不存在：{path}", file=sys.stderr)
            return 2
    try:
        src = json.loads(src_path.read_text(encoding="utf-8"))
        dst = json.loads(dst_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"基线不是合法 JSON：{exc}", file=sys.stderr)
        return 2
    if not src.get("available") or not dst.get("available"):
        print("源或目标基线不可用，无法对比。", file=sys.stderr)
        return 1

    src_tables = src.get("tables") or {}
    dst_tables = dst.get("tables") or {}
    missing = sorted(set(src_tables) - set(dst_tables))
    extra = sorted(set(dst_tables) - set(src_tables))
    row_diffs, col_diffs = [], []
    for name in sorted(set(src_tables) & set(dst_tables)):
        s, d = src_tables[name], dst_tables[name]
        delta = d["rows"] - s["rows"]
        pct = (delta * 100 / s["rows"]) if s["rows"] else (0.0 if delta == 0 else 100.0)
        if abs(pct) > args.row_tolerance_pct or (s["rows"] != d["rows"]
                                                 and args.row_tolerance_pct == 0):
            row_diffs.append({"table": name, "source": s["rows"], "target": d["rows"],
                              "delta": delta, "delta_pct": round(pct, 3)})
        if s["columns"] != d["columns"]:
            col_diffs.append({"table": name, "source": s["columns"],
                              "target": d["columns"]})
        # 列名/类型逐列比对（列数相同也需确认）
        if s.get("column_types") != d.get("column_types"):
            col_diffs.append({"table": name, "source_types": s.get("column_types"),
                              "target_types": d.get("column_types")})

    version_match = src.get("alembic_version") == dst.get("alembic_version")
    blocking = bool(missing or extra or row_diffs or col_diffs or not version_match)
    target_dialect = args.target_dialect or dst.get("dialect")

    report = {
        "ts": _iso(),
        "source": {"file": str(src_path), "dialect": src.get("dialect"),
                   "alembic_version": src.get("alembic_version"),
                   "tables": src.get("table_count"), "rows": src.get("total_rows")},
        "target": {"file": str(dst_path), "dialect": dst.get("dialect"),
                   "alembic_version": dst.get("alembic_version"),
                   "tables": dst.get("table_count"), "rows": dst.get("total_rows")},
        "target_dialect": target_dialect,
        "version_match": version_match,
        "missing_tables": missing,
        "extra_tables": extra,
        "row_diffs": row_diffs,
        "column_diffs": col_diffs,
        "risk_columns": src.get("risk_columns") or [],
        "dm_checklist": DM_CHECKLIST if target_dialect in ("dameng", "dm") else [],
        "blocking": blocking,
        "passed": not blocking,
    }
    out = Path(args.out)
    if out.suffix.lower() == ".json":
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        out.write_text(_render_markdown(report), encoding="utf-8")
    print(_render_markdown(report))
    print(f"\n报告已写入 {out}")
    return 0 if report["passed"] else 1


def _render_markdown(r: dict[str, Any]) -> str:
    lines = [
        "# 主库迁移演练报告（M4-08）",
        "",
        f"- 生成时间：{r['ts']}",
        f"- 源库：`{r['source']['dialect']}`，Alembic `{r['source']['alembic_version']}`，"
        f"{r['source']['tables']} 表 / {r['source']['rows']} 行",
        f"- 目标库：`{r['target']['dialect']}`，Alembic `{r['target']['alembic_version']}`，"
        f"{r['target']['tables']} 表 / {r['target']['rows']} 行",
        f"- 结论：**{'通过' if r['passed'] else '阻断'}**",
        "",
        "## 校验项",
        "",
        "| 项目 | 结果 |",
        "| --- | --- |",
        f"| Alembic 版本一致 | {'是' if r['version_match'] else '**否**'} |",
        f"| 缺失表 | {len(r['missing_tables'])} |",
        f"| 多余表 | {len(r['extra_tables'])} |",
        f"| 行数差异 | {len(r['row_diffs'])} |",
        f"| 列差异 | {len(r['column_diffs'])} |",
        "",
    ]
    if r["missing_tables"]:
        lines += ["## 缺失表", "", *[f"- `{t}`" for t in r["missing_tables"]], ""]
    if r["extra_tables"]:
        lines += ["## 多余表", "", *[f"- `{t}`" for t in r["extra_tables"]], ""]
    if r["row_diffs"]:
        lines += ["## 行数差异", "", "| 表 | 源 | 目标 | 差值 | 差比% |",
                  "| --- | --- | --- | --- | --- |"]
        lines += [f"| {d['table']} | {d['source']} | {d['target']} | {d['delta']} | "
                  f"{d['delta_pct']} |" for d in r["row_diffs"]]
        lines.append("")
    if r["column_diffs"]:
        lines += ["## 列差异", ""]
        for d in r["column_diffs"]:
            if "source_types" in d:
                lines.append(f"- `{d['table']}` 列类型不一致")
            else:
                lines.append(f"- `{d['table']}` 列数 {d['source']} → {d['target']}")
        lines.append("")
    if r["risk_columns"]:
        lines += ["## 金仓→达梦风险列（数组/JSON）", "",
                  "| 表 | 列 | 类型 |", "| --- | --- | --- |"]
        lines += [f"| {c['table']} | {c['column']} | {c['type']} |"
                  for c in r["risk_columns"]]
        lines.append("")
    if r["dm_checklist"]:
        lines += ["## 达梦 10 项必改核对（未实测需人工确认）", "",
                  "| # | 项 | 位置 | 处理 | 结论 |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {c['no']} | {c['item']} | `{c['where']}` | {c['action']} | 待确认 |"
                  for c in r["dm_checklist"]]
        lines.append("")
    lines += ["## 回滚", "",
              "- 切回 `OPS_DB_DSN` 指向原金仓库；保留原库不删，恢复窗口内只回切流量。",
              "- 若已写入目标库：先停写入 → 导出增量 → 回灌原库 → 校验行数 → 放开写入。",
              "- 达梦路线：切回金仓 DSN，移除 `dameng` 分支/方言注册；DM 库直接弃用。"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def emit_plan(out: Path) -> int:
    lines = [
        "# 主库迁移演练手册（M4-08）",
        "",
        "> 目标：开发金仓 → 生产金仓的可重复迁移；达梦为备选路线（需 DM 环境）。",
        "",
        "## 0. 前置检查",
        "",
        "```bash",
        "python scripts/migration_drill.py precheck --dsn \"$OPS_DB_DSN\" \\",
        "  --label source --out src.json",
        "python scripts/migration_drill.py precheck --dsn \"$PROD_DB_DSN\" \\",
        "  --label target --out dst.json",
        "```",
        "",
        "检查：源/目标版本、字符集、`current_schema`、Alembic head、表/行/列/索引、"
        "外键、数组/JSON 风险列。",
        "",
        "## 1. 备份",
        "",
        "```bash",
        "pg_dump \"$OPS_DB_DSN\" -Fc -f yw_agent_$(date +%Y%m%d%H%M).dump",
        "# 金仓：sys_dump 同参数；确认退出码与文件大小",
        "```",
        "",
        "## 2. 恢复/初始化目标库",
        "",
        "```bash",
        "createdb -h <prod-host> -U <user> yw_agent",
        "pg_restore -d \"$PROD_DB_DSN\" --clean --if-exists --no-owner yw_agent_*.dump",
        "```",
        "",
        "## 3. 迁移版本对齐",
        "",
        "```bash",
        "$env:OPS_DB_DSN=\"$PROD_DB_DSN\"",
        "python -m alembic upgrade head",
        "python -m alembic current",
        "```",
        "",
        "## 4. 校验",
        "",
        "```bash",
        "python scripts/migration_drill.py compare --source src.json --target dst.json \\",
        "  --target-dialect kingbase --out migration_report.md",
        "```",
        "",
        "通过标准：Alembic 版本一致、表集合一致、行数/列类型无差异。",
        "",
        "## 5. 回滚",
        "",
        "1. 停写入（入口摘流/维护模式）。",
        "2. `OPS_DB_DSN` 切回原库，重启 api/worker/beat。",
        "3. 若目标库已产生增量：导出 → 回灌原库 → `compare` 复核。",
        "4. 保留目标库与 dump 至少一个恢复窗口，确认后再清理。",
        "",
        "## 6. 达梦备选路线",
        "",
        "先跑 `precheck` 看 `risk_columns`（ARRAY/JSON），再按 10 项必改逐项确认；",
        "切换后必须全量 `upgrade head` → `downgrade` → `upgrade`，并跑三项独立测试：",
        "",
        "```bash",
        "pytest tests/test_migrations.py",
        "pytest tests/test_task_engine.py tests/test_task_api.py tests/test_beat_lock.py",
        "pytest tests/test_e2e_scenarios.py tests/test_e2e_m1.py tests/test_metric_ds.py",
        "pytest tests/test_persistence.py",
        "```",
        "",
        "## 7. 达梦 10 项必改清单",
        "",
        "| # | 项 | 位置 | 处理 | 结论 |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines += [f"| {c['no']} | {c['item']} | `{c['where']}` | {c['action']} | 待确认 |"
              for c in DM_CHECKLIST]
    lines += ["", "详见 `达梦适配影响面.md`；无 DM 环境时本项只登记不实测。"]
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"迁移演练手册已写入 {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="主库迁移演练（M4-08）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="生成迁移演练手册")
    p_plan.add_argument("--out", default="migration_plan.md")

    p_pre = sub.add_parser("precheck", help="只读采集库基线")
    p_pre.add_argument("--dsn", required=True)
    p_pre.add_argument("--label", default="")
    p_pre.add_argument("--out", default="precheck.json")
    p_pre.add_argument("--exclude-tables", default="metric_sample,metric_aggregate")

    p_cmp = sub.add_parser("compare", help="对比源/目标基线")
    p_cmp.add_argument("--source", required=True)
    p_cmp.add_argument("--target", required=True)
    p_cmp.add_argument("--target-dialect", default=None)
    p_cmp.add_argument("--row-tolerance-pct", type=float, default=0.0)
    p_cmp.add_argument("--out", default="migration_report.md")

    args = parser.parse_args()
    if args.command == "plan":
        return emit_plan(Path(args.out))
    if args.command == "precheck":
        return precheck(args)
    return compare(args)


if __name__ == "__main__":
    raise SystemExit(main())
