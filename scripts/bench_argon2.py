"""Argon2id 登录哈希并发压测（M0-ID-06）。

使用 `identity.service._HASHER` 的同一组冻结参数（m=64MB, t=3, p=1）：
每轮执行一次 hash + 一次 verify，模拟一次登录校验的 CPU/内存成本；
多线程并发（argon2-cffi 在 C 层释放 GIL）统计 P50/P95/P99 与吞吐。

用法：
    python scripts/bench_argon2.py --workers 8 --total 320
输出末尾一行 `RESULT {json}` 便于登记到开发进度。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.core.modules.identity.service import _HASHER  # noqa: E402

PASSWORD = "bench-password-2026"


def _worker(rounds: int, samples: list[float]) -> None:
    local: list[float] = []
    for _ in range(rounds):
        started = time.perf_counter()
        digest = _HASHER.hash(PASSWORD)
        _HASHER.verify(digest, PASSWORD)
        local.append((time.perf_counter() - started) * 1000.0)
    samples.extend(local)


def _pct(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[index]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Argon2id 并发 P95 压测（M0-ID-06）")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--total", type=int, default=320, help="总操作数（hash+verify）")
    args = parser.parse_args(argv)

    workers = max(1, args.workers)
    per_worker = max(1, args.total // workers)
    samples: list[float] = []
    threads = [threading.Thread(target=_worker, args=(per_worker, samples))
               for _ in range(workers)]

    started = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.perf_counter() - started

    result = {
        "params": "argon2id m=65536KiB t=3 p=1",
        "workers": workers,
        "operations": len(samples),
        "elapsed_s": round(elapsed, 3),
        "throughput_ops_per_s": round(len(samples) / elapsed, 2),
        "p50_ms": round(statistics.median(samples), 1),
        "p95_ms": round(_pct(samples, 95), 1),
        "p99_ms": round(_pct(samples, 99), 1),
        "max_ms": round(max(samples), 1),
    }
    print(f"Argon2id 并发压测：workers={workers} ops={len(samples)} "
          f"P50={result['p50_ms']}ms P95={result['p95_ms']}ms "
          f"P99={result['p99_ms']}ms throughput={result['throughput_ops_per_s']}/s")
    print("RESULT " + json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
