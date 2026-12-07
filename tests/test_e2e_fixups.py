"""E2E 业务流修复回归（TESTFX / pytest-e2efx）。

覆盖本轮真实缺陷修复：
1. 上传表单 knowledge_set_ids 兼容 "1,2" 与 JSON 数组 "[1,2]"；
2. 知识集创建者自动获得 USER×KNOWLEDGE_SET 的 DATA 授权（幂等）；
3. delivery.rescan 滞留待办补投（有滞留才唤醒 episode.merge）；
4. 登录 JWT claims 带 username（rules 域 created_by 依赖它）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OWNER_UID = 999001  # 假用户（resource_grant.subject_id 无外键），避免污染真实账号
OP = "pytest-e2efx"


# ---- 1. upload 表单参数解析 ------------------------------------------------

def test_parse_ks_ids_accepts_csv_and_json_array() -> None:
    from backend.core.api.v1.knowledge import _parse_ks_ids

    assert _parse_ks_ids("12,13") == [12, 13]
    assert _parse_ks_ids("[12, 13]") == [12, 13]
    assert _parse_ks_ids(" [12] ") == [12]
    assert _parse_ks_ids("[]") == []
    assert _parse_ks_ids("12, x") == [12]
    assert _parse_ks_ids('[1, "x", 2]') == [1, 2]
    assert _parse_ks_ids("") == []
    assert _parse_ks_ids("   ") == []


# ---- 2. 知识集创建者自动授权 ----------------------------------------------

def _grant_count(engine, ks_id: int) -> int:  # noqa: ANN001
    with engine.connect() as conn:
        return int(conn.execute(text(
            "SELECT count(*) FROM public.resource_grant "
            "WHERE subject_type = 'USER' AND subject_id = :u "
            "AND resource_type = 'KNOWLEDGE_SET' AND resource_id = :k "
            "AND grant_dim = 'DATA' AND status = 'ACTIVE'"
        ), {"u": OWNER_UID, "k": ks_id}).scalar() or 0)


def test_create_knowledge_set_grants_owner(kingbase_engine, sessionmaker_) -> None:  # noqa: ANN001
    from backend.core.modules.knowledge.service import KnowledgeService

    svc = KnowledgeService()
    session = sessionmaker_()
    try:
        view = svc.create_knowledge_set(
            session, name="TESTFX-创建者授权", created_by=OP, owner_user_id=OWNER_UID)
        ks_id = int(view["ks_id"])
        session.commit()
    finally:
        session.close()

    assert _grant_count(kingbase_engine, ks_id) == 1

    # 幂等：重复授权不产生第二条 ACTIVE 授权
    session2 = sessionmaker_()
    try:
        svc._grant_owner(session2, OWNER_UID, ks_id, created_by=OP)
        session2.commit()
    finally:
        session2.close()
    assert _grant_count(kingbase_engine, ks_id) == 1


# ---- 3. delivery.rescan 补投 ----------------------------------------------

class _FakeResult:
    def __init__(self, n: int) -> None:
        self._n = n

    def scalar(self) -> int:
        return self._n


class _FakeSession:
    def __init__(self, n: int) -> None:
        self.n = n
        self.params: dict | None = None

    def execute(self, stmt, params=None):  # noqa: ANN001, ANN201
        self.params = params
        return _FakeResult(self.n)


def test_delivery_rescan_wakes_episode_merge(monkeypatch) -> None:  # noqa: ANN001
    import backend.core.workers.tasks.alerts as alerts
    import backend.shared.persistence.base as base

    woke: list[bool] = []
    fake = _FakeSession(2)
    monkeypatch.setattr(alerts, "_wake_episode_merge", lambda: woke.append(True))
    monkeypatch.setattr(base, "transactional", lambda *a, **k: (lambda fn: fn))
    monkeypatch.setattr(base, "current_session", lambda: fake)

    assert alerts.delivery_rescan.run(stale_s=45) == 2
    assert woke == [True]
    assert fake.params == {"s": 45}


def test_delivery_rescan_silent_when_no_backlog(monkeypatch) -> None:  # noqa: ANN001
    import backend.core.workers.tasks.alerts as alerts
    import backend.shared.persistence.base as base

    woke: list[bool] = []
    fake = _FakeSession(0)
    monkeypatch.setattr(alerts, "_wake_episode_merge", lambda: woke.append(True))
    monkeypatch.setattr(base, "transactional", lambda *a, **k: (lambda fn: fn))
    monkeypatch.setattr(base, "current_session", lambda: fake)

    assert alerts.delivery_rescan.run() == 0
    assert woke == []


# ---- 4. JWT claims 携带 username ------------------------------------------

def test_issue_token_includes_username(monkeypatch) -> None:  # noqa: ANN001
    import backend.core.modules.identity.service as idmod

    class _FakeSession:
        def add(self, obj) -> None:  # noqa: ANN001
            self.obj = obj

    monkeypatch.setattr(idmod, "current_session", lambda: _FakeSession())
    user = SimpleNamespace(sys_user_id=OWNER_UID, username=OP, perm_version=3)

    token, claims = idmod.IdentityService._issue_token(user, "127.0.0.1", "pytest")
    assert claims["username"] == OP

    from backend.shared.security.deps import decode_token

    assert decode_token(token)["username"] == OP
