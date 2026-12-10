"""任务取消 / 失租收敛 / 文档入库路径 的回归用例（P0 现场缺陷修复）。

覆盖现场问题（文档入库一直执行中、点了取消失效、索引过期修不好）：
1. RUNNING 且租约已过期的 job 点取消 → 立即 CANCELED（不再等一个不存在的执行者）；
2. job.lease_recover 对 cancel_requested 的 job → CANCELED，而不是复活成 PENDING；
3. 已置 cancel_requested 的 PENDING/RETRYING 被 sweep 收敛，claim 也不再领取；
4. job.pending_rescan / retry_due 按 job.type 投递唤醒信号（过去固定发未注册的
   `job.execute`，兜底补投静默失效）；
5. document.process 领取时带 cancel_requested → 直接 CANCELED，不跑管道；
6. 执行期续租线程 `_LeaseKeeper` 能把 lease_until/heartbeat_at 往后推；
7. INDEX_STALE 且分段已被清空的版本，reprocess 走全量管道而不是必然失败的
   向量重建（有分段时仍走向量重建，保持 KN-1003 语义）。

连真金仓；测试数据前缀 TESTCAN / created_by=pytest-taskfix，用例后清理。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.core.engines.task.engine import (
    CANCELED,
    PENDING,
    RETRYING,
    RUNNING,
    TaskEngine,
)
from backend.core.engines.task.models import Job
from backend.core.workers.tasks.job_scans import rescan_pending, wake_retry_due
from backend.core.workers.tasks.lease_recover import recover_lost_leases
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OWNER = "pytest-taskfix"
_EXPIRED = utcnow().replace(year=2000)


# ---- 夹具 / 清理 ---------------------------------------------------------------
@pytest.fixture
def db(sessionmaker_):
    """受管 session：teardown 先回滚再关闭，避免 FOR UPDATE 锁遗留。"""
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception:  # noqa: BLE001
        pass
    s.close()


@pytest.fixture(autouse=True)
def _cleanup(kingbase_engine):
    yield
    stmts = [
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job "
        "WHERE public_id LIKE 'TESTCAN%' OR created_by = :o)",
        "DELETE FROM job WHERE public_id LIKE 'TESTCAN%' OR created_by = :o",
        "DELETE FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id "
        "FROM document_version WHERE created_by = :o)",
        "DELETE FROM chunk WHERE document_version_id IN "
        "(SELECT doc_version_id FROM document_version WHERE created_by = :o)",
        "DELETE FROM document_version WHERE created_by = :o",
        "DELETE FROM knowledge_document WHERE created_by = :o",
    ]
    for stmt in stmts:
        try:
            with kingbase_engine.begin() as conn:
                conn.execute(text(stmt), {"o": OWNER})
        except Exception:  # noqa: BLE001 — 清理不阻断后续用例
            pass


def _k() -> str:
    return f"TESTCAN{uuid.uuid4().hex[:16]}"


def _make_job(s, *, job_type: str = "unit.test", status: str = PENDING, queue: str | None = None,
              attempts: int = 0, max_attempts: int = 8, lease_until=None,
              cancel_requested: bool = False, execution_token: int | None = None,
              payload: dict | None = None) -> int:
    job = Job(
        public_id="TESTCAN" + new_public_id()[7:],  # public_id 上限 26 字符
        type=job_type,
        status=status,
        idempotency_key=_k(),
        queue=queue or _k(),
        max_attempts=max_attempts,
        attempts=attempts,
        cancel_requested=cancel_requested,
        execution_token=execution_token,
        lease_until=lease_until,
        payload_json=payload,
        created_by=OWNER,
        updated_by=OWNER,
    )
    s.add(job)
    s.commit()
    return job.job_id


def _get(s, job_id: int) -> dict:
    return dict(s.execute(
        text("SELECT * FROM job WHERE job_id = :jid"), {"jid": job_id}
    ).mappings().first())


def _set(s, job_id: int, **values) -> None:
    values.setdefault("updated_at", utcnow())
    sets = ", ".join(f"{k} = :{k}" for k in values)
    s.execute(text(f"UPDATE job SET {sets} WHERE job_id = :jid"),
              {**values, "jid": job_id})
    s.commit()


# ---- 1. 取消：RUNNING + 租约过期 → 立即终态 ------------------------------------
def test_request_cancel_running_with_expired_lease_is_terminal(db):
    """worker 已死（租约过期）时点取消，不应只留一个 cancel_requested 标志。"""
    jid = _make_job(db, status=RUNNING, attempts=1, execution_token=1,
                    lease_until=_EXPIRED)
    assert TaskEngine(db).request_cancel(jid, "manual_cancel", "pytest") == CANCELED
    db.commit()
    row = _get(db, jid)
    assert row["status"] == CANCELED
    assert row["lease_owner"] is None and row["lease_until"] is None
    assert row["idempotency_key"] is None


def test_request_cancel_running_with_live_lease_keeps_cooperative(db):
    """租约仍有效（worker 在跑）→ 保持协作式取消，不抢终态。"""
    jid = _make_job(db, status=RUNNING, attempts=1, execution_token=1)
    _set(db, jid, lease_until=utcnow().replace(year=2099))
    assert TaskEngine(db).request_cancel(jid, "manual_cancel", "pytest") == RUNNING
    db.commit()
    row = _get(db, jid)
    assert row["status"] == RUNNING and row["cancel_requested"] is True


# ---- 2. 失租回收：取消优先于复活 -----------------------------------------------
def test_lease_recover_cancels_instead_of_resurrect(db):
    expired = _EXPIRED
    j_canceled = _make_job(db, status=RUNNING, attempts=1, lease_until=expired,
                           cancel_requested=True)
    j_normal = _make_job(db, status=RUNNING, attempts=1, lease_until=expired)
    results = {r["job_id"]: r["to"] for r in recover_lost_leases(db)}
    assert results[j_canceled] == CANCELED
    assert results[j_normal] == PENDING
    assert _get(db, j_canceled)["status"] == CANCELED


# ---- 3. sweep + claim 不领取已取消的 pending ----------------------------------
def test_sweep_cancel_requested_and_claim_skips(db):
    queue = _k()
    jid = _make_job(db, status=PENDING, queue=queue, cancel_requested=True)
    engine = TaskEngine(db)
    assert jid in engine.sweep_cancel_requested()
    db.commit()
    assert _get(db, jid)["status"] == CANCELED
    assert engine.claim(queue, "pytest-worker") is None


def test_claim_adds_canceled_pending_back_no(db):
    """sweep 之后再扫一次应为空（幂等）。"""
    jid = _make_job(db, status=RETRYING, cancel_requested=True)
    _set(db, jid, next_retry_at=_EXPIRED)
    assert TaskEngine(db).sweep_cancel_requested() == [jid]
    db.commit()
    assert TaskEngine(db).sweep_cancel_requested() == []


# ---- 4. 兜底补投按 job.type 唤醒 ----------------------------------------------
def test_pending_rescan_wakes_by_job_type(db, monkeypatch):
    jid = _make_job(db, job_type="unit.test.wake", status=PENDING)
    _set(db, jid, updated_at=_EXPIRED)
    jid2 = _make_job(db, job_type="unit.test.retry", status=RETRYING)
    _set(db, jid2, next_retry_at=_EXPIRED)
    jid3 = _make_job(db, job_type="unit.test.canceled", status=PENDING,
                     cancel_requested=True)
    _set(db, jid3, updated_at=_EXPIRED)
    wakes: list[tuple] = []

    import backend.core.workers.tasks.job_scans as scans

    monkeypatch.setattr(scans, "_wake", lambda rows: wakes.extend(tuple(r) for r in rows))
    assert rescan_pending(db) >= 1
    assert wake_retry_due(db) >= 1
    db.commit()

    woken = {row[0]: row[2] for row in wakes}
    assert woken.get(jid) == "unit.test.wake"
    assert woken.get(jid2) == "unit.test.retry"
    assert jid3 not in woken, "已请求取消的任务不应再被补投"
    assert _get(db, jid3)["status"] == CANCELED


# ---- 5. document.process 领取即认取消 -----------------------------------------
def test_document_process_canceled_at_claim(sessionmaker_):
    from backend.core.workers.tasks.document import document_process

    s = sessionmaker_()
    try:
        jid = _make_job(s, job_type="document.process", status=PENDING,
                        cancel_requested=True, payload={"doc_version_id": 999999})
        assert document_process(jid) == "CANCELED"
        s.commit()
        assert _get(s, jid)["status"] == CANCELED
    finally:
        s.close()


# ---- 6. 执行期续租 ------------------------------------------------------------
def test_lease_keeper_extends_lease(db, sessionmaker_):
    from backend.core.workers.tasks.document import _LeaseKeeper

    jid = _make_job(db, status=RUNNING, attempts=1, execution_token=7)
    _set(db, jid, lease_until=utcnow().replace(year=2099))
    before = _get(db, jid)
    keeper = _LeaseKeeper(jid, 7)
    assert keeper.beat() is True
    db.commit()
    after = _get(db, jid)
    assert after["heartbeat_at"] is not None
    assert before["heartbeat_at"] is None or after["heartbeat_at"] > before["heartbeat_at"]

    # 令牌失配（任务已易主）→ 续租失败，不误续别人的租约
    assert _LeaseKeeper(jid, 999).beat() is False


# ---- 7. 知识库：索引过期 + 无分段 → 走全量管道 --------------------------------
def _make_version(s, *, status: str, with_chunk: bool) -> int:
    from backend.core.modules.knowledge.models import Chunk, DocumentVersion, KnowledgeDocument

    doc = KnowledgeDocument(
        public_id=new_public_id(), title=f"TESTCAN-{uuid.uuid4().hex[:8]}",
        doc_type="MD", source="UPLOAD", status="ACTIVE",
        created_by=OWNER, updated_by=OWNER)
    s.add(doc)
    s.flush()
    ver = DocumentVersion(
        public_id=new_public_id(), document_id=doc.doc_id, version=1,
        status=status, process_step=None, active_document_id=doc.doc_id,
        embedding_collection="embed_TESTCAN",
        created_by=OWNER, updated_by=OWNER)
    s.add(ver)
    s.flush()
    if with_chunk:
        s.add(Chunk(document_version_id=ver.doc_version_id, seq=1, content="分段内容",
                    vector_state="DONE", embedding_collection="embed_TESTCAN",
                    created_by=OWNER, updated_by=OWNER))
    s.commit()
    return int(ver.doc_version_id)


def test_reprocess_index_stale_without_chunks_runs_full_pipeline(sessionmaker_):
    """现场缺陷：改分段配置清空 chunk 后置 INDEX_STALE，重建索引必然 no_chunks。"""
    from backend.core.modules.knowledge.service import KnowledgeService

    s = sessionmaker_()
    try:
        vid = _make_version(s, status="INDEX_STALE", with_chunk=False)
        out = KnowledgeService().reprocess(s, _doc_id_of(s, vid), created_by=OWNER)
        assert out["action"] == "retry"
        s.commit()
        payload = s.execute(text(
            "SELECT payload_json FROM job WHERE business_key = :k"
        ), {"k": f"knowledge:{vid}"}).scalar_one()
        assert "mode" not in payload, "无分段时必须走全量管道，而不是向量重建"
    finally:
        s.close()


def test_reprocess_index_stale_with_chunks_still_vector_only(sessionmaker_):
    from backend.core.modules.knowledge.service import KnowledgeService

    s = sessionmaker_()
    try:
        vid = _make_version(s, status="INDEX_STALE", with_chunk=True)
        out = KnowledgeService().reprocess(s, _doc_id_of(s, vid), created_by=OWNER)
        assert out["action"] == "rebuild"
        s.commit()
        payload = s.execute(text(
            "SELECT payload_json FROM job WHERE business_key = :k"
        ), {"k": f"knowledge:{vid}"}).scalar_one()
        assert payload["mode"] == "vectors"
    finally:
        s.close()


def _doc_id_of(s, doc_version_id: int) -> int:
    return int(s.execute(text(
        "SELECT document_id FROM document_version WHERE doc_version_id = :v"
    ), {"v": doc_version_id}).scalar_one())
