"""M0-PB-02：采集项与本地阈值（ALERT/RECOVERY）测试。

覆盖：CPU/内存/磁盘（含 inode）/网络计数/进程存活采集；
百分比阈值越线与回落；进程消失与恢复；事件行转标准告警字段。
"""

from __future__ import annotations

import pathlib
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from ywprobe import collector  # noqa: E402
from ywprobe.agent import ProbeAgent  # noqa: E402
from ywprobe.collector import ThresholdState, collect_snapshot, evaluate  # noqa: E402
from ywprobe.config import Config  # noqa: E402


def _cfg(**metrics) -> SimpleNamespace:
    return SimpleNamespace(metrics=metrics, log_keywords=[], raw={})


def test_collect_snapshot_has_all_items(monkeypatch):
    monkeypatch.setattr(collector.psutil, "disk_usage", lambda p: SimpleNamespace(percent=42.0))
    monkeypatch.setattr(
        collector.psutil, "net_io_counters",
        lambda: SimpleNamespace(bytes_sent=1, bytes_recv=2, errin=3, errout=4,
                                dropin=5, dropout=6))
    monkeypatch.setattr(collector.psutil, "cpu_percent", lambda interval=None: 12.5)
    monkeypatch.setattr(collector.psutil, "virtual_memory",
                        lambda: SimpleNamespace(percent=34.0))
    monkeypatch.setattr(collector, "_process_alive", lambda target, name: name == "nginx")
    monkeypatch.setattr(collector, "_inode_usage", lambda p: 56.0)
    monkeypatch.setattr(collector.os, "getloadavg", lambda: (0.5, 0.4, 0.3), raising=False)

    snap = collect_snapshot(_cfg(process={"nginx": 0, "mysqld": 1234}))

    assert snap["captured_at"].endswith("Z")
    assert snap["cpu_percent"] == 12.5
    assert snap["mem_percent"] == 34.0
    assert snap["disk_percent"] == 42.0
    assert snap["disk_inode_percent"] == 56.0
    assert (snap["net_sent_bytes"], snap["net_recv_bytes"]) == (1, 2)
    assert snap["net_err_total"] == 7        # errin + errout
    assert snap["net_drop_total"] == 11      # dropin + dropout
    assert snap["process_alive"] == {"nginx": True, "mysqld": False}
    assert snap["load_1m"] == 0.5


def test_inode_and_load_tolerate_missing_platform_support(monkeypatch):
    monkeypatch.delattr(collector.os, "statvfs", raising=False)
    monkeypatch.delattr(collector.os, "getloadavg", raising=False)
    assert collector._inode_usage("/") is None
    assert collector._load_1m() is None


def test_inode_usage_matches_real_statvfs_fields(monkeypatch):
    """回归：真实 os.statvfs 只有 f_ffree，没有 f_freen。

    0.2.1 误用 f_freen，导致每轮采集抛 AttributeError，心跳正常但快照永远为空。
    """
    fake = SimpleNamespace(f_files=200, f_ffree=50, f_favail=40, f_bfree=1, f_bavail=1)
    monkeypatch.setattr(collector.os, "statvfs", lambda path: fake, raising=False)
    assert collector._inode_usage("/") == 75.0


def test_inode_usage_returns_none_on_unexpected_result(monkeypatch):
    monkeypatch.setattr(
        collector.os, "statvfs", lambda path: SimpleNamespace(f_files=10), raising=False)
    assert collector._inode_usage("/") is None


def test_percent_threshold_alert_then_recovery():
    cfg = _cfg(cpu_percent={"warn_pct": 80}, mem_percent={"warn_pct": 90})
    states: dict[str, ThresholdState] = {}
    alert = evaluate({"cpu_percent": 90, "mem_percent": 50, "disk_percent": None,
                      "disk_inode_percent": None}, cfg, states)
    assert alert == [{"kind": "ALERT", "metric": "cpu_percent", "value": 90, "limit": 80}]
    # 持续越线不重复发 ALERT
    assert evaluate({"cpu_percent": 95, "mem_percent": 50}, cfg, states) == []
    rec = evaluate({"cpu_percent": 50, "mem_percent": 50}, cfg, states)
    assert rec == [{"kind": "RECOVERY", "metric": "cpu_percent", "value": 50, "limit": 80}]


