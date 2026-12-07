#!/usr/bin/env python3
"""知识检索评测（M2-E2E-02；方案 §7.2 引用正确率 ≥95%、Recall@10 ≥85%）。

两阶段，便于留档与复跑：
  collect  在真实知识库上跑检索，产出每 query 的 top-k 结果（JSONL）
  score    用评测集 + 检索结果计算 Recall@10 与引用正确率，输出报告并判定

评测集格式（JSONL，一行一条；样例见 contracts/eval/retrieval_eval.sample.jsonl）：
  {"id":"q001","query":"...","knowledge_set_ids":[1],
   "relevant":[{"chunk_id":123,"doc_name":"...","chunk_seq":3}]}
  - chunk_id 优先；跨环境不稳定时用 (doc_name, chunk_seq) 匹配。
  - knowledge_set_ids 缺省取 --knowledge-set-ids。

用法：
  python scripts/run_retrieval_eval.py collect --eval-set contracts/eval/cases.jsonl \
      --out results.jsonl
  python scripts/run_retrieval_eval.py score --eval-set contracts/eval/cases.jsonl \
      --results results.jsonl --out eval_report.md
  # 无数据库时校验打分逻辑
  python scripts/run_retrieval_eval.py score --eval-set ... --results ... --dry-run

指标：
  Recall@K = 每条 query 的相关条目被 top-K 召回的比例，取均值。
  引用正确率 = top-K 引用中命中相关条目的比例，取均值（无引用记 0）。
退出码：0 达标；1 未达标；2 参数/文件错误。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _iso() -> str:
    return datetime.now(UTC).isoformat()


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{no} 不是合法 JSON：{exc}") from exc
    return rows


def _key(item: dict[str, Any]) -> tuple:
    """相关条目标识：chunk_id 优先，否则 (doc_name, chunk_seq)。"""
    if item.get("chunk_id") is not None:
        return ("chunk", int(item["chunk_id"]))
    return ("doc", str(item.get("doc_name") or ""), int(item.get("chunk_seq") or -1))


def _candidate_keys(citation: dict[str, Any]) -> set[tuple]:
    """一条引用可能同时提供 chunk_id 与文档定位，任一对上即算命中。"""
    keys: set[tuple] = set()
    chunk_id = citation.get("chunk_id")
    if chunk_id is None:
        chunk_id = citation.get("parent_chunk_id")
    if chunk_id is not None:
        keys.add(("chunk", int(chunk_id)))
    keys.add(("doc", str(citation.get("doc_name") or ""),
              int(citation.get("chunk_seq") or -1)))
    return keys


def score_case(case: dict[str, Any], result: dict[str, Any],
               top_k: int) -> dict[str, Any]:
    relevant = case.get("relevant") or []
    rel_keys = {_key(item) for item in relevant}
    # 引用优先；缺失时退回 items（保留 chunk_id）
    citations = list(result.get("citations") or [])
    if not citations:
        citations = list(result.get("items") or [])
    top = citations[:top_k]
    hit_keys: set[tuple] = set()
    matched = 0
    for citation in top:
        keys = _candidate_keys(citation)
        if keys & rel_keys:
            matched += 1
            hit_keys |= (keys & rel_keys)
    recall = (len(hit_keys) / len(rel_keys)) if rel_keys else 0.0
    precision = (matched / len(top)) if top else 0.0
    return {
        "id": case.get("id"),
        "query": case.get("query"),
        "relevant": len(rel_keys),
        "retrieved": len(top),
        "matched": matched,
        "recall_at_k": round(recall, 4),
        "citation_precision": round(precision, 4),
        "degraded": result.get("degraded") or [],
        "hit": recall >= 1.0,
    }


def score(args: argparse.Namespace) -> int:
    eval_path, res_path = Path(args.eval_set), Path(args.results)
    for path in (eval_path, res_path):
        if not path.is_file():
            print(f"文件不存在：{path}", file=sys.stderr)
            return 2
    try:
        cases = _load_jsonl(eval_path)
        results = _load_jsonl(res_path)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not cases:
        print("评测集为空。", file=sys.stderr)
        return 2

    by_id = {str(r.get("id")): r for r in results}
    details: list[dict[str, Any]] = []
    missing: list[str] = []
    for case in cases:
        result = by_id.get(str(case.get("id")))
        if result is None:
            missing.append(str(case.get("id")))
            continue
        details.append(score_case(case, result, args.top_k))

    if not details:
        print("没有可打分的 query（结果文件 id 与评测集不匹配）。", file=sys.stderr)
        return 2
    recall = sum(d["recall_at_k"] for d in details) / len(details)
    precision = sum(d["citation_precision"] for d in details) / len(details)
    degraded = sum(1 for d in details if d["degraded"])
    passed = (precision >= args.min_citation_precision
              and recall >= args.min_recall) and not (missing and args.strict)
    report = {
        "ts": _iso(),
        "eval_set": str(eval_path),
        "results": str(res_path),
        "queries": len(details),
        "missing_results": missing,
        "top_k": args.top_k,
        "recall_at_k": round(recall, 4),
        "citation_precision": round(precision, 4),
        "degraded_queries": degraded,
        "thresholds": {"min_citation_precision": args.min_citation_precision,
                       "min_recall": args.min_recall},
        "passed": passed,
        "details": details,
    }
    out = Path(args.out)
    if out.suffix.lower() == ".json":
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        out.write_text(_render_markdown(report), encoding="utf-8")
    print(_render_markdown(report))
    print(f"\n报告已写入 {out}")
    return 0 if passed else 1


def _render_markdown(r: dict[str, Any]) -> str:
    lines = [
        "# 知识检索评测报告（M2-E2E-02）",
        "",
        f"- 生成时间：{r['ts']}",
        f"- 评测集：`{r['eval_set']}`（{r['queries']} 条可打分）",
        f"- 结果：`{r['results']}`",
        f"- 结论：**{'通过' if r['passed'] else '未通过'}**",
        "",
        "## 指标",
        "",
        "| 指标 | 实测 | 门槛 |",
        "| --- | --- | --- |",
        f"| Recall@{r['top_k']} | {r['recall_at_k'] * 100:.2f}% | "
        f"{r['thresholds']['min_recall'] * 100:.0f}% |",
        f"| 引用正确率 | {r['citation_precision'] * 100:.2f}% | "
        f"{r['thresholds']['min_citation_precision'] * 100:.0f}% |",
        f"| 降级 query | {r['degraded_queries']} | — |",
        "",
    ]
    if r["missing_results"]:
        lines += ["## 缺失结果", "", ", ".join(f"`{i}`" for i in r["missing_results"]), ""]
    lines += ["## 明细", "",
              f"| ID | 相关数 | 召回数 | 引用数 | 命中 | Recall@{r['top_k']} | 引用正确率 | 降级 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for d in r["details"]:
        lines.append(
            f"| {d['id']} | {d['relevant']} | {round(d['recall_at_k'] * d['relevant'])} | "
            f"{d['retrieved']} | {d['matched']} | {d['recall_at_k'] * 100:.1f}% | "
            f"{d['citation_precision'] * 100:.1f}% | {','.join(d['degraded']) or '—'} |"
        )
    lines += ["", "## 口径", "",
              "- Recall@K：每条 query 的相关条目被 top-K 召回的比例，取均值。",
              "- 引用正确率：top-K 引用中命中相关条目的比例，取均值；无引用记 0。",
              "- 匹配优先 `chunk_id`，跨环境用 `(doc_name, chunk_seq)`。",
              "- 评测集应覆盖业务高频问题与易混问题，结果文件与报告一并归档。"]
    return "\n".join(lines) + "\n"


def collect(args: argparse.Namespace) -> int:
    from sqlalchemy import create_engine

    from backend.core.modules.knowledge.search import KnowledgeSearchService
    from backend.settings import get_settings

    eval_path = Path(args.eval_set)
    if not eval_path.is_file():
        print(f"评测集不存在：{eval_path}", file=sys.stderr)
        return 2
    try:
        cases = _load_jsonl(eval_path)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    dsn = args.dsn or get_settings().db_dsn
    if not dsn:
        print("未配置 OPS_DB_DSN（或 --dsn），无法执行检索。", file=sys.stderr)
        return 2
    if dsn.startswith("kingbase"):
        import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401

    default_sets = [int(x) for x in (args.knowledge_set_ids or "").split(",") if x.strip()]
    engine = create_engine(dsn, pool_pre_ping=True)
    service = KnowledgeSearchService()
    out = Path(args.out)
    written = 0
    with engine.connect() as conn, out.open("w", encoding="utf-8") as fh:
        for case in cases:
            ks_ids = case.get("knowledge_set_ids") or default_sets
            if not ks_ids:
                print(f"{case.get('id')} 缺 knowledge_set_ids，跳过", file=sys.stderr)
                continue
            result = service.search(conn, [int(i) for i in ks_ids],
                                    str(case.get("query") or ""), top_k=args.top_k)
            fh.write(json.dumps({"id": case.get("id"), **result},
                                ensure_ascii=False) + "\n")
            written += 1
    engine.dispose()
    print(f"检索完成：{written} 条 → {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="知识检索评测（M2-E2E-02）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_col = sub.add_parser("collect", help="在真实知识库上跑检索")
    p_col.add_argument("--eval-set", required=True)
    p_col.add_argument("--out", default="results.jsonl")
    p_col.add_argument("--dsn", default=None)
    p_col.add_argument("--knowledge-set-ids", default="",
                       help="评测集未写 knowledge_set_ids 时的默认值，逗号分隔")
    p_col.add_argument("--top-k", type=int, default=10)

    p_sco = sub.add_parser("score", help="计算 Recall@K 与引用正确率")
    p_sco.add_argument("--eval-set", required=True)
    p_sco.add_argument("--results", required=True)
    p_sco.add_argument("--top-k", type=int, default=10)
    p_sco.add_argument("--min-citation-precision", type=float, default=0.95)
    p_sco.add_argument("--min-recall", type=float, default=0.85)
    p_sco.add_argument("--strict", action="store_true",
                       help="结果文件缺 query 即判失败")
    p_sco.add_argument("--out", default="eval_report.md")

    args = parser.parse_args()
    if args.command == "collect":
        return collect(args)
    return score(args)


if __name__ == "__main__":
    raise SystemExit(main())
