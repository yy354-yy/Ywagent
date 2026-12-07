"""M0-PB-02 压测脚本：制造 CPU 负载触发本地阈值告警，停止后验证恢复消息。

两种用法：
1. 真实压测（Linux/Windows 均可，multiprocessing 拉满 CPU）：

       python probe/tools/stress_cpu.py --seconds 60 --threshold 70

   先持续采样打印事件；负载停止后继续采样 N 秒，应看到 ALERT 后出现 RECOVERY。
   若本机核数多、负载不足，降低 --threshold 或增加 --workers。
2. 无负载的环境用模拟快照验证链路（CI/Windows 服务无权限时）：

       python probe/tools/stress_cpu.py --simulate

   依次喂入 95% → 20% 两轮快照，断言产生 ALERT 与 RECOVERY。
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from ywprobe.collector import ThresholdState, collect_snapshot, evaluate  # noqa: E402


class _Cfg:
    def __init__(self, threshold: int) -> None:
        self.metrics = {"cpu_percent": {"warn_pct": threshold}}
        self.log_keywords: list[str] = []
        self.raw: dict = {}


def _burn(deadline: float) -> None:  # pragma: no cover - 子进程负载
    value = 0
    while time.time() < deadline:
        value = (value * 1103515245 + 12345) % 2**31


def _simulate(threshold: int) -> int:
    cfg = _Cfg(threshold)
    states: dict[str, ThresholdState] = {}
    produced: list[dict] = []
    for cpu in (95, 20):
        events = evaluate({"cpu_percent": cpu, "mem_percent": None, "disk_percent": None,
                           "disk_inode_percent": None, "process_alive": {}}, cfg, states)
        for event in events:
            print(f"{event['kind']} {event['metric']}={event['value']} (limit {event['limit']})")
            produced.append(event)
    kinds = [e["kind"] for e in produced]
    if kinds != ["ALERT", "RECOVERY"]:
        print(f"FAIL: 期望 ALERT→RECOVERY，实际 {kinds}", file=sys.stderr)
        return 1
    print("OK: 模拟快照已产生 ALERT 与 RECOVERY")
    return 0


def _stress(args: argparse.Namespace) -> int:
    cfg = _Cfg(args.threshold)
    states: dict[str, ThresholdState] = {}
    load_until = time.time() + args.seconds
    procs = [mp.Process(target=_burn, args=(load_until,))
             for _ in range(max(args.workers, 1))]
    for p in procs:
        p.start()
    seen: list[str] = []
    stopped = False
    try:
        deadline = load_until + args.cooldown
        while time.time() < deadline:
            if not stopped and time.time() >= load_until:
                # 先停止负载再进入冷却采样，否则永远观察不到回落
                for p in procs:
                    p.join(timeout=max(args.interval * 2, 2))
                stopped = True
            snap = collect_snapshot(cfg)
            for event in evaluate(snap, cfg, states):
                stamp = time.strftime("%H:%M:%S")
                print(f"{stamp} {event['kind']} cpu={event['value']}% "
                      f"(limit {event['limit']}%)")
                seen.append(event["kind"])
            time.sleep(args.interval)
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
    if "ALERT" not in seen:
        print("FAIL: 压测期间未触发 ALERT（可降低 --threshold 或增加 --workers）",
              file=sys.stderr)
        return 1
    if "RECOVERY" not in seen:
        print("WARN: 已触发 ALERT，但冷却期未观察到 RECOVERY（可加长 --cooldown）",
              file=sys.stderr)
        return 1
    print("OK: 已观察 ALERT → RECOVERY")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="探针 CPU 阈值压测（M0-PB-02）")
    parser.add_argument("--seconds", type=int, default=60, help="负载持续秒数")
    parser.add_argument("--cooldown", type=int, default=30, help="停止负载后采样秒数")
    parser.add_argument("--interval", type=float, default=2.0, help="采样间隔秒数")
    parser.add_argument("--threshold", type=int, default=70, help="CPU 告警阈值（百分比）")
    parser.add_argument("--workers", type=int, default=0, help="负载进程数，0=CPU 核数")
    parser.add_argument("--simulate", action="store_true", help="用模拟快照验证 ALERT/RECOVERY")
    args = parser.parse_args(argv)
    args.workers = args.workers or (mp.cpu_count() or 1)
    return _simulate(args.threshold) if args.simulate else _stress(args)


if __name__ == "__main__":
    raise SystemExit(main())