def test_process_alive_alert_and_recovery():
    cfg = _cfg(process={"nginx": 0, "kept": {"pid": 0, "expect_alive": False}})
    states: dict[str, ThresholdState] = {}
    down = evaluate({"process_alive": {"nginx": False, "kept": False}}, cfg, states)
    assert down == [{"kind": "ALERT", "metric": "process:nginx", "value": 0, "limit": 1}]
    up = evaluate({"process_alive": {"nginx": True, "kept": False}}, cfg, states)
    assert up == [{"kind": "RECOVERY", "metric": "process:nginx", "value": 1, "limit": 1}]


def test_process_alive_by_pid(monkeypatch):
    monkeypatch.setattr(collector.psutil, "pid_exists", lambda pid: pid == 4321)
    assert collector._process_alive(4321, "nginx") is True
    assert collector._process_alive("4321", "nginx") is True
    assert collector._process_alive(9999, "nginx") is False


def test_rows_from_events_carry_alert_fields():
    rows = ProbeAgent.rows_from_events(
        {"captured_at": "2026-12-02T00:00:00Z", "host": "node-1", "environment": "prod"},
        [{"kind": "ALERT", "metric": "cpu_percent", "value": 91, "limit": 80}],
    )
    assert rows[0]["kind"] == "ALERT"
    payload = rows[0]["payload"]
    assert payload["alert_type"] == "probe_cpu_percent"
    assert payload["environment"] == "prod"
    assert payload["labels"] == {"probe_metric": "cpu_percent", "host": "node-1"}


class _Server:
    """最小平台替身：只实现 reports/backfill/heartbeat，用于验证事件流。"""

    def __init__(self) -> None:
        self.rows: dict[int, tuple] = {}
        self.pending_seen: list[int] = []

    def heartbeat(self, body):
        self.pending_seen.append(body["pending"])
        return {"server_time": datetime.now(timezone.utc).isoformat(), "clock_skew_s": 120}

    def reports(self, items):
        return self._ingest(items)

    def backfill(self, batch_no, rows):
        return self._ingest(rows)

    def _ingest(self, items):
        results = []
        for item in items:
            seq = item["seq"]
            existing = self.rows.get(seq)
            current = (item["kind"], item["captured_at"], item["payload"])
            if existing is None:
                self.rows[seq] = current
                results.append({"seq": seq, "verdict": "FIRST"})
            else:
                results.append({"seq": seq,
                                "verdict": "DUPLICATE" if existing == current else "CONFLICT"})
        return {"results": results}

    def close(self) -> None:
        pass


def _agent(tmp_path) -> ProbeAgent:
    cfg = Config("https://testserver", None, metrics={"cpu_percent": {"warn_pct": 80}})
    return ProbeAgent(cfg, str(tmp_path / "buffer.db"), str(tmp_path / "credential"))


def test_alert_then_recovery_is_emitted_and_confirmed(tmp_path, monkeypatch):
    agent = _agent(tmp_path)
    server = _Server()
    agent.client = server
    try:
        agent.heartbeat_once()
        assert agent._online()

        # 越线：ALERT 实时上报后被确认删除
        monkeypatch.setattr("ywprobe.agent.collect_snapshot",
                            lambda cfg: {"captured_at": "2026-12-02T00:00:00Z", "host": "h1",
                                         "environment": "prod", "cpu_percent": 95,
                                         "mem_percent": 10, "disk_percent": 10,
                                         "disk_inode_percent": 10, "process_alive": {}})
        rows = agent.collect_once()
        assert [r["kind"] for r in rows] == ["ALERT"]
        assert agent.buffer.pending_count() == 0
        assert list(server.rows.values())[0][0] == "ALERT"

        # 回落：RECOVERY 消息同链路发出
        monkeypatch.setattr("ywprobe.agent.collect_snapshot",
                            lambda cfg: {"captured_at": "2026-12-02T00:01:00Z", "host": "h1",
                                         "environment": "prod", "cpu_percent": 20,
                                         "mem_percent": 10, "disk_percent": 10,
                                         "disk_inode_percent": 10, "process_alive": {}})
        rows = agent.collect_once()
        assert [r["kind"] for r in rows] == ["RECOVERY"]
        kinds = sorted(v[0] for v in server.rows.values())
        assert kinds == ["ALERT", "RECOVERY"]
    finally:
        agent.buffer.close()


def test_threshold_not_configured_is_silent(tmp_path):
    agent = ProbeAgent(Config("https://testserver", None), str(tmp_path / "b.db"),
                       str(tmp_path / "cred"))
    try:
        assert evaluate({"cpu_percent": 99, "process_alive": {"x": False}},
                        agent.cfg, agent.states) == []
    finally:
        agent.buffer.close()
