"""M4-08 主库迁移演练脚本测试（不依赖真实数据库）。"""

from __future__ import annotations

import importlib.util
import json
import sys
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


drill = _load("migration_drill_m408", "migration_drill.py")


def _base(version: str = "m4_0005_openapi", tables: dict | None = None) -> dict:
    tables = tables or {
        "sys_user": {"rows": 10, "columns": 5, "column_types": {"id": "bigint"}},
        "incident": {"rows": 3, "columns": 4, "column_types": {"id": "bigint"}},
    }
    return {
        "ts": "2026-12-01T00:00:00Z",
        "dialect": "kingbase",
        "available": True,
        "alembic_version": version,
        "tables": tables,
        "table_count": len(tables),
        "total_rows": sum(t["rows"] for t in tables.values()),
        "risk_columns": [],
    }


def _compare(tmp_path: Path, src: dict, dst: dict, **kw) -> int:
    (tmp_path / "s.json").write_text(json.dumps(src), encoding="utf-8")
    (tmp_path / "d.json").write_text(json.dumps(dst), encoding="utf-8")
    args = Namespace(
        source=str(tmp_path / "s.json"), target=str(tmp_path / "d.json"),
        target_dialect=kw.get("target_dialect"), row_tolerance_pct=kw.get(
            "row_tolerance_pct", 0.0),
        out=str(tmp_path / "report.md"),
    )
    return drill.compare(args)


def test_migration_plan_lists_ten_dm_items(tmp_path: Path) -> None:
    out = tmp_path / "plan.md"
    assert drill.emit_plan(out) == 0
    text = out.read_text(encoding="utf-8")
    assert text.count("| 待确认 |") >= 10
    for keyword in ("方言注册", "原子领取 job", "Upsert", "数组列", "回滚"):
        assert keyword in text


def test_migration_compare_pass(tmp_path: Path) -> None:
    assert _compare(tmp_path, _base(), _base()) == 0
    assert "**通过**" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_migration_compare_version_mismatch_blocks(tmp_path: Path) -> None:
    assert _compare(tmp_path, _base(), _base(version="m4_0004_model_quota")) == 1
    assert "**阻断**" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_migration_compare_row_loss_blocks(tmp_path: Path) -> None:
    dst = _base()
    dst["tables"]["incident"]["rows"] = 2
    assert _compare(tmp_path, _base(), dst) == 1


def test_migration_compare_missing_table_blocks(tmp_path: Path) -> None:
    dst = _base()
    del dst["tables"]["incident"]
    dst["table_count"] = 1
    assert _compare(tmp_path, _base(), dst) == 1
    assert "incident" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_migration_compare_tolerance_allows_small_drift(tmp_path: Path) -> None:
    dst = _base()
    dst["tables"]["sys_user"]["rows"] = 10 + 1  # 10%
    assert _compare(tmp_path, _base(), dst, row_tolerance_pct=20.0) == 0


def test_migration_compare_dameng_checklist(tmp_path: Path) -> None:
    assert _compare(tmp_path, _base(), _base(), target_dialect="dameng") == 0
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "达梦 10 项必改核对" in text
    assert "MERGE INTO" in text


def test_precheck_unreachable_dsn_records_failure(tmp_path: Path) -> None:
    out = tmp_path / "pre.json"
    args = Namespace(dsn="kingbase+psycopg2://u:p@127.0.0.1:1/none",
                     label="source", out=str(out), exclude_tables="")
    assert drill.precheck(args) == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["available"] is False and data["reason"]
    assert "u:***@127.0.0.1:1/none" in data["dsn_masked"]


def test_mask_hides_password() -> None:
    masked = drill._mask("kingbase+psycopg2://ywops:secret@host:54321/db")
    assert "secret" not in masked
    assert masked.endswith("@host:54321/db")
