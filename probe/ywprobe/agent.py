"""探针主循环：心跳、采集、实时上报、补传、时钟偏差处理（03 §10.2）。

状态机（断网缓冲语义）：
- 在线且时钟正常：实时 reports；全部确认（FIRST/DUPLICATE）即删缓冲行；
  缓冲非空时先按 seq 升序 backfill，全部确认后恢复实时。
- 断网/失败：写 SQLite 缓冲，下轮重试；dropped_count 随心跳上报。
- 时钟偏差超限（心跳下发 clock_skew_s 超阈值）：只写缓冲并在心跳中报告，
  不发实时 reports。

seq 语义：所有上报（实时与补传）共用本地持久化 seq；缓冲清空后不回绕，
平台按 `(probe_id, seq)` 去重，因此重传不会重复入库。
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from contextlib import suppress
from datetime import datetime, timezone

from .buffer import Buffer
from .client import ProbeClient
from .collector import ThresholdState, collect_snapshot, evaluate
from .config import Config

log = logging.getLogger("ywprobe")
BACKFILL_BATCH = 500  # 03 §10.2：批次 ≤500 条
SKEW_LIMIT_MS = 120_000  # 平台默认 clock_skew_s=120，注册响应会覆盖


def _positive_int(value: object, minimum: int = 5) -> int | None:
    """平台下发的周期值 → 正整数（非法/越界返回 None，保持本地配置）。"""
    try:
        val = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return val if val >= minimum else None


class ProbeAgent:
    def __init__(self, cfg: Config, db_path: str, credential_path: str,
                 config_path: str | None = None) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.client = ProbeClient(cfg.platform_base_url, cfg.ca_file, credential_path,
                                  probe_id=cfg.raw.get("probe_id"))
        self.buffer = Buffer(db_path, cfg.buffer_max_rows, cfg.buffer_max_bytes)
        self.states: dict[str, ThresholdState] = {}
        self.clock_skew_ms = 0
        self._clock_limit_ms = SKEW_LIMIT_MS
        self._heartbeat_ok = False
        self._stop = threading.Event()
        self.last_snapshot: dict | None = None
        with suppress(ValueError):  # 非主线程（测试/嵌入）无法安装信号处理器
            signal.signal(signal.SIGTERM, lambda *_: self._stop.set())

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ 心跳

    def _load_summary(self) -> dict:
        """心跳附带最近采集快照（M4-24：管理页据此展示服务器信息）。

        旧版平台只识别 cpu/mem/disk 三项；多出的字段由平台白名单筛选后落库。
        """
        snap = self.last_snapshot or {}
        keys = (
            "host", "environment", "cpu_percent", "mem_percent", "disk_percent",
            "disk_path", "disk_inode_percent", "load_1m", "net_sent_bytes",
            "net_recv_bytes", "net_err_total", "net_drop_total", "process_alive",
        )
        return {k: snap[k] for k in keys if snap.get(k) is not None}

    def heartbeat_once(self) -> None:
        """心跳：上报缓冲状态、累计丢弃数、时钟偏差与 last_seq（07 §2.5）。"""
        body = {
            "pending": self.buffer.pending_count(),
            "dropped_count": self.buffer.dropped_count,
            "clock_skew_reported_ms": int(self.clock_skew_ms),
            "seq": self.buffer.last_seq(),
            "load_summary": self._load_summary(),
        }
        self._heartbeat_ok = False
        data = self.client.heartbeat(body)
        server_time = datetime.fromisoformat(data["server_time"].replace("Z", "+00:00"))
        self.clock_skew_ms = round((server_time - datetime.now(timezone.utc)).total_seconds() * 1000)
        self._clock_limit_ms = int(data.get("clock_skew_s", SKEW_LIMIT_MS // 1000)) * 1000
        self._apply_remote_config(data.get("config"))
        self._heartbeat_ok = True

    # ------------------------------------------------------------------ 远程配置

    def _apply_remote_config(self, remote: dict | None) -> None:
        """心跳下发的采集/心跳周期热更新到内存（无需重启）。

        平台每次心跳都会重新下发当前周期，所以只改内存即可：即使探针重启，
        下一个心跳就会把周期再同步回来。不写 /etc/ywprobe/probe.yaml：
        systemd 单元启用 ProtectSystem=strict，/etc 对 ywprobe 用户只读，
        写盘必然 Permission denied（曾经每 30 秒刷一条告警）。
        """
        if not isinstance(remote, dict):
            return
        collect = _positive_int(remote.get("collect_interval_s"))
        heartbeat = _positive_int(remote.get("heartbeat_interval_s"))
        changed = False
        if collect is not None and collect != self.cfg.collect_interval_s:
            self.cfg.collect_interval_s = collect
            changed = True
        if heartbeat is not None and heartbeat != self.cfg.heartbeat_interval_s:
            self.cfg.heartbeat_interval_s = heartbeat
            changed = True
        if changed:
            log.info("远程配置生效：collect=%ss heartbeat=%ss",
                     self.cfg.collect_interval_s, self.cfg.heartbeat_interval_s)

    def _online(self) -> bool:
        """心跳成功且时钟偏差未超限才发实时上报（否则只写缓冲）。"""
        return self._heartbeat_ok and abs(self.clock_skew_ms) <= self._clock_limit_ms

    # ------------------------------------------------------------------ 采集

    def collect_once(self) -> list[dict]:
        """采集 → 本地阈值判断 → 上报（在线实时 / 离线缓冲）；返回本轮事件行。"""
        snap = collect_snapshot(self.cfg)
        self.last_snapshot = snap
        events = evaluate(snap, self.cfg, self.states)
        rows = self.rows_from_events(snap, events)
        self._emit(rows)
        return rows

    @staticmethod
    def rows_from_events(snap: dict, events: list[dict]) -> list[dict]:
        """阈值事件 → 上报行（payload 带标准告警所需 alert_type/host/labels）。"""
        environment = snap.get("environment")
        return [
            {
                "kind": e["kind"],
                "captured_at": snap["captured_at"],
                "payload": {
                    **e,
                    "host": snap.get("host"),
                    "alert_type": f"probe_{e['metric']}",
                    "environment": environment,
                    "labels": {"probe_metric": e["metric"], "host": snap.get("host")},
                },
            }
            for e in events
        ]

    # ------------------------------------------------------------------ 上报

    def _emit(self, rows: list[dict]) -> None:
        """实时上报或入缓冲（含补传优先逻辑，03 §10.2）。"""
        had_pending = self.buffer.pending_count() > 0
        for r in rows:  # 先落缓冲拿 seq，保证 seq 单调且断网不丢
            r["seq"] = self.buffer.append(r["kind"], r["captured_at"], r["payload"])
        if not self._online():
            return
        if had_pending:
            self._backfill_pending()
            return
        batch = self.buffer.take_ascending(BACKFILL_BATCH, 0)
        if batch is not None:
            self._push_live(batch.rows)

    def _backfill_pending(self) -> bool:
        """缓冲非空先补传；全部确认后恢复实时。PROBE-1004 同样删行并记日志。"""
        batch_no = 0
        while True:
            batch = self.buffer.take_ascending(BACKFILL_BATCH, batch_no)
            if batch is None:
                return True
            try:
                resp = self.client.backfill(batch.batch_no, batch.rows)
            except Exception as exc:  # noqa: BLE001 — 网络/服务端异常统一留缓冲
                log.warning("backfill batch=%s failed: %s", batch.batch_no, exc)
                return False
            if not self._acknowledge(batch.rows, resp):
                return False
            batch_no += 1

    def _push_live(self, rows: list[dict]) -> None:
        if not rows or not self._online():
            return
        try:
            resp = self.client.reports(
                [{"seq": r["seq"], "kind": r["kind"], "captured_at": r["captured_at"],
                  "payload": r["payload"]} for r in rows])
            self._acknowledge(rows, resp)
        except Exception as exc:  # noqa: BLE001 — 实时失败即留缓冲
            log.warning("live reports failed（已缓冲）: %s", exc)

    def _acknowledge(self, rows: list[dict], response: dict) -> bool:
        """按本批次的明确确认删本地行；缺失确认的行保留等待重传。"""
        verdicts = ProbeClient.verdicts(response)
        removed = []
        for row in rows:
            seq = row["seq"]
            verdict = verdicts.get(seq)
            if verdict in ("FIRST", "DUPLICATE", "CONFLICT"):
                removed.append(seq)
            if verdict == "CONFLICT":
                log.error("PROBE-1004 conflict at seq=%s（本地行已删除）", seq)
        self.buffer.delete_seqs(removed)
        return len(removed) == len(rows)

    # ------------------------------------------------------------------ 主循环

    def run_forever(self) -> None:
        next_heartbeat = next_collect = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_heartbeat:
                try:
                    self.heartbeat_once()
                except Exception as exc:  # noqa: BLE001 — 心跳失败不能终止服务
                    log.warning("heartbeat failed: %s", exc)
                next_heartbeat = time.monotonic() + max(self.cfg.heartbeat_interval_s, 1)
            if now >= next_collect:
                try:
                    self.collect_once()
                except Exception as exc:  # noqa: BLE001 — 单轮采集失败继续下一轮
                    log.exception("collect failed: %s", exc)
                next_collect = time.monotonic() + self.cfg.collect_interval_s
            self._stop.wait(max(0.0, min(next_heartbeat, next_collect) - time.monotonic()))
        self.buffer.close()
        self.client.close()
