#!/usr/bin/env python3
"""备份恢复演练（M4-07；05 §14 恢复顺序与验收要求）。

05 §14 的八步顺序：
  1 确定一致性检查点
  2 恢复主库与 MinIO 对象
  3 恢复图谱（离线快照，或按资产源数据重建）
  4 恢复向量集合（优先按文档活动版本重嵌入，备选集合快照）
  5 恢复规则发布清单与索引版本
  6 对账工单 / 重投待办
  7 开放写入
  8 验收：从备份恢复一件真实样例，记录可恢复时间点与耗时

本脚本把「记录」与「核对」自动化，实际 dump/restore 命令由操作员在演练环境执行：
  plan      生成演练手册（含每步命令模板、检查项、回滚点、RPO/RTO 记录表）
  snapshot  采集恢复前/后的基线快照（主库表行数、MinIO 对象、图谱、向量集合、规则指针）
  compare   对比两份快照，输出差异与 RPO/RTO 实测，生成 Markdown 报告

用法：
  python scripts/restore_drill.py plan --out restore_plan.md
  python scripts/restore_drill.py snapshot --out before.json
  # … 执行恢复 …
  python scripts/restore_drill.py snapshot --out after.json
  python scripts/restore_drill.py compare --before before.json --after after.json \
      --backup-at 2026-12-01T02:00:00Z --failover-at 2026-12-01T03:10:00Z \
      --restore-start 2026-12-01T03:20:00Z --restore-end 2026-12-01T04:05:00Z \
      --out restore_report.md

退出码：0 通过；1 有组件不可用或存在关键差异（除非 --allow-unavailable）；
2 参数/文件错误。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# 允许从任意 cwd 直接运行（backend.* 需要仓库根在 sys.path）
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

PLAN_STEPS: list[dict[str, Any]] = [
    {
        "no": 1,
        "name": "确定一致性检查点",
        "check": "记录备份开始/结束时间与 binlog/WAL 位点；确认 RPO 目标（快照间隔）",
        "commands": [
            "# PostgreSQL/金仓：记录当前 WAL 位点",
            "psql \"$OPS_DB_DSN\" -c \"SELECT pg_current_wal_lsn(), now();\"",
            "# 记录 MinIO 对象清单校验和（恢复后比对）",
            "mc find ops/ops-artifacts --print > minio_before.txt",
        ],
        "rollback": "只读操作，无需回滚；位点写入演练记录",
    },
    {
        "no": 2,
        "name": "恢复主库与 MinIO 对象",
        "check": "主库 dump 恢复到演练库；MinIO 对象数/总字节与检查点一致",
        "commands": [
            "# 金仓：sys_dump / pg_dump 逻辑备份恢复（示例）",
            "pg_dump \"$OPS_DB_DSN\" -Fc -f yw_agent_before.dump",
            "pg_restore -d \"$DRILL_DB_DSN\" --clean --if-exists yw_agent_before.dump",
            "# MinIO：mc mirror 回灌",
            "mc mirror backup/ops-artifacts ops/ops-artifacts",
        ],
        "rollback": "演练库独立实例，直接丢弃 DRILL_DB_DSN 指向的库；生产不受影响",
    },
    {
        "no": 3,
        "name": "恢复图谱",
        "check": "Neo4j 社区版仅离线 dump；节点/关系计数与备份时点一致",
        "commands": [
            "neo4j-admin database dump neo4j --to-path=/backup",
            "neo4j-admin database load neo4j --from-path=/backup --overwrite-destination=true",
            "# 校验：节点/关系计数",
            "cypher-shell -a \"$OPS_NEO4J_URI\" -u \"$OPS_NEO4J_USER\" -p \"$OPS_NEO4J_PASSWORD\" \\",
            "  \"MATCH (n) RETURN count(n); MATCH ()-[r]->() RETURN count(r);\"",
        ],
        "rollback": "保留恢复前 dump 文件，load --overwrite-destination 回退",
    },
    {
        "no": 4,
        "name": "恢复向量集合",
        "check": "优先按文档活动版本重嵌入重建；备选 Milvus 集合快照；实体数与文档块数对齐",
        "commands": [
            "# 备选：Milvus 集合快照（backup 工具）",
            "milvus-backup create -n yw_agent_backup",
            "milvus-backup restore -n yw_agent_backup",
            "# 优先：调用文档重嵌入任务（按 activity 活动版本）",
            "python -m backend.worker --task=document.reembed --all-active",
        ],
        "rollback": "保留旧集合；重建失败时切回集合快照（别名切换）",
    },
    {
        "no": 5,
        "name": "恢复规则发布清单与索引版本",
        "check": "release_active_pointer 的 RULE_SET 指针存在且指向 PUBLISHED 版本；rule_version 清单完整",
        "commands": [
            "psql \"$DRILL_DB_DSN\" -c \\",
            "  \"SELECT object_type, object_ref, version_ref FROM release_active_pointer;\"",
            "psql \"$DRILL_DB_DSN\" -c \"SELECT count(*) FROM rule_version;\"",
        ],
        "rollback": "指针回切到上一版本（release rollback 接口），不改历史内容",
    },
    {
        "no": 6,
        "name": "对账工单 / 重投待办",
        "check": "ticket_outbox 无卡死 PENDING；外部单号与外部系统对账；重复投递按幂等键去重",
        "commands": [
            "psql \"$DRILL_DB_DSN\" -c \\",
            "  \"SELECT status, count(*) FROM ticket_outbox GROUP BY status;\"",
            "# 重投：按 outbox dispatcher 正常扫描恢复，不手工改状态",
        ],
        "rollback": "对账只读；重投可暂停 dispatcher（停 worker）后回退",
    },
    {
        "no": 7,
        "name": "开放写入",
        "check": "先解除只读/维护模式，再逐组件放开；观察 /healthz 与错误率 30 分钟",
        "commands": [
            "psql \"$DRILL_DB_DSN\" -c \"SET default_transaction_read_only = off;\"",
            "curl -s http://127.0.0.1:8000/healthz | jq .",
        ],
        "rollback": "重新置只读并关闭入口流量；保留回退窗口",
    },
    {
        "no": 8,
        "name": "验收：恢复一件真实样例",
        "check": "从备份恢复一件真实样例（文档+对话+诊断），记录可恢复时间点与耗时（RPO/RTO）",
        "commands": [
            "python scripts/restore_drill.py snapshot --out after.json",
            "python scripts/restore_drill.py compare --before before.json --after after.json \\",
            "  --backup-at <备份时点> --failover-at <故障时点> \\",
            "  --restore-start <开始恢复> --restore-end <验收通过> --out restore_report.md",
        ],
        "rollback": "验收不通过则回到步骤 2 重新恢复，不得停演",
    },
]


# ---------------------------------------------------------------------------
# 快照
# ---------------------------------------------------------------------------

def _iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now(UTC)).isoformat()


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _snapshot_db(exclude: set[str]) -> dict[str, Any]:
    from sqlalchemy import create_engine, text

    from backend.settings import get_settings

    dsn = get_settings().db_dsn
    if not dsn:
        return {"available": False, "reason": "OPS_DB_DSN 未配置"}
    started = time.monotonic()
    try:
        if dsn.startswith("kingbase"):
            import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401
        engine = create_engine(dsn, pool_pre_ping=True)
        tables: dict[str, int] = {}
        with engine.connect() as conn:
            names = [
                row[0]
                for row in conn.execute(text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_type = 'BASE TABLE' AND table_schema = current_schema() "
                    "ORDER BY table_name"
                ))
            ]
            for name in names:
                if name in exclude:
                    continue
                quoted = name.replace('"', '""')
                tables[name] = int(conn.execute(
                    text(f'SELECT count(*) FROM "{quoted}"')
                ).scalar_one())
            alembic = None
            try:
                alembic = conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one_or_none()
            except Exception:  # noqa: BLE001 —— 未初始化迁移时无此表
                alembic = None
        engine.dispose()
        return {
            "available": True,
            "alembic_version": alembic,
            "table_count": len(tables),
            "total_rows": sum(tables.values()),
            "tables": tables,
            "elapsed_s": round(time.monotonic() - started, 3),
        }
    except Exception as exc:  # noqa: BLE001 —— 演练快照失败要显式记录
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def _snapshot_object_storage() -> dict[str, Any]:
    from backend.settings import get_settings

    cfg = get_settings()
    if not cfg.minio_endpoint:
        return {"available": False, "reason": "OPS_MINIO_ENDPOINT 未配置"}
    started = time.monotonic()
    try:
        from backend.core.infrastructure.minio.client import ArtifactStore

        store = ArtifactStore()
        if not store._client.bucket_exists(store.bucket):  # noqa: SLF001 —— 只读探测
            return {"available": True, "bucket": store.bucket, "objects": 0,
                    "bytes": 0, "note": "bucket 不存在", "elapsed_s": 0}
        objects = 0
        total_bytes = 0
        for obj in store._client.list_objects(store.bucket, recursive=True):  # noqa: SLF001
            objects += 1
            total_bytes += int(getattr(obj, "size", 0) or 0)
        return {
            "available": True,
            "bucket": store.bucket,
            "objects": objects,
            "bytes": total_bytes,
            "elapsed_s": round(time.monotonic() - started, 3),
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def _snapshot_graph() -> dict[str, Any]:
    from backend.settings import get_settings

    cfg = get_settings()
    if not cfg.neo4j_uri:
        return {"available": False, "reason": "OPS_NEO4J_URI 未配置"}
    started = time.monotonic()
    try:
        from neo4j import GraphDatabase

        driver = GraphDatabase.driver(
            cfg.neo4j_uri, auth=(cfg.neo4j_user, cfg.neo4j_password or "")
        )
        try:
            driver.verify_connectivity()
            with driver.session() as session:
                nodes = session.run("MATCH (n) RETURN count(n) AS c").single()["c"]
                rels = session.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
        finally:
            driver.close()
        return {
            "available": True,
            "nodes": int(nodes),
            "relationships": int(rels),
            "elapsed_s": round(time.monotonic() - started, 3),
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def _snapshot_vector() -> dict[str, Any]:
    from backend.settings import get_settings

    cfg = get_settings()
    if not cfg.milvus_uri:
        return {"available": False, "reason": "OPS_MILVUS_URI 未配置"}
    started = time.monotonic()
    try:
        from pymilvus import Collection, connections, utility

        alias = f"restore_drill_{int(time.time() * 1000)}"
        connections.connect(alias=alias, uri=cfg.milvus_uri)
        try:
            collections = []
            for name in utility.list_collections(using=alias):
                try:
                    col = Collection(name, using=alias)
                    col.flush()
                    entities = int(col.num_entities)
                except Exception:  # noqa: BLE001 —— 单集合异常不影响整体
                    entities = -1
                collections.append({"name": name, "entities": entities})
            collections.sort(key=lambda c: c["name"])
        finally:
            connections.disconnect(alias)
        return {
            "available": True,
            "collection_count": len(collections),
            "total_entities": sum(c["entities"] for c in collections if c["entities"] >= 0),
            "collections": collections,
            "elapsed_s": round(time.monotonic() - started, 3),
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def _snapshot_rule_release() -> dict[str, Any]:
    from sqlalchemy import create_engine, text

    from backend.settings import get_settings

    dsn = get_settings().db_dsn
    if not dsn:
        return {"available": False, "reason": "OPS_DB_DSN 未配置"}
    try:
        if dsn.startswith("kingbase"):
            import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401
        engine = create_engine(dsn, pool_pre_ping=True)
        with engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT object_type, object_ref, version_ref "
                "FROM release_active_pointer ORDER BY object_type, object_ref"
            )).mappings().all()
            pointers = [
                {"object_type": r["object_type"], "object_ref": r["object_ref"],
                 "version_ref": r["version_ref"]}
                for r in rows
            ]
            rule_versions = conn.execute(
                text("SELECT count(*) FROM rule_version")
            ).scalar_one()
        engine.dispose()
        return {
            "available": True,
            "pointers": pointers,
            "pointer_count": len(pointers),
            "rule_version_count": int(rule_versions),
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def snapshot(args: argparse.Namespace) -> int:
    exclude = {s.strip() for s in (args.exclude_tables or "").split(",") if s.strip()}
    data = {
        "ts": _iso(),
        "label": args.label,
        "db": _snapshot_db(exclude),
        "object_storage": _snapshot_object_storage(),
        "graph": _snapshot_graph(),
        "vector": _snapshot_vector(),
        "rule_release": _snapshot_rule_release(),
    }
    out = Path(args.out)
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        key: ("ok" if data[key].get("available") else
              f"不可用（{data[key].get('reason', '')}）")
        for key in ("db", "object_storage", "graph", "vector", "rule_release")
    }
    print(json.dumps({"file": str(out), "components": summary}, ensure_ascii=False,
                     indent=2))
    if args.require_all and any(v != "ok" for v in summary.values()):
        return 1
    return 0


# ---------------------------------------------------------------------------
# 对比
# ---------------------------------------------------------------------------

def _flat(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """把快照摊平成 path -> 标量，便于逐项对比。"""
    flat: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flat(value, path))
        elif isinstance(value, list):
            flat[path] = json.dumps(value, ensure_ascii=False, sort_keys=True)
        else:
            flat[path] = value
    return flat


def _diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    added, removed, changed = [], [], []
    for key in sorted(set(before) | set(after)):
        if key not in before:
            added.append({"path": key, "after": after[key]})
        elif key not in after:
            removed.append({"path": key, "before": before[key]})
        elif before[key] != after[key]:
            changed.append({"path": key, "before": before[key], "after": after[key]})
    return {"added": added, "removed": removed, "changed": changed}


def _ms_between(start: datetime | None, end: datetime | None) -> float | None:
    if not start or not end:
        return None
    return round((end - start).total_seconds() / 60, 2)


def compare(args: argparse.Namespace) -> int:
    before_path, after_path = Path(args.before), Path(args.after)
    for path in (before_path, after_path):
        if not path.is_file():
            print(f"快照文件不存在：{path}", file=sys.stderr)
            return 2
    try:
        before = json.loads(before_path.read_text(encoding="utf-8"))
        after = json.loads(after_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"快照不是合法 JSON：{exc}", file=sys.stderr)
        return 2

    components = ("db", "object_storage", "graph", "vector", "rule_release")
    unavailable = [c for c in components if not after.get(c, {}).get("available")]
    diff = _diff(_flat(before), _flat(after))

    # 关键一致性项：组件可用性 / 表行数 / 对象数 / 图节点 / 向量实体 / 规则指针
    keys = {
        "db.alembic_version": "主库迁移版本",
        "db.total_rows": "主库总行数",
        "object_storage.objects": "MinIO 对象数",
        "object_storage.bytes": "MinIO 总字节",
        "graph.nodes": "图谱节点数",
        "graph.relationships": "图谱关系数",
        "vector.total_entities": "向量实体总数",
        "rule_release.pointer_count": "规则发布指针数",
        "rule_release.rule_version_count": "规则版本数",
    }
    bflat, aflat = _flat(before), _flat(after)
    critical = [
        {"item": label, "path": path, "before": bflat.get(path),
         "after": aflat.get(path), "match": bflat.get(path) == aflat.get(path)}
        for path, label in keys.items()
    ]
    # 组件不可用（如上游未配置）时，其关键项无法核对；--allow-unavailable 下跳过
    skipped_paths = {i["path"] for i in critical
                     if any(i["path"].startswith(c + ".") for c in unavailable)}
    for item in critical:
        item["skipped"] = args.allow_unavailable and item["path"] in skipped_paths

    backup_at = _parse_ts(args.backup_at)
    failover_at = _parse_ts(args.failover_at)
    restore_start = _parse_ts(args.restore_start)
    restore_end = _parse_ts(args.restore_end)
    rpo_min = _ms_between(backup_at, failover_at)
    rto_min = _ms_between(restore_start, restore_end)

    passed = not unavailable and all(item["match"] for item in critical)
    if args.allow_unavailable:
        passed = all(item["match"] for item in critical if not item["skipped"])

    report = {
        "ts": _iso(),
        "before": {"file": str(before_path), "ts": before.get("ts"),
                   "label": before.get("label")},
        "after": {"file": str(after_path), "ts": after.get("ts"),
                  "label": after.get("label")},
        "components_unavailable": unavailable,
        "critical": critical,
        "diff": diff,
        "rpo": {"backup_at": args.backup_at, "failover_at": args.failover_at,
                "minutes": rpo_min},
        "rto": {"restore_start": args.restore_start, "restore_end": args.restore_end,
                "minutes": rto_min},
        "passed": passed,
    }
    out = Path(args.out)
    if out.suffix.lower() == ".json":
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        out.write_text(_render_markdown(report), encoding="utf-8")
    print(_render_markdown(report))
    print(f"\n报告已写入 {out}")
    return 0 if passed else 1


def _render_markdown(report: dict[str, Any]) -> str:
    ok = "通过" if report["passed"] else "未通过"
    lines = [
        "# 备份恢复演练报告（05 §14）",
        "",
        f"- 生成时间：{report['ts']}",
        f"- 恢复前快照：`{report['before']['file']}`（{report['before']['ts']}）",
        f"- 恢复后快照：`{report['after']['file']}`（{report['after']['ts']}）",
        f"- 结论：**{ok}**",
        "",
        "## RPO / RTO",
        "",
        "| 指标 | 起点 | 终点 | 实测（分钟） |",
        "| --- | --- | --- | --- |",
        f"| RPO | {report['rpo']['backup_at'] or '—'} | "
        f"{report['rpo']['failover_at'] or '—'} | "
        f"{report['rpo']['minutes'] if report['rpo']['minutes'] is not None else '—'} |",
        f"| RTO | {report['rto']['restore_start'] or '—'} | "
        f"{report['rto']['restore_end'] or '—'} | "
        f"{report['rto']['minutes'] if report['rto']['minutes'] is not None else '—'} |",
        "",
        "## 关键一致性项",
        "",
        "| 项目 | 恢复前 | 恢复后 | 一致 |",
        "| --- | --- | --- | --- |",
    ]
    for item in report["critical"]:
        status = "跳过" if item.get("skipped") else ("是" if item["match"] else "**否**")
        lines.append(
            f"| {item['item']} | {item['before']} | {item['after']} | {status} |"
        )
    lines += ["", "## 组件可用性", ""]
    if report["components_unavailable"]:
        lines.append("不可用组件：" + "、".join(report["components_unavailable"]))
    else:
        lines.append("全部组件快照可用。")
    diff = report["diff"]
    lines += ["", "## 差异明细", "",
              f"- 新增项：{len(diff['added'])}",
              f"- 缺失项：{len(diff['removed'])}",
              f"- 变化项：{len(diff['changed'])}", ""]
    if diff["added"]:
        lines.append("### 新增")
        lines += [f"- `{i['path']}` = {i['after']}" for i in diff["added"]]
    if diff["removed"]:
        lines += ["", "### 缺失"]
        lines += [f"- `{i['path']}`（恢复前 {i['before']}）" for i in diff["removed"]]
    if diff["changed"]:
        lines += ["", "### 变化"]
        lines += [
            f"- `{i['path']}`：{i['before']} → {i['after']}" for i in diff["changed"]
        ]
    lines += ["", "## 结论与后续", "",
              "- 关键项一致且组件可用 → 演练通过；不通过不得停演，按 05 §14 从步骤 2 重来。",
              "- 本报告与两份快照 JSON 一并归档，作为 RPO/RTO 实测证据。"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 演练手册
# ---------------------------------------------------------------------------

def emit_plan(out: Path) -> int:
    lines = [
        "# 备份恢复演练手册（M4-07 / 05 §14）",
        "",
        "> 演练应在独立演练库/演练环境执行，生产库只读导出。每步记录开始/结束时间与结果。",
        "",
        "## 环境变量",
        "",
        "```",
        "OPS_DB_DSN=...        # 源库（只读导出）",
        "DRILL_DB_DSN=...      # 演练库（可覆盖）",
        "OPS_MINIO_* / OPS_NEO4J_* / OPS_MILVUS_URI  # 指向演练实例",
        "```",
        "",
        "## 步骤",
        "",
    ]
    for step in PLAN_STEPS:
        lines += [
            f"### {step['no']}. {step['name']}",
            "",
            f"- 检查项：{step['check']}",
            "- 回滚点：",
            f"  - {step['rollback']}",
            "- 命令模板：",
            "",
            "```bash",
            *step["commands"],
            "```",
            "",
            "| 开始 | 结束 | 耗时 | 结果 | 备注 |",
            "| --- | --- | --- | --- | --- |",
            "|  |  |  |  |  |",
            "",
        ]
    lines += [
        "## RPO / RTO 记录",
        "",
        "| 指标 | 定义 | 实测 | 目标 |",
        "| --- | --- | --- | --- |",
        "| RPO | 故障时点 − 最近可恢复备份时点 |  | 按合同/快照间隔 |",
        "| RTO | 验收通过时间 − 开始恢复时间 |  | 按合同 |",
        "",
        "## 留档",
        "",
        "- `before.json` / `after.json`：恢复前后基线快照（`restore_drill.py snapshot`）",
        "- `restore_report.md`：差异与 RPO/RTO 报告（`restore_drill.py compare`）",
        "- 原始命令输出、监控截图、`/healthz` 记录",
        "",
        "验收通过后不得停演（05 §14）；Neo4j 社区版仅离线 dump，RPO = 快照间隔。",
    ]
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"演练手册已写入 {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="备份恢复演练（M4-07 / 05 §14）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="生成演练手册")
    p_plan.add_argument("--out", default="restore_plan.md")

    p_snap = sub.add_parser("snapshot", help="采集基线快照")
    p_snap.add_argument("--out", default="snapshot.json")
    p_snap.add_argument("--label", default="", help="如 before / after")
    p_snap.add_argument("--exclude-tables", default="metric_sample,metric_aggregate",
                        help="逗号分隔，默认跳过大表")
    p_snap.add_argument("--require-all", action="store_true",
                        help="任一组件不可用即退出 1")

    p_cmp = sub.add_parser("compare", help="对比快照并生成 RPO/RTO 报告")
    p_cmp.add_argument("--before", required=True)
    p_cmp.add_argument("--after", required=True)
    p_cmp.add_argument("--backup-at", default=None)
    p_cmp.add_argument("--failover-at", default=None)
    p_cmp.add_argument("--restore-start", default=None)
    p_cmp.add_argument("--restore-end", default=None)
    p_cmp.add_argument("--out", default="restore_report.md")
    p_cmp.add_argument("--allow-unavailable", action="store_true")

    args = parser.parse_args()
    if args.command == "plan":
        return emit_plan(Path(args.out))
    if args.command == "snapshot":
        return snapshot(args)
    return compare(args)


if __name__ == "__main__":
    raise SystemExit(main())
