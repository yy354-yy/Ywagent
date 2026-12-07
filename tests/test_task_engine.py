"""M0-TK 任务引擎集成测试（连真金仓；测试数据前缀 TESTTK/TESTOBX，用例后清理）。

覆盖：领取原子性、guarded_write 旧令牌拒绝、状态机全边 + 非法迁移、
outbox 同键只投递一次、lease_recover 三分支。

所有主 session 经 db fixture 统一回滚/关闭（避免失败时 traceback 持有
连接遗留 FOR UPDATE 锁，阻塞清理）。
"""

from __future__ import annotations

import threading
import uuid

import pytest

from backend.core.engines.task.engine import (
    CANCELED,
    FAILED,
    PENDING,
    RETRYING,
    RUNNING,
    SUCCEEDED,
    UNKNOWN,
    TaskEngine,
    TaskStateError,
)
from backend.core.engines.task.models import Job
from backend.core.engines.task.outbox import (
    DeliveryOutcome,
    OutboxEngine,
    register_port,
)
from backend.core.workers.tasks.lease_recover import recover_lost_leases
from backend.core.workers.tasks.job_scans import rescan_pending, wake_retry_due
from backend.core.workers.tasks.outbox_tasks import dispatch_scan, sent_timeout_scan
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from sqlalchemy import text


@pytest.fixture
def db(sessionmaker_):
    """每用例一个受管 session：teardown 先回滚再关闭，杜绝锁遗留。"""
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception:  # noqa: BLE001
        pass
    s.close()


_EXPIRED = utcnow().replace(year=2000)


def _k() -> str:
    return f"TESTTK{uuid.uuid4().hex[:16]}"


def _make_job(s, *, status="PENDING", queue=None, side_effect=None,
              attempts=0, max_attempts=8, lease_until=None, cancel_requested=False,
              execution_token=None) -> int:
    job = Job(
        public_id="TESTTK" + new_public_id()[6:],
        type="unit.test",
        status=status,
        idempotency_key=_k(),
        queue=queue or _k(),
        max_attempts=max_attempts,
        attempts=attempts,
        cancel_requested=cancel_requested,
        execution_token=execution_token,
        lease_until=lease_until,
        side_effect_started_at=side_effect,
    )
    s.add(job)
    s.commit()
    return job.job_id


def _set(s, job_id: int, **values) -> None:
    values.setdefault("updated_at", utcnow())
    sets = ", ".join(f"{k} = :{k}" for k in values)
    s.execute(
        text(f"UPDATE job SET {sets} WHERE job_id = :jid"),
        {**values, "jid": job_id},
    )
    s.commit()


def _get(s, job_id: int) -> dict:
    return dict(s.execute(
        text("SELECT * FROM job WHERE job_id = :jid"), {"jid": job_id}
    ).mappings().first())


def _lease_future(s, job_id: int, seconds: int = 120) -> None:
    s.execute(
        text("UPDATE job SET lease_until = now() + make_interval(secs => :s) WHERE job_id = :j"),
        {"s": seconds, "j": job_id},
    )
    s.commit()


# ---------------------------------------------------------------------------
# 领取原子性
# ---------------------------------------------------------------------------

