"""sqlite3 断网缓冲（03 §10.2）。

表 outbox(seq PK, kind, captured_at, payload, created_at)；
seq 本地单调递增并持久化；超上限丢最旧并累计 dropped_count（随心跳上报）。
"""

from __future__ import annotations

import json
import pathlib
import sqlite3
from dataclasses import dataclass

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    seq INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


@dataclass
class BackfillBatch:
    seqs: list[int]
    rows: list[dict]
    batch_no: int


class Buffer:
    def __init__(self, db_path: str, max_rows: int = 10000, max_bytes: int = 500 * 1024 * 1024) -> None:
        self._path = pathlib.Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._max_rows, self._max_bytes = max_rows, max_bytes
        self._db = sqlite3.connect(str(self._path))
        self._db.executescript(_SCHEMA)
        self._db.commit()
        self.dropped_count = int(self._meta_get("dropped_count") or 0)

    def next_seq(self) -> int:
        """seq 以 meta.last_seq 持久化（P0-1 修复）：缓冲清空后不回绕，
        避免 (probe_id, seq) 与历史行冲突导致误判 DUPLICATE 丢数据。"""
        last = self._meta_get("last_seq")
        if last is None:  # 首次：以现存最大 seq 初始化（兼容旧缓冲）
            row = self._db.execute("SELECT COALESCE(MAX(seq),0) FROM outbox").fetchone()
            last = str(int(row[0]))
            self._meta_set("last_seq", last)
            self._db.commit()
        return int(last) + 1

    def append(self, kind: str, captured_at: str, payload: dict) -> int:
        """入缓冲（时钟偏差超限或网络失败时）；返回 seq。

        seq 推进与 INSERT 同一事务提交（sqlite 单连接 BEGIN IMMEDIATE 语义），
        崩溃恢复天然一致：要么都发生，要么都没发生。
        """
        seq = self.next_seq()
        self._db.execute("BEGIN IMMEDIATE")
        self._db.execute(
            "INSERT INTO outbox(seq,kind,captured_at,payload,created_at) VALUES(?,?,?,?,datetime('now'))",
            (seq, kind, captured_at, json.dumps(payload, ensure_ascii=False)),
        )
        self._meta_set("last_seq", str(seq))
        self._db.commit()
        self._trim()
        return seq

    def take_ascending(self, limit: int, batch_no: int) -> BackfillBatch | None:
        """按 seq 升序取一批补传数据（03 §10.2：批次 ≤500）。"""
        rows = self._db.execute(
            "SELECT seq,kind,captured_at,payload FROM outbox ORDER BY seq ASC LIMIT ?", (limit,)
        ).fetchall()
        if not rows:
            return None
        items = [{"seq": r[0], "kind": r[1], "captured_at": r[2], "payload": json.loads(r[3])} for r in rows]
        return BackfillBatch(seqs=[i["seq"] for i in items], rows=items, batch_no=batch_no)

    def delete_seqs(self, seqs: list[int]) -> None:
        """收到 FIRST/DUPLICATE 确认后删除本地行；PROBE-1004 同样删除并记日志。"""
        self._db.executemany("DELETE FROM outbox WHERE seq=?", [(s,) for s in seqs])
        self._db.commit()

    def pending_count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])

    def last_seq(self) -> int:
        """本地已分配的最大 seq（心跳上报，便于平台对账缺口）。"""
        last = self._meta_get("last_seq")
        if last is not None:
            return int(last)
        row = self._db.execute("SELECT COALESCE(MAX(seq),0) FROM outbox").fetchone()
        return int(row[0])

    def close(self) -> None:
        self._db.commit()
        self._db.close()

    # ── 内部 ──
    def _meta_get(self, key: str) -> str | None:
        try:
            row = self._db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
            return row[0] if row else None
        except sqlite3.OperationalError:
            return None

    def _meta_set(self, key: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value)
        )

    def _trim(self) -> None:
        """按上限裁剪：丢最旧，累计 dropped_count（随心跳上报）。"""
        excess = self.pending_count() - self._max_rows
        if excess > 0:
            victims = [r[0] for r in self._db.execute(
                "SELECT seq FROM outbox ORDER BY seq ASC LIMIT ?", (excess,))]
            self.delete_seqs(victims)
            self.dropped_count += excess
            self._meta_set("dropped_count", str(self.dropped_count))
        self._db.commit()
        try:
            if self._path.stat().st_size > self._max_bytes:
                excess = self.pending_count() // 10  # 超体积裁 10%
                victims = [r[0] for r in self._db.execute(
                    "SELECT seq FROM outbox ORDER BY seq ASC LIMIT ?", (excess,))]
                self.delete_seqs(victims)
                self.dropped_count += excess
                self._meta_set("dropped_count", str(self.dropped_count))
        except OSError:
            pass
