"""M2-E2E-02 检索评测打分测试（纯函数，不依赖数据库）。"""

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


ev = _load("run_retrieval_eval_m2", "run_retrieval_eval.py")


def _case(relevant: list[dict], **kw) -> dict:
    return {"id": "q1", "query": "q", "relevant": relevant, **kw}


def test_perfect_hit() -> None:
    case = _case([{"chunk_id": 11}, {"doc_name": "a.md", "chunk_seq": 2}])
    result = {"citations": [{"chunk_id": 11}, {"doc_name": "a.md", "chunk_seq": 2}]}
    out = ev.score_case(case, result, 10)
    assert out["recall_at_k"] == 1.0
    assert out["citation_precision"] == 1.0


def test_chunk_id_preferred_over_doc() -> None:
    case = _case([{"chunk_id": 7, "doc_name": "x.md", "chunk_seq": 0}])
    result = {"citations": [{"chunk_id": 7, "doc_name": "other.md", "chunk_seq": 9}]}
    out = ev.score_case(case, result, 10)
    assert out["matched"] == 1 and out["recall_at_k"] == 1.0


def test_partial_recall_and_precision() -> None:
    case = _case([{"chunk_id": 1}, {"chunk_id": 2}, {"chunk_id": 3}, {"chunk_id": 4}])
    result = {"citations": [{"chunk_id": 1}, {"chunk_id": 2}, {"chunk_id": 99}]}
    out = ev.score_case(case, result, 10)
    assert out["recall_at_k"] == 0.5
    assert round(out["citation_precision"], 4) == round(2 / 3, 4)


def test_top_k_truncates() -> None:
    case = _case([{"chunk_id": 3}])
    result = {"citations": [{"chunk_id": 1}, {"chunk_id": 2}, {"chunk_id": 3}]}
    out = ev.score_case(case, result, 2)
    assert out["retrieved"] == 2 and out["recall_at_k"] == 0.0


def test_empty_citations_scores_zero() -> None:
    out = ev.score_case(_case([{"chunk_id": 1}]), {"citations": []}, 10)
    assert out["citation_precision"] == 0.0 and out["recall_at_k"] == 0.0


def _run_score(tmp_path: Path, cases: list[dict], results: list[dict],
               *extra: str) -> int:
    (tmp_path / "cases.jsonl").write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in cases), encoding="utf-8")
    (tmp_path / "results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in results), encoding="utf-8")
    args = Namespace(
        eval_set=str(tmp_path / "cases.jsonl"),
        results=str(tmp_path / "results.jsonl"),
        top_k=10, min_citation_precision=0.95, min_recall=0.85,
        strict="--strict" in extra, out=str(tmp_path / "report.md"),
    )
    return ev.score(args)


def test_score_pass(tmp_path: Path) -> None:
    cases = [_case([{"chunk_id": 1}]), {"id": "q2", "query": "b",
                                        "relevant": [{"chunk_id": 2}]}]
    results = [{"id": "q1", "citations": [{"chunk_id": 1}]},
               {"id": "q2", "citations": [{"chunk_id": 2}]}]
    assert _run_score(tmp_path, cases, results) == 0
    assert "**通过**" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_score_below_threshold_fails(tmp_path: Path) -> None:
    cases = [_case([{"chunk_id": 1}, {"chunk_id": 2}])]
    results = [{"id": "q1", "citations": [{"chunk_id": 1}, {"chunk_id": 99}]}]
    assert _run_score(tmp_path, cases, results) == 1


def test_missing_result_strict_fails(tmp_path: Path) -> None:
    cases = [_case([{"chunk_id": 1}]), {"id": "q2", "query": "b",
                                        "relevant": [{"chunk_id": 2}]}]
    results = [{"id": "q1", "citations": [{"chunk_id": 1}]}]
    assert _run_score(tmp_path, cases, results) == 0
    assert _run_score(tmp_path, cases, results, "--strict") == 1


def test_bad_jsonl_returns_2(tmp_path: Path) -> None:
    (tmp_path / "cases.jsonl").write_text("{not json}", encoding="utf-8")
    (tmp_path / "results.jsonl").write_text("", encoding="utf-8")
    args = Namespace(
        eval_set=str(tmp_path / "cases.jsonl"), results=str(tmp_path / "results.jsonl"),
        top_k=10, min_citation_precision=0.95, min_recall=0.85,
        strict=False, out=str(tmp_path / "report.md"),
    )
    assert ev.score(args) == 2
