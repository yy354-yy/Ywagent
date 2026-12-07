"""M4-07 量化验收脚本的单元/集成测试。

覆盖：
- soak_monitor：availability 口径（200 即可达、degraded 单列）、阈值判定
- capacity_probe：阈值判定与 report-only 汇总
- restore_drill：RPO/RTO 计算、快照差异、演练手册八步、对比通过/失败
"""

from __future__ import annotations

import importlib.util
import json
import sys
from argparse import Namespace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


soak = _load("soak_monitor_m407", "soak_monitor.py")
capacity = _load("capacity_probe_m407", "capacity_probe.py")
drill = _load("restore_drill_m407", "restore_drill.py")


def _soak_rows(count: int, degraded_at: int | None = None) -> list[dict]:
    rows = []
    for i in range(count):
        degraded = i == degraded_at
        rows.append({
            "ts": f"2026-12-01T00:00:{i:02d}Z",
            "latency_ms": 100 + i,
            "http_status": 200,
            "status": "degraded" if degraded else "ok",
            "degraded": degraded,
            "components": {"db": "ok"},
        })
    return rows


def test_soak_degraded_counts_as_reachable(tmp_path: Path) -> None:
    path = tmp_path / "soak.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in _soak_rows(10, degraded_at=3)),
                    encoding="utf-8")
    assert soak.summarize(path, 99.9, 800.0) == 0


def test_soak_unreachable_fails_threshold(tmp_path: Path) -> None:
    rows = _soak_rows(10)
    rows[0]["http_status"] = 0
    rows[0]["status"] = "UNREACHABLE"
    path = tmp_path / "soak.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    assert soak.summarize(path, 99.9, 800.0) == 1


def test_capacity_judge_thresholds() -> None:
    base = {
        "levels": [{"concurrency": 4, "error_rate_pct": 0.0,
                    "latency_ms": {"p95": 100}}],
        "thresholds": {"max_error_rate_pct": 1.0, "max_p95_ms": 800.0},
    }
    assert capacity._judge(base) is True
    base["levels"][0]["latency_ms"]["p95"] = 900
    assert capacity._judge(base) is False


def _snapshot(total_rows: int, objects: int = 5) -> dict:
    return {
        "ts": "2026-12-01T00:00:00Z",
        "db": {"available": True, "alembic_version": "m4_0005_openapi",
               "total_rows": total_rows, "tables": {"a": total_rows}},
        "object_storage": {"available": True, "objects": objects, "bytes": 100},
        "graph": {"available": True, "nodes": 10, "relationships": 12},
        "vector": {"available": True, "total_entities": 50,
                   "collections": [{"name": "emb_1", "entities": 50}]},
        "rule_release": {"available": True, "pointer_count": 2,
                         "rule_version_count": 3, "pointers": []},
    }


def _compare(tmp_path: Path, before: dict, after: dict, **kw) -> int:
    (tmp_path / "b.json").write_text(json.dumps(before), encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps(after), encoding="utf-8")
    args = Namespace(
        before=str(tmp_path / "b.json"), after=str(tmp_path / "a.json"),
        backup_at="2026-12-01T02:00:00Z", failover_at="2026-12-01T03:10:00Z",
        restore_start="2026-12-01T03:20:00Z", restore_end="2026-12-01T04:05:00Z",
        out=str(tmp_path / "report.md"), allow_unavailable=False,
    )
    for key, value in kw.items():
        setattr(args, key, value)
    return drill.compare(args)


def test_restore_drill_rpo_rto_and_pass(tmp_path: Path) -> None:
    assert drill._ms_between(
        drill._parse_ts("2026-12-01T02:00:00Z"),
        drill._parse_ts("2026-12-01T03:10:00Z"),
    ) == 70.0
    assert _compare(tmp_path, _snapshot(100), _snapshot(100)) == 0
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "70.0" in report and "45.0" in report


def test_restore_drill_row_loss_fails(tmp_path: Path) -> None:
    assert _compare(tmp_path, _snapshot(100), _snapshot(99)) == 1
    assert "**未通过**" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_restore_drill_unavailable_component_fails(tmp_path: Path) -> None:
    after = _snapshot(100)
    after["graph"] = {"available": False, "reason": "down"}
    assert _compare(tmp_path, _snapshot(100), after) == 1
    assert _compare(tmp_path, _snapshot(100), after, allow_unavailable=True) == 0


def test_restore_plan_covers_eight_steps(tmp_path: Path) -> None:
    out = tmp_path / "plan.md"
    assert drill.emit_plan(out) == 0
    text = out.read_text(encoding="utf-8")
    for name in ("一致性检查点", "恢复主库与 MinIO", "恢复图谱", "恢复向量集合",
                 "恢复规则发布清单", "对账工单", "开放写入", "验收"):
        assert name in text
    assert text.count("### ") >= 8
