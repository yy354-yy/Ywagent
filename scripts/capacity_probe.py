#!/usr/bin/env python3
"""峰值容量压测（M4-07；02 §11 性能口径 / 05 §14 验收）。

按并发梯度（默认 1→4→8→16→32→64）对只读端点持续施压，输出每档的
吞吐（RPS）、延迟分位（p50/p95/p99/max）与错误率，并给出是否达标的判定。

用法：
  # 本机服务，默认打 /healthz，每档 10s
  python scripts/capacity_probe.py --base-url http://127.0.0.1:8000

  # 带鉴权打业务只读端点
  python scripts/capacity_probe.py --base-url http://127.0.0.1:8000 \
      --path /healthz --path /api/v1/assistants --token "$env:OPS_TOKEN" \
      --levels 1,8,32,64 --duration 15 --json-out capacity.json

  # 只汇总既有结果（CI / 验收留档）
  python scripts/capacity_probe.py --report-only capacity.json

判定（任一档不满足即失败）：
  - 错误率（HTTP >=500 或传输异常）<= --max-error-rate-pct
  - p95 延迟 <= --max-p95-ms
退出码：0 达标；1 未达标；2 参数/文件错误。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

_READ_PATHS_DEFAULT = ("/healthz",)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100) * (len(ordered) - 1)))))
    return float(ordered[index])


def _worker(
    client: httpx.Client,
    url: str,
    stop_at: float,
    lock: threading.Lock,
    bucket: dict[str, Any],
) -> None:
    """持续打一个 worker，直到到达 stop_at（monotonic 秒）。"""
    while time.monotonic() < stop_at:
        started = time.monotonic()
        try:
            resp = client.get(url)
            elapsed = (time.monotonic() - started) * 1000
            code = resp.status_code
            error = None
        except Exception as exc:  # noqa: BLE001 —— 传输异常计入错误率
            elapsed = (time.monotonic() - started) * 1000
            code = 0
            error = f"{type(exc).__name__}"
        with lock:
            bucket["latencies"].append(elapsed)
            bucket["status"][code] = bucket["status"].get(code, 0) + 1
            if error:
                bucket["errors"][error] = bucket["errors"].get(error, 0) + 1


def run_level(
    base_url: str,
    paths: list[str],
    concurrency: int,
    duration_s: float,
    timeout_s: float,
    headers: dict[str, str],
) -> dict[str, Any]:
    """跑一档并发，返回该档统计。"""
    urls = [f"{base_url.rstrip('/')}{p}" for p in paths]
    lock = threading.Lock()
    bucket: dict[str, Any] = {"latencies": [], "status": {}, "errors": {}}
    started_at = time.monotonic()
    stop_at = started_at + duration_s
    with httpx.Client(
        timeout=timeout_s,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=concurrency + 8),
        headers=headers,
    ) as client:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [
                pool.submit(_worker, client, urls[i % len(urls)], stop_at, lock, bucket)
                for i in range(concurrency)
            ]
            for fut in futures:
                fut.result()
    elapsed_s = max(1e-6, time.monotonic() - started_at)
    total = len(bucket["latencies"])
    server_errors = sum(n for code, n in bucket["status"].items() if code == 0 or code >= 500)
    error_rate = (server_errors * 100 / total) if total else 0.0
    latencies = bucket["latencies"]
    return {
        "concurrency": concurrency,
        "requests": total,
        "rps": round(total / elapsed_s, 2),
        "error_rate_pct": round(error_rate, 4),
        "latency_ms": {
            "p50": round(_percentile(latencies, 50), 2),
            "p95": round(_percentile(latencies, 95), 2),
            "p99": round(_percentile(latencies, 99), 2),
            "max": round(max(latencies), 2) if latencies else 0.0,
            "mean": round(statistics.fmean(latencies), 2) if latencies else 0.0,
        },
        "status_counts": {str(k): v for k, v in sorted(bucket["status"].items())},
        "transport_errors": bucket["errors"],
    }


def probe(args: argparse.Namespace) -> int:
    levels = [int(x) for x in args.levels.split(",") if x.strip()]
    if not levels or min(levels) < 1:
        print("--levels 必须是正整数列表，如 1,4,8,16", file=sys.stderr)
        return 2
    headers = {"User-Agent": "ywops-capacity-probe/1.0"}
    if args.token:
        headers["Authorization"] = f"Bearer {args.token}"

    result: dict[str, Any] = {
        "ts": _now(),
        "base_url": args.base_url,
        "paths": args.path,
        "duration_s": args.duration_s,
        "levels": [],
    }
    print(f"预热 {args.warmup_s}s …", flush=True)
    if args.warmup_s > 0:
        run_level(args.base_url, args.path, min(levels), args.warmup_s,
                  args.timeout_s, headers)

    for level in levels:
        print(f"并发 {level} × {args.duration_s}s …", flush=True)
        result["levels"].append(
            run_level(args.base_url, args.path, level, args.duration_s,
                      args.timeout_s, headers)
        )

    result["thresholds"] = {
        "max_error_rate_pct": args.max_error_rate_pct,
        "max_p95_ms": args.max_p95_ms,
    }
    result["passed"] = _judge(result)
    out = Path(args.json_out)
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    _print_table(result)
    print(f"\n结果已写入 {out}")
    return 0 if result["passed"] else 1


def _judge(result: dict[str, Any]) -> bool:
    th = result["thresholds"]
    return all(
        lv["error_rate_pct"] <= th["max_error_rate_pct"]
        and lv["latency_ms"]["p95"] <= th["max_p95_ms"]
        for lv in result["levels"]
    )


def _print_table(result: dict[str, Any]) -> None:
    print(f"\n{'并发':>6} {'请求数':>8} {'RPS':>9} {'错误率%':>8} "
          f"{'p50':>8} {'p95':>8} {'p99':>8} {'max':>8}")
    for lv in result["levels"]:
        lat = lv["latency_ms"]
        print(f"{lv['concurrency']:>6} {lv['requests']:>8} {lv['rps']:>9} "
              f"{lv['error_rate_pct']:>8} {lat['p50']:>8} {lat['p95']:>8} "
              f"{lat['p99']:>8} {lat['max']:>8}")
    print(f"判定：{'通过' if result['passed'] else '未通过'} "
          f"(错误率 <= {result['thresholds']['max_error_rate_pct']}%, "
          f"p95 <= {result['thresholds']['max_p95_ms']}ms)")


def report_only(path: Path) -> int:
    if not path.is_file():
        print(f"结果文件不存在：{path}", file=sys.stderr)
        return 2
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"结果文件不是合法 JSON：{exc}", file=sys.stderr)
        return 2
    if not result.get("levels"):
        print("结果文件没有 levels 数据。", file=sys.stderr)
        return 2
    result["passed"] = _judge(result)
    _print_table(result)
    return 0 if result["passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="峰值容量压测（M4-07）")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--path", action="append", default=None,
                        help="可重复；只读路径，默认 /healthz")
    parser.add_argument("--levels", default="1,4,8,16,32,64",
                        help="并发梯度，逗号分隔")
    parser.add_argument("--duration", dest="duration_s", type=float, default=10.0,
                        help="每档持续秒数")
    parser.add_argument("--warmup-s", type=float, default=2.0)
    parser.add_argument("--timeout-s", type=float, default=5.0)
    parser.add_argument("--token", default=None, help="可选 Bearer 令牌")
    parser.add_argument("--max-error-rate-pct", type=float, default=1.0)
    parser.add_argument("--max-p95-ms", type=float, default=800.0)
    parser.add_argument("--json-out", default="capacity.json")
    parser.add_argument("--report-only", metavar="FILE")
    args = parser.parse_args()
    if args.path is None:
        args.path = list(_READ_PATHS_DEFAULT)
    if args.report_only:
        return report_only(Path(args.report_only))
    return probe(args)


if __name__ == "__main__":
    raise SystemExit(main())
