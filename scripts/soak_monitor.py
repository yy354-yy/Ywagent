#!/usr/bin/env python3
"""72 小时稳定性采样器（M4-07；02 §11 / 05 §14 验收口径）。

用法：
  # 采样（默认 72h、30s 间隔；中断后可用同一输出文件续采）
  python scripts/soak_monitor.py --base-url http://127.0.0.1:8000 \
      --duration-hours 72 --interval 30 --out soak.jsonl

  # 只汇总已有采样（CI/验收时使用）
  python scripts/soak_monitor.py --report-only soak.jsonl \
      --min-availability 99.9 --max-p95-ms 800

判定：
  - availability = 可达采样数 / 总采样数（/healthz 返回 200；degraded 仍算可达）。
  - ok_pct = status=ok 的占比；degraded 采样单列统计（依赖降级但服务仍可用）。
  - 退出码 0 表示达到阈值；1 表示未达标；2 表示参数/文件错误。
每条采样为一行 JSON，字段稳定，便于后续入库或画图。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100) * (len(ordered) - 1)))))
    return float(ordered[index])


def sample(client: httpx.Client, base_url: str) -> dict[str, Any]:
    started = time.monotonic()
    record: dict[str, Any] = {"ts": _now()}
    try:
        resp = client.get(f"{base_url.rstrip('/')}/healthz")
        record["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
        record["http_status"] = resp.status_code
        if resp.status_code == 200:
            body = resp.json()
            record["status"] = body.get("status")
            record["degraded"] = bool(body.get("degraded"))
            record["components"] = {
                k: v.get("status") for k, v in (body.get("components") or {}).items()
            }
        else:
            record["status"] = "HTTP_ERROR"
            record["degraded"] = True
    except Exception as exc:  # noqa: BLE001 —— 采样失败也是有效观测
        record["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
        record["http_status"] = 0
        record["status"] = "UNREACHABLE"
        record["degraded"] = True
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


def run(args: argparse.Namespace) -> int:
    out = Path(args.out)
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.duration_hours * 3600
    written = 0
    with httpx.Client(timeout=args.timeout_s, follow_redirects=False) as client, \
            out.open("a", encoding="utf-8") as fh:
        try:
            while time.monotonic() < deadline:
                record = sample(client, args.base_url)
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                written += 1
                if args.verbose:
                    print(json.dumps(record, ensure_ascii=False), flush=True)
                time.sleep(max(1.0, args.interval))
        except KeyboardInterrupt:
            print("采样已中断，保留已写入数据。", file=sys.stderr)
    print(f"采样完成：{written} 条 → {out}")
    return summarize(out, args.min_availability, args.max_p95_ms,
                     args.max_degraded_pct)


def summarize(path: Path, min_availability: float, max_p95_ms: float,
              max_degraded_pct: float = 100.0) -> int:
    if not path.is_file():
        print(f"采样文件不存在：{path}", file=sys.stderr)
        return 2
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not rows:
        print("采样文件为空。", file=sys.stderr)
        return 2

    total = len(rows)
    reachable = sum(1 for r in rows if r.get("http_status") == 200)
    ok_count = sum(1 for r in rows if r.get("http_status") == 200
                   and r.get("status") == "ok")
    degraded = sum(1 for r in rows if r.get("degraded"))
    unreachable = sum(1 for r in rows if r.get("status") == "UNREACHABLE")
    latencies = [float(r.get("latency_ms") or 0) for r in rows]
    availability = reachable * 100 / total
    ok_pct = ok_count * 100 / total
    degraded_pct = degraded * 100 / total
    p95 = _percentile(latencies, 95)
    components: dict[str, int] = {}
    for row in rows:
        for name, status in (row.get("components") or {}).items():
            if status != "ok":
                components[name] = components.get(name, 0) + 1

    report = {
        "file": str(path),
        "samples": total,
        "first_ts": rows[0].get("ts"),
        "last_ts": rows[-1].get("ts"),
        "availability_pct": round(availability, 3),
        "ok_pct": round(ok_pct, 3),
        "degraded_samples": degraded,
        "degraded_pct": round(degraded_pct, 3),
        "unreachable_samples": unreachable,
        "latency_ms": {
            "p50": round(_percentile(latencies, 50), 2),
            "p95": round(p95, 2),
            "p99": round(_percentile(latencies, 99), 2),
            "max": round(max(latencies), 2),
            "mean": round(statistics.fmean(latencies), 2),
        },
        "component_degraded_samples": components,
        "thresholds": {"min_availability": min_availability,
                       "max_p95_ms": max_p95_ms,
                       "max_degraded_pct": max_degraded_pct},
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    ok = (availability >= min_availability and p95 <= max_p95_ms
          and degraded_pct <= max_degraded_pct)
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="72h 稳定性采样与汇总（M4-07）")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--duration-hours", type=float, default=72.0)
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument("--timeout-s", type=float, default=5.0)
    parser.add_argument("--out", default="soak.jsonl")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--report-only", metavar="FILE")
    parser.add_argument("--min-availability", type=float, default=99.9)
    parser.add_argument("--max-p95-ms", type=float, default=800.0)
    parser.add_argument("--max-degraded-pct", type=float, default=100.0,
                        help="允许的 degraded 采样占比（默认不限制）")
    args = parser.parse_args()
    if args.report_only:
        return summarize(Path(args.report_only), args.min_availability,
                         args.max_p95_ms, args.max_degraded_pct)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