def test_claim_atomic_two_threads(db, sessionmaker_):
    queue = _k()
    jid = _make_job(db, queue=queue)

    results: list = []
    lock = threading.Lock()

    def _worker():
        s = sessionmaker_()
        engine = TaskEngine(s)
        try:
            claimed = engine.claim(queue, f"w-{threading.get_ident()}")
            s.commit()
            with lock:
                results.append(claimed.job_id if claimed else None)
        finally:
            try:
                s.rollback()
            except Exception:  # noqa: BLE001
                pass
            s.close()

    threads = [threading.Thread(target=_worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(results, key=lambda v: (v is not None, v or 0)) == [None, jid]
    row = _get(db, jid)
    assert row["status"] == RUNNING
    assert row["attempts"] == 1
    assert (row["execution_token"] or 0) == 1


# ---------------------------------------------------------------------------
# submit 幂等 + 提交后投递钩子
# ---------------------------------------------------------------------------

def test_submit_idempotent_and_after_commit(db, monkeypatch):
    engine = TaskEngine(db)
    key = _k()
    sent: list[tuple] = []
    monkeypatch.setattr(
        "backend.core.engines.task.engine._wake_celery",
        lambda task_type, job_id, queue: sent.append((task_type, job_id, queue)),
    )
    jid1 = engine.submit("unit.test", "bk", {"a": 1}, key, queue="q.task")
    db.commit()
    jid2 = engine.submit("unit.test", "bk", {"a": 1}, key, queue="q.task")
    db.commit()
    assert jid1 == jid2
    engine.fire_post_commit(db)
    assert len(sent) == 1 and sent[0][1] == jid1

    # 终态后同键可重新提交（激活键已随终态置 NULL）
    _set(db, jid1, status=FAILED, idempotency_key=None)
    jid3 = TaskEngine(db).submit("unit.test", "bk", {"a": 2}, key, queue="q.task")
    db.commit()
    assert jid3 != jid1


def test_submit_requeue_resets_retrying_job(db, monkeypatch):
    """用户点「重试」时 job 仍停在 RETRYING：requeue 必须清退避/租约并重新投递。"""
    from datetime import timedelta

    engine = TaskEngine(db)
    key = _k()
    sent: list[tuple] = []
    monkeypatch.setattr(
        "backend.core.engines.task.engine._wake_celery",
        lambda task_type, job_id, queue: sent.append((task_type, job_id, queue)),
    )
    jid = engine.submit("unit.test", "bk-requeue", {"a": 1}, key, queue="q.task")
    db.commit()
    engine.fire_post_commit(db)
    _set(db, jid, status=RETRYING,
         next_retry_at=utcnow() + timedelta(hours=1),
         lease_owner="dead-worker",
         lease_until=utcnow() + timedelta(hours=1))

    same = TaskEngine(db).submit("unit.test", "bk-requeue", {"a": 1}, key,
                                 queue="q.task", requeue=True)
    db.commit()
    assert same == jid, "同键重提应复用原 job"
    row = _get(db, jid)
    assert row["status"] == PENDING
    assert row["next_retry_at"] is None
    assert row["lease_owner"] is None and row["lease_until"] is None

    TaskEngine.fire_post_commit(db)
    assert sent and sent[-1][1] == jid, "requeue 后必须重新投递"


def test_submit_requeue_does_not_touch_running_job(db, monkeypatch):
    """RUNNING 说明 worker 正在执行，requeue 不得抢走（避免双跑）。"""
    engine = TaskEngine(db)
    key = _k()
    monkeypatch.setattr(
        "backend.core.engines.task.engine._wake_celery",
        lambda task_type, job_id, queue: None,
    )
    jid = engine.submit("unit.test", "bk-run", {"a": 1}, key, queue="q.task")
    db.commit()
    _set(db, jid, status=RUNNING, execution_token=1, lease_owner="w1")
    same = TaskEngine(db).submit("unit.test", "bk-run", {"a": 1}, key,
                                 queue="q.task", requeue=True)
    db.commit()
    assert same == jid
    assert _get(db, jid)["status"] == RUNNING


# ---------------------------------------------------------------------------
# heartbeat / guarded_write
# ---------------------------------------------------------------------------

def test_heartbeat_token_mismatch(db):
    jid = _make_job(db, status=RUNNING, execution_token=7)
    _lease_future(db, jid)
    engine = TaskEngine(db)
    assert engine.heartbeat(jid, 7) is True
    assert engine.heartbeat(jid, 6) is False  # 旧令牌拒绝
    _set(db, jid, status=RETRYING)
    assert engine.heartbeat(jid, 7) is False  # 非 RUNNING 拒绝


def test_guarded_write_rejects_stale_token(db):
    jid = _make_job(db, status=RUNNING, execution_token=1)
    _lease_future(db, jid)
    engine = TaskEngine(db)
    writes = {"n": 0}

    def _fn(sess):
        writes["n"] += 1
        return "ok"

    assert engine.guarded_write(db, jid, 1, _fn) == "ok"
    assert writes["n"] == 1

    # 再领取后旧 token 拒绝（TASK-1001，fn 不执行）
    _set(db, jid, status=RUNNING, execution_token=2)
    _lease_future(db, jid)
    with pytest.raises(TaskStateError) as ei:
        engine.guarded_write(db, jid, 1, _fn)
    assert ei.value.code == "TASK-1001"
    assert writes["n"] == 1

    # 租约过期拒绝（TASK-1002）
    _set(db, jid, execution_token=3)
    _lease_future(db, jid, seconds=-120)
    with pytest.raises(TaskStateError) as ei2:
        engine.guarded_write(db, jid, 3, _fn)
    assert ei2.value.code == "TASK-1002"
    assert writes["n"] == 1


# ---------------------------------------------------------------------------
# 状态机全边 + 非法迁移
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "setup,to,params,expect",
    [
        # PENDING→RUNNING / RETRYING→RUNNING（claim 内 CAS；迁移表登记同样可达）
        ({"status": PENDING}, RUNNING, {}, RUNNING),
        ({"status": RETRYING}, RUNNING, {}, RUNNING),
        # RUNNING→RETRYING（可重试且有预算）
        ({"status": RUNNING, "execution_token": 5}, RETRYING,
         {"execution_token": 5}, RETRYING),
        # RUNNING→FAILED（不可重试）
        ({"status": RUNNING, "execution_token": 5}, FAILED,
         {"retryable": False, "error_summary": "boom"}, FAILED),
        # RUNNING→FAILED（预算耗尽，lease_recover 分支）
        ({"status": RUNNING, "attempts": 8}, FAILED,
         {"retryable": True}, FAILED),
        # RUNNING→PENDING（失租、无副作用、有预算）
        ({"status": RUNNING, "attempts": 1, "lease_until": _EXPIRED}, PENDING, {}, PENDING),
        # RUNNING→UNKNOWN（失租、已开始外部写）
        ({"status": RUNNING, "attempts": 1, "lease_until": _EXPIRED,
          "side_effect_started_at": _EXPIRED}, UNKNOWN, {}, UNKNOWN),
        # RUNNING→CANCELED（协作式取消）
        ({"status": RUNNING, "cancel_requested": True}, CANCELED, {}, CANCELED),
        ({"status": PENDING}, CANCELED, {}, CANCELED),
        ({"status": RETRYING}, CANCELED, {}, CANCELED),
    ],
)
def test_transition_edges(db, setup, to, params, expect):
    jid = _make_job(db)
    _set(db, jid, **setup)
    TaskEngine(db).transition(jid, to, params=params)
    db.commit()
    assert _get(db, jid)["status"] == expect


def test_transition_unknown_reconcile(db):
    jid = _make_job(db, status=UNKNOWN)
    eng = TaskEngine(db)
    rev = _get(db, jid)["revision"]
    # basis 为空 → 守卫拒绝
    with pytest.raises(TaskStateError) as ei:
        eng.transition(jid, SUCCEEDED, params={"expected_revision": rev, "basis": ""})
    assert ei.value.code == "TASK-1410"
    assert eng.reconcile_unknown(jid, rev, "CONFIRMED", "对端已受理", "EXT-1") == SUCCEEDED
    db.commit()
    row = _get(db, jid)
    assert row["reconciliation_result"] == "CONFIRMED"
    assert row["idempotency_key"] is None

    # 第二个 UNKNOWN job：对账 ABANDONED
    jid2 = _make_job(db, status=UNKNOWN)
    rev2 = _get(db, jid2)["revision"]
    assert TaskEngine(db).reconcile_unknown(jid2, rev2, "ABANDONED", "放弃") == FAILED
    db.commit()


def test_transition_illegal(db):
    jid = _make_job(db, status=PENDING)
    eng = TaskEngine(db)
    with pytest.raises(TaskStateError) as ei:
        eng.transition(jid, SUCCEEDED)  # PENDING→SUCCEEDED 非法
    assert ei.value.code == "TASK-1409"
    with pytest.raises(TaskStateError) as ei2:
        eng.transition(jid, UNKNOWN)  # PENDING→UNKNOWN 非法
    assert ei2.value.code == "TASK-1409"
    # 终态无出边
    jid2 = _make_job(db, status=SUCCEEDED)
    with pytest.raises(TaskStateError):
        eng.transition(jid2, RUNNING)


def test_transition_guard_fail(db):
    # 失租但有副作用 → 不允许转 PENDING
    jid = _make_job(db, status=RUNNING, side_effect=utcnow(), attempts=1,
                    lease_until=_EXPIRED)
    with pytest.raises(TaskStateError) as ei:
        TaskEngine(db).transition(jid, PENDING)
    assert ei.value.code == "TASK-1410"
    # 并发冲突（revision 被他人推进）→ TASK-1410
    jid2 = _make_job(db, status=RUNNING, attempts=1)
    eng = TaskEngine(db)
    _set(db, jid2, revision=99)
    with pytest.raises(TaskStateError) as ei2:
        eng.transition(jid2, PENDING)
    assert ei2.value.code == "TASK-1410"


def test_fail_retry_backoff(db):
    jid = _make_job(db, status=RUNNING, execution_token=2, attempts=1)
    assert TaskEngine(db).fail(jid, 2, "transient", retryable=True) == RETRYING
    db.commit()
    row = _get(db, jid)
    assert row["next_retry_at"] is not None
    # 预算耗尽 → FAILED
    jid2 = _make_job(db, status=RUNNING, execution_token=3, attempts=8, max_attempts=8)
    assert TaskEngine(db).fail(jid2, 3, "boom", retryable=True) == FAILED
    db.commit()


# ---------------------------------------------------------------------------
# lease_recover 三分支
# ---------------------------------------------------------------------------

def test_lease_recover_three_branches(db):
    expired = utcnow().replace(year=2000)
    j_pending = _make_job(db, status=RUNNING, attempts=1, lease_until=expired)
    j_unknown = _make_job(db, status=RUNNING, attempts=1, lease_until=expired,
                          side_effect=utcnow())
    j_failed = _make_job(db, status=RUNNING, attempts=8, max_attempts=8, lease_until=expired)
    results = {r["job_id"]: r["to"] for r in recover_lost_leases(db)}
    assert results[j_pending] == PENDING
    assert results[j_unknown] == UNKNOWN
    assert results[j_failed] == FAILED
    assert _get(db, j_pending)["lease_owner"] is None


# ---------------------------------------------------------------------------
# pending_rescan / retry_due
# ---------------------------------------------------------------------------

def test_pending_rescan_and_retry_due(db, monkeypatch):
    jid = _make_job(db, status=PENDING)
    _set(db, jid, updated_at=_EXPIRED)
    jid2 = _make_job(db, status=RETRYING)
    _set(db, jid2, next_retry_at=_EXPIRED)
    wakes: list[tuple] = []

    import backend.core.workers.tasks.job_scans as scans

    monkeypatch.setattr(scans, "_wake", lambda rows: wakes.extend(rows))
    assert rescan_pending(db) >= 1
    assert wake_retry_due(db) >= 1
    assert any(r[0] == jid for r in wakes)
    assert any(r[0] == jid2 for r in wakes)


# ---------------------------------------------------------------------------
# outbox：同键只投递一次 + 重试/对账 + 扫描
# ---------------------------------------------------------------------------

def test_outbox_same_key_delivered_once(db):
    calls: list[str] = []

    class CountingPort:
        def deliver(self, purpose, destination, operation_key, payload):
            calls.append(operation_key)
            return DeliveryOutcome(status="CONFIRMED", external_ref=f"ext-{operation_key}")

    register_port("TICKET", CountingPort())
    eng = OutboxEngine(db)
    key = f"TESTTK{uuid.uuid4().hex[:12]}"
    oid1 = eng.enqueue("TICKET", key, "builtin-target", {"v": 1})
    db.commit()
    oid2 = eng.enqueue("TICKET", key, "builtin-target", {"v": 1})  # 同键空操作
    db.commit()
    assert oid2 is None

    assert eng.dispatch(oid1) == "CONFIRMED"
    assert eng.dispatch(oid1) == "NOT_CLAIMED"  # 已终态不重复外呼
    assert calls == [key]

    row = _get_outbox(db, oid1)
    assert row["status"] == "CONFIRMED" and row["confirmed_at"] is not None
    assert row["external_ref"].startswith("ext-")


def _get_outbox(s, oid: int) -> dict:
    return dict(s.execute(text("SELECT * FROM outbox WHERE outbox_id=:o"),
                          {"o": oid}).mappings().first())


def test_outbox_retry_budget_and_unknown(db):
    eng = OutboxEngine(db)
    key1 = f"TESTTK{uuid.uuid4().hex[:12]}"

    class FailPort:
        def deliver(self, purpose, destination, operation_key, payload):
            return DeliveryOutcome(status="RETRYABLE", error="down")

    register_port("NOTIFY", FailPort())
    oid = eng.enqueue("NOTIFY", key1, "notify-ch", {})
    db.commit()
    assert eng.dispatch(oid) == "PENDING"  # 有预算回 PENDING
    db.execute(text("UPDATE outbox SET attempts=:a, next_attempt_at=NULL WHERE outbox_id=:o"),
               {"a": 8, "o": oid})
    db.commit()
    assert eng.dispatch(oid) == "FAILED"  # 预算耗尽

    # 结果不明 → NEED_RECONCILIATION → 人工 RETRY 回 PENDING 同键
    key2 = f"TESTTK{uuid.uuid4().hex[:12]}"

    class UnknownPort:
        def deliver(self, purpose, destination, operation_key, payload):
            return DeliveryOutcome(status="UNKNOWN", error="timeout")

    register_port("VECTOR_PURGE", UnknownPort())
    oid2 = eng.enqueue("VECTOR_PURGE", key2, "vec", {"doc": 1})
    db.commit()
    assert eng.dispatch(oid2) == "NEED_RECONCILIATION"
    rev = _get_outbox(db, oid2)["revision"]
    assert eng.reconcile(oid2, rev, "RETRY", "对端未受理") == "PENDING"
    row = _get_outbox(db, oid2)
    assert row["status"] == "PENDING" and row["operation_key"] == key2


def test_outbox_sent_timeout_scan(db):
    eng = OutboxEngine(db)
    key = f"TESTTK{uuid.uuid4().hex[:12]}"

    class SentPort:
        def deliver(self, purpose, destination, operation_key, payload):
            return DeliveryOutcome(status="SENT", external_ref="async-1")

    register_port("TICKET", SentPort())
    oid = eng.enqueue("TICKET", key, "t", {})
    db.commit()
    assert eng.dispatch(oid) == "SENT"
    db.execute(
        text("UPDATE outbox SET sent_timeout_at = now() - interval '1 second' WHERE outbox_id=:o"),
        {"o": oid},
    )
    db.commit()
    assert sent_timeout_scan(db) >= 1
    row = _get_outbox(db, oid)
    assert row["status"] == "NEED_RECONCILIATION" and row["last_error"] == "sent_timeout"


def test_outbox_dispatch_scan_lost_lease(db):
    eng = OutboxEngine(db)
    key = f"TESTTK{uuid.uuid4().hex[:12]}"
    oid = eng.enqueue("NOTIFY", key, "n", {})
    db.commit()
    # 手动进入 DISPATCHING 且失租
    db.execute(
        text("UPDATE outbox SET status='DISPATCHING', lease_until=now()-interval '1 second' "
             "WHERE outbox_id=:o"),
        {"o": oid},
    )
    db.commit()
    result = dispatch_scan(db)
    assert result["reconciled"] >= 1
    assert _get_outbox(db, oid)["status"] == "NEED_RECONCILIATION"
