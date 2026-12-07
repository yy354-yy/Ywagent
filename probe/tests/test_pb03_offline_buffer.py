"""M0-PB-03：心跳/seq 上报、断网缓冲、按序补传与平台去重测试。

模拟断网 10 分钟（60 轮 × 10s）：每轮心跳失败、事件写 sqlite；
恢复后先按 seq 升序补传，全部确认后清空；应答丢失重传只判 DUPLICATE，
平台记录不缺不重。
"""

from __future__ import annotations

import pathlib
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from ywprobe.agent import ProbeAgent  # noqa: E402
from ywprobe.config import Config  # noqa: E402


class _Server:
    def __init__(self) -> None:
        self.offline = False
        self.skew = timedelta(0)
        self.rows: dict[int, tuple] = {}
        self.batches: list[list[int]] = []
        self.heartbeats: list[dict] = []

    def heartbeat(self, body: dict) -> dict:
        if self.offline:
            raise OSError("network down")
        self.heartbeats.append(dict(body))
        return {"server_time": (datetime.now(timezone.utc) + self.skew).isoformat(),
                "clock_skew_s": 120}

    def reports(self, items: list[dict]) -> dict:
        if self.offline:
            raise OSError("network down")
        return self._ingest(items)

    def backfill(self, batch_no: int, rows: list[dict]) -> dict:
        if self.offline:
            raise OSError("network down")
        self.batches.append([r["seq"] for r in rows])
        return self._ingest(rows)

    def _ingest(self, items: list[dict]) -> dict:
        results = []
        for item in items:
            seq = item["seq"]
            current = (item["kind"], item["captured_at"], item["payload"])
            existing = self.rows.get(seq)
            if existing is None:
                self.rows[seq] = current
                results.append({"seq": seq, "verdict": "FIRST"})
            else:
                results.append({"seq": seq,
                                "verdict": "DUPLICATE" if existing == current else "CONFLICT"})
        return {"results": results}

    def close(self) -> None:
        pass


def _agent(tmp_path):
    cfg = Config("https://testserver", None, collect_interval_s=10, heartbeat_interval_s=10)
    return ProbeAgent(cfg, str(tmp_path / "buffer.db"), str(tmp_path / "credential"))


def test_offline_ten_minutes_then_backfill_in_order_without_loss_or_dup(tmp_path):
    agent = _agent(tmp_path)
    server = _Server()
    agent.client = server
    try:
        server.offline = True
        for i in range(60):  # 10 分钟 / 10s
            try:
                agent.heartbeat_once()
            except OSError:
                pass
            agent._emit([{"kind": "METRIC", "captured_at": f"2026-12-02T00:{i:02d}:00Z",
                          "payload": {"i": i}}])
        assert agent.buffer.pending_count() == 60
        expected = list(range(1, 61))
        assert [r["seq"] for r in agent.buffer.take_ascending(500, 0).rows] == expected

        # 恢复：心跳成功 → 先补传（按 seq 升序）→ 清空
        server.offline = False
        agent.heartbeat_once()
        agent._emit([])
        assert agent.buffer.pending_count() == 0
        assert sorted(server.rows) == expected
        assert server.batches == [expected]

        # 应答丢失后重传同一批：全部 DUPLICATE，平台记录不增加
        resp = server.backfill(0, [{"seq": s, "kind": "METRIC",
                                    "captured_at": f"2026-12-02T00:{i:02d}:00Z",
                                    "payload": {"i": i}}
                                   for i, s in enumerate(expected)])
        assert {r["verdict"] for r in resp["results"]} == {"DUPLICATE"}
        assert sorted(server.rows) == expected
    finally:
        agent.buffer.close()


def test_heartbeat_reports_pending_dropped_seq_and_load_summary(tmp_path):
    agent = _agent(tmp_path)
    server = _Server()
    agent.client = server
    try:
        server.offline = True
        for i in range(3):
            agent._emit([{"kind": "METRIC", "captured_at": "2026-12-02T00:00:00Z",
                          "payload": {"i": i}}])
        server.offline = False
        agent.last_snapshot = {"cpu_percent": 11.0, "mem_percent": 22.0, "disk_percent": 33.0}
        agent.heartbeat_once()
        body = server.heartbeats[-1]
        assert body["pending"] == 3
        assert body["dropped_count"] == 0
        assert body["seq"] == 3
        assert body["clock_skew_reported_ms"] == 0
        assert body["load_summary"] == {"cpu_percent": 11.0, "mem_percent": 22.0,
                                        "disk_percent": 33.0}
    finally:
        agent.buffer.close()


def test_clock_skew_over_limit_buffers_without_live_reports(tmp_path):
    agent = _agent(tmp_path)
    server = _Server()
    agent.client = server
    try:
        server.skew = timedelta(seconds=300)  # 本地慢 5 分钟 → 偏差 300s > 120s
        agent.heartbeat_once()
        assert agent._online() is False
        agent._emit([{"kind": "ALERT", "captured_at": "2026-12-02T00:00:00Z",
                      "payload": {"metric": "cpu_percent"}}])
        assert agent.buffer.pending_count() == 1
        assert server.rows == {}

        # 校时后恢复：先补传再实时
        server.skew = timedelta(0)
        agent.heartbeat_once()
        assert agent._online() is True
        agent._emit([])
        assert agent.buffer.pending_count() == 0
        assert len(server.rows) == 1
    finally:
        agent.buffer.close()


def test_buffer_trim_reports_dropped_count(tmp_path):
    agent = _agent(tmp_path)
    agent.buffer._max_rows = 2  # noqa: SLF001 — 用例直接收紧上限模拟超限
    server = _Server()
    agent.client = server
    try:
        server.offline = True
        for i in range(5):
            agent._emit([{"kind": "METRIC", "captured_at": "2026-12-02T00:00:00Z",
                          "payload": {"i": i}}])
        assert agent.buffer.pending_count() == 2
        assert agent.buffer.dropped_count == 3
        server.offline = False
        agent.heartbeat_once()
        assert server.heartbeats[-1]["dropped_count"] == 3
        agent._emit([])
        assert agent.buffer.pending_count() == 0
    finally:
        agent.buffer.close()
