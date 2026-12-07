"""psutil 采集 + 本地阈值判断（03 §10.2）。

越线产生 ALERT，回落产生 RECOVERY；判断在探针本地完成，平台不参与阈值计算。
采集项：CPU、内存、磁盘使用率与 inode、网络收发与错误/丢包、进程存活；
可选按配置统计本地日志关键字。

阈值口径（`metrics` 配置）：
- `cpu_percent` / `mem_percent` / `disk_percent` / `disk_inode_percent`：
  `{warn_pct: N}`，`value >= N` 产生 ALERT，`value < N` 产生 RECOVERY（带迟滞状态）。
- `process`：`{名称: pid}`；pid 为 0/None 时按进程名匹配。`expect_alive` 默认 true，
  进程消失产生 ALERT，重新出现产生 RECOVERY。
- 网络为计数器采集项（`net_err_total` / `net_drop_total`），不参与百分比阈值，
  由平台侧按采集序列计算增量；避免探针自行定义速率口径。
"""

from __future__ import annotations

import datetime as _dt
import os
import socket
from dataclasses import dataclass

import psutil


def _utcnow() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _disk_path(cfg) -> str:
    """磁盘采集路径：配置优先；Windows 取系统盘，Linux 取 /。"""
    configured = (getattr(cfg, "raw", {}) or {}).get("disk_path")
    if configured:
        return str(configured)
    if os.name == "nt":
        return os.environ.get("SystemDrive", "C:") + "\\"
    return "/"


@dataclass
class ThresholdState:
    """一个指标的状态（简单迟滞：越线记 ALERT，回落记 RECOVERY）。"""

    key: str
    warned: bool = False


def collect_snapshot(cfg) -> dict:
    """一轮采集快照（captured_at 为 UTC，03 §10.2）。

    逐项容错：某台机器缺少网络计数/磁盘信息时，不让整份快照失败；
    缺失字段置 None，平台白名单会自动丢弃。
    """
    path = _disk_path(cfg)
    disk = None
    try:
        disk = psutil.disk_usage(path)
    except (OSError, RuntimeError):
        disk = None
    net = None
    try:
        net = psutil.net_io_counters()
    except (OSError, RuntimeError):
        net = None
    try:
        cpu_percent = psutil.cpu_percent(interval=None)
    except (OSError, RuntimeError):
        cpu_percent = None
    try:
        mem_percent = psutil.virtual_memory().percent
    except (OSError, RuntimeError):
        mem_percent = None
    return {
        "host": socket.gethostname(),
        "captured_at": _utcnow(),
        "environment": (getattr(cfg, "raw", {}) or {}).get("environment"),
        "cpu_percent": cpu_percent,
        "mem_percent": mem_percent,
        "disk_percent": disk.percent if disk is not None else None,
        "disk_path": path,
        "disk_inode_percent": _inode_usage(path),
        "net_sent_bytes": getattr(net, "bytes_sent", None) if net is not None else None,
        "net_recv_bytes": getattr(net, "bytes_recv", None) if net is not None else None,
        "net_err_total": (
            int(getattr(net, "errin", 0)) + int(getattr(net, "errout", 0))
            if net is not None else None
        ),
        "net_drop_total": (
            int(getattr(net, "dropin", 0)) + int(getattr(net, "dropout", 0))
            if net is not None else None
        ),
        "load_1m": _load_1m(),
        "process_alive": _process_alive_map(cfg),
        "log_keyword_hit": _match_keywords(getattr(cfg, "log_keywords", []) or []),
    }


def _process_alive_map(cfg) -> dict:
    """进程存活检查：单项失败就跳过该项，不能让整份快照失败。"""
    specs = (getattr(cfg, "metrics", {}) or {}).get("process", {})
    if not isinstance(specs, dict):
        return {}
    out: dict[str, bool] = {}
    for name, target in specs.items():
        try:
            out[str(name)] = _process_alive(target, str(name))
        except Exception:  # noqa: BLE001 —— 采集尽量不中断
            continue
    return out


def evaluate(snapshot: dict, cfg, states: dict[str, ThresholdState]) -> list[dict]:
    """按 cfg.metrics 阈值本地判断，返回 ALERT/RECOVERY 事件列表。"""
    events: list[dict] = []
    simple = {
        "cpu_percent": snapshot.get("cpu_percent"),
        "mem_percent": snapshot.get("mem_percent"),
        "disk_percent": snapshot.get("disk_percent"),
        "disk_inode_percent": snapshot.get("disk_inode_percent"),
    }
    metrics = getattr(cfg, "metrics", {}) or {}
    for key, value in simple.items():
        limit = (metrics.get(key) or {}).get("warn_pct")
        if limit is None or value is None:
            continue
        st = states.setdefault(key, ThresholdState(key=key))
        if value >= limit and not st.warned:
            st.warned = True
            events.append({"kind": "ALERT", "metric": key, "value": value, "limit": limit})
        elif value < limit and st.warned:
            st.warned = False
            events.append({"kind": "RECOVERY", "metric": key, "value": value, "limit": limit})

    for name, spec in (metrics.get("process") or {}).items():
        expect_alive = spec.get("expect_alive", True) if isinstance(spec, dict) else True
        if expect_alive is False:
            continue
        alive = (snapshot.get("process_alive") or {}).get(name)
        if alive is None:  # 本轮未采集到该进程（如配置变更）不判断
            continue
        key = f"process:{name}"
        st = states.setdefault(key, ThresholdState(key=key))
        if not alive and not st.warned:
            st.warned = True
            events.append({"kind": "ALERT", "metric": key, "value": 0, "limit": 1})
        elif alive and st.warned:
            st.warned = False
            events.append({"kind": "RECOVERY", "metric": key, "value": 1, "limit": 1})
    return events


def _load_1m() -> float | None:
    try:
        return round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        return None


def _inode_usage(path: str) -> float | None:
    """inode 使用率；Windows/部分文件系统无 statvfs 或不可得时返回 None。

    注意：`os.statvfs_result` 只有 f_files / f_ffree / f_favail，没有 f_freen。
    早期版本误用 f_freen，导致每轮采集都抛 AttributeError，心跳正常但永远没有快照。
    """
    statvfs = getattr(os, "statvfs", None)
    if statvfs is None:
        return None
    try:
        st = statvfs(path)
    except (OSError, ValueError):
        return None
    total = getattr(st, "f_files", 0)
    free = getattr(st, "f_ffree", None)
    if not total or free is None:
        return None
    return round(100.0 * (total - free) / total, 2)


def _process_alive(target, name: str) -> bool:
    """pid 优先（>0）；否则按进程名匹配（示例配置里的 0 表示按名称）。"""
    try:
        pid = int(target or 0)
    except (TypeError, ValueError):
        pid = 0
    if pid > 0:
        return psutil.pid_exists(pid)
    matched = False
    for proc in psutil.process_iter(["name"]):
        try:
            if proc.info.get("name") == name:
                matched = True
                break
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return matched


def _match_keywords(keywords: list[str]) -> dict[str, int]:
    if not keywords:
        return {}
    counts = {k: 0 for k in keywords}
    try:
        with open("/var/log/messages", "r", errors="ignore") as fh:
            tail = fh.readlines()[-2000:]
        for line in tail:
            for k in keywords:
                if k in line:
                    counts[k] += 1
    except OSError:
        return counts
    except Exception:  # noqa: BLE001 —— 日志格式异常不影响指标采集
        return counts
    return counts
