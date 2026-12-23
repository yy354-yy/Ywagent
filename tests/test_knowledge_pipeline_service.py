"""知识流水线服务层（m4_0033）：CRUD/CAS/COMMON-0422/上传参数/运行查询与权限。

默认无库门禁下真实执行（不 skip）：使用最小 FakeSession 驱动 Service，不连数据库；
数据库集成用例在单独文件默认门禁跳过。
"""

from __future__ import annotations

import pytest

import backend.core.engines.task.engine as task_engine_mod
from backend.core.modules.knowledge import service as service_mod
from backend.core.modules.knowledge.models import (
    DocumentVersion,
    KnowledgeDocument,
    KnowledgePipeline,
    KnowledgePipelineRun,
    KnowledgeSet,
    KnowledgeSetMember,
)
from backend.core.modules.knowledge.service import KnowledgeService
from backend.shared.common.errors import ApiError


class _FakeScalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _FakeMappings:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class _FakeResult:
    def __init__(self, *, first=None, scalar_value=None, rows=None,
                 mappings=None):
        self._first = first
        self._scalar = scalar_value
        self._rows = rows or []
        self._mappings = mappings or []

    def first(self):  # noqa: ANN201
        return self._first

    def scalar_one_or_none(self):  # noqa: ANN201
        return self._first

    def scalar(self):  # noqa: ANN201
        return self._scalar

    def scalars(self):  # noqa: ANN201
        return _FakeScalars(self._rows)

    def mappings(self):  # noqa: ANN201
        return _FakeMappings(self._mappings)

    def all(self):  # noqa: ANN201
        return list(self._rows)


class _FakeSession:
    def __init__(self, *, objects=None, execute_results=None, scalars_rows=None):
        self.objects: dict[tuple[object, int], object] = {}
        for obj in objects or []:
            self._store(obj)
        self.execute_results = list(execute_results or [])
        self.scalars_rows = [list(x) for x in (scalars_rows or [])]
        self.added: list[object] = []
        self.executed: list[tuple[str, dict | None]] = []
        self.get_for_update: list[tuple[object, int]] = []
        self._pending: list[object] = []
        self._seq = 100

    @staticmethod
    def _pk_attr(obj) -> tuple[str, object]:
        if isinstance(obj, KnowledgePipeline):
            return "pipeline_id", obj.pipeline_id
        if isinstance(obj, KnowledgePipelineRun):
            return "run_id", obj.run_id
        if isinstance(obj, KnowledgeDocument):
            return "doc_id", obj.doc_id
        if isinstance(obj, DocumentVersion):
            return "doc_version_id", obj.doc_version_id
        return "id", getattr(obj, "id", None)

    def _store(self, obj) -> None:
        _, pk = self._pk_attr(obj)
        if pk is not None:
            self.objects[(type(obj), int(pk))] = obj

    def get(self, model, key, with_for_update=False):  # noqa: ANN001, ANN201
        if with_for_update:
            self.get_for_update.append((model, int(key)))
        return self.objects.get((model, int(key)))

    def add(self, obj) -> None:  # noqa: ANN001
        self.added.append(obj)
        self._pending.append(obj)

    def delete(self, obj) -> None:  # noqa: ANN001
        _, pk = self._pk_attr(obj)
        if pk is not None:
            self.objects.pop((type(obj), int(pk)), None)
        self.deleted = getattr(self, "deleted", [])
        self.deleted.append(obj)

    def flush(self) -> None:
        for obj in self._pending:
            attr, pk = self._pk_attr(obj)
            if pk is None:
                self._seq += 1
                setattr(obj, attr, self._seq)
            self._store(obj)
        self._pending.clear()

    def execute(self, stmt, params=None):  # noqa: ANN001, ANN201
        self.executed.append((str(stmt), params))
        if self.execute_results:
            return self.execute_results.pop(0)
        return _FakeResult()

    def scalars(self, stmt):  # noqa: ANN001, ANN201
        rows = self.scalars_rows.pop(0) if self.scalars_rows else []
        return _FakeScalars(rows)


def _pipeline(pid: int = 1, **overrides) -> KnowledgePipeline:
    row = KnowledgePipeline(
        public_id=f"kp_{pid:026d}"[:26],
        name=f"流水线{pid}",
        description="",
        model_route_key=None,
        enabled=True,
        is_default=False,
        policy_json={},
        status="ACTIVE",
        revision=1,
        created_by="seed",
        updated_by="seed",
    )
    row.pipeline_id = pid
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def _run(rid: int = 10, **overrides) -> KnowledgePipelineRun:
    row = KnowledgePipelineRun(
        public_id=f"kr_{rid:026d}"[:26],
        pipeline_id=1,
        document_id=2,
        doc_version_id=3,
        job_id=4,
        status="FALLBACK",
        stage="DONE",
        model_route_key="chat-a",
        decision_json={
            "fallback": True,
            "fallback_reason": "invalid_output:invalid_json",
            "applied_config": {
                "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
                "separator": "\n\n", "chunk_size": 128, "overlap": 0,
                "parent_size": 512,
            },
            "reason": "回退",
            "prompt_version": "knowledge_pipeline_planner_v1",
        },
        error_code=None,
        error_summary=None,
        revision=1,
        created_by="api",
        updated_by="api",
    )
    row.run_id = rid
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def _audits(session: _FakeSession) -> list:
    return [obj for obj in session.added if type(obj).__name__ == "AuditLog"]


def _api_error(callable_, code: str) -> ApiError:
    with pytest.raises(ApiError) as exc:
        callable_()
    assert exc.value.code == code
    return exc.value


@pytest.fixture()
def service() -> KnowledgeService:
    return KnowledgeService()


# ── 创建 / 审计 / 唯一性 / 校验 ───────────────────────────────────────────────
def test_create_pipeline_success_with_defaults_and_audit(service):
    session = _FakeSession(execute_results=[_FakeResult(first=None)])
    view = service.create_pipeline(
        session, name="  月度流水线  ", description=" 说明 ",
        created_by="tester", policy={
            "chunk_size_min": 64, "allowed_modes": ["general"],
            "default_mode": "general"})
    assert view["pipeline_id"] == 101  # fake flush 分配
    assert view["name"] == "月度流水线"
    assert view["description"] == "说明"
    assert view["model_route_key"] is None
    assert view["enabled"] is True and view["status"] == "ACTIVE"
    assert view["is_default"] is False
    assert view["revision"] == 1
    assert view["policy"]["bounds"]["chunk_size_min"] == 64
    assert view["policy"]["allowed_modes"] == ["GENERAL"]
    assert view["policy"]["llm_failure_policy"] == "FALLBACK"
    assert view["policy"] == view["policy_json"]
    assert view["created_by"] == "tester"
    rows = [o for o in session.added if isinstance(o, KnowledgePipeline)]
    assert len(rows) == 1 and rows[0].public_id
    assert len(rows[0].public_id) == 26
    audits = _audits(session)
    assert len(audits) == 1
    assert audits[0].event_code == "knowledge_pipeline_created"
    assert audits[0].detail_json["name"] == "月度流水线"
    assert audits[0].created_by == "tester"


def test_create_pipeline_with_route_and_disabled_status(service):
    session = _FakeSession(execute_results=[
        _FakeResult(first=None),        # 名称唯一
        _FakeResult(first=(5,)),        # 启用 CHAT 路由存在
    ])
    view = service.create_pipeline(
        session, name="禁用流水线", model_route_key=" chat-a ",
        enabled=False, created_by="tester")
    assert view["model_route_key"] == "chat-a"
    assert view["enabled"] is False and view["status"] == "DISABLED"
    assert service.get_pipeline(session, view["pipeline_id"])["name"] == "禁用流水线"


def test_create_pipeline_validation_errors(service):
    # 名称重复
    dup = _FakeSession(execute_results=[_FakeResult(first=(1,))])
    err = _api_error(lambda: service.create_pipeline(dup, name="重复"), "COMMON-1409")
    assert err.details["resource"] == "knowledge_pipeline"
    assert err.details["reason"] == "name_exists"
    assert not [o for o in dup.added if isinstance(o, KnowledgePipeline)]
    assert _audits(dup) == []

    # 路由不存在/停用
    bad_route = _FakeSession(execute_results=[
        _FakeResult(first=None), _FakeResult(first=None)])
    err = _api_error(lambda: service.create_pipeline(
        bad_route, name="A", model_route_key="chat-missing"), "COMMON-0422")
    assert err.details["field"] == "model_route_key"
    assert not [o for o in bad_route.added if isinstance(o, KnowledgePipeline)]

    # 名称缺失/非法
    for bad_name in (None, "", "   ", 123, "x" * 129):
        err = _api_error(lambda bn=bad_name: service.create_pipeline(
            _FakeSession(), name=bn), "COMMON-0422")
        assert err.details["field"] == "name"

    # enabled/status 冲突、非法状态
    s1 = _FakeSession(execute_results=[_FakeResult(first=None)])
    err = _api_error(lambda: service.create_pipeline(
        s1, name="B", enabled=False, status="ACTIVE"), "COMMON-0422")
    assert err.details["field"] == "enabled"
    s2 = _FakeSession(execute_results=[_FakeResult(first=None)])
    err = _api_error(lambda: service.create_pipeline(
        s2, name="C", status="BAD"), "COMMON-0422")
    assert err.details["field"] == "status"

    # 策略非法（未知键/类型）
    s3 = _FakeSession(execute_results=[_FakeResult(first=None)])
    err = _api_error(lambda: service.create_pipeline(
        s3, name="D", policy={"bogus": 1}), "COMMON-0422")
    assert err.details["field"] == "policy.bogus"
    s4 = _FakeSession(execute_results=[_FakeResult(first=None)])
    err = _api_error(lambda: service.create_pipeline(
        s4, name="E", policy_json="not-object"), "COMMON-0422")
    assert err.details["field"] == "policy"

    # 描述非法/超长
    s5 = _FakeSession(execute_results=[_FakeResult(first=None)])
    err = _api_error(lambda: service.create_pipeline(
        s5, name="F", description=123), "COMMON-0422")
    assert err.details["field"] == "description"
    assert all(not isinstance(o, KnowledgePipeline) for o in s5.added)


# ── 更新 / CAS ───────────────────────────────────────────────────────────────
def test_update_pipeline_success_increments_revision_and_audits(service):
    row = _pipeline(1, name="旧名", revision=2, policy_json={
        "allowed_modes": ["GENERAL", "PARENT_CHILD"],
        "chunk_size_min": 32, "chunk_size_max": 4096,
        "parent_size_max": 32768, "overlap_max_ratio": 0.5,
        "separator_max_length": 8, "max_input_chars": 8000,
        "sample_max_sections": 20, "section_sample_chars": 300,
    })
    session = _FakeSession(objects=[row], execute_results=[
        _FakeResult(first=None),        # 新名称唯一
        _FakeResult(first=(7,)),        # 新路由存在
    ])
    view = service.update_pipeline(
        session, 1, expected_revision=2, updated_by="tester",
        patch={
            "name": "新名", "description": "新描述",
            "model_route_key": "chat-b", "enabled": False,
            "policy": {"allowed_modes": ["PARENT_CHILD"], "chunk_size_max": 512},
        })
    assert view["name"] == "新名"
    assert view["description"] == "新描述"
    assert view["model_route_key"] == "chat-b"
    assert view["enabled"] is False and view["status"] == "DISABLED"
    assert view["policy"]["allowed_modes"] == ["PARENT_CHILD"]
    assert view["policy"]["bounds"]["chunk_size_max"] == 512
    assert view["revision"] == 3
    assert view["updated_by"] == "tester"
    audits = _audits(session)
    assert len(audits) == 1
    assert audits[0].event_code == "knowledge_pipeline_updated"
    assert audits[0].detail_json["revision"] == 3
    assert set(audits[0].detail_json["changed"]) >= {
        "name", "description", "model_route_key", "enabled", "status", "policy"}

    # 仅 status 更新会联动 enabled
    row2 = _pipeline(2, revision=1)
    s2 = _FakeSession(objects=[row2])
    view2 = service.update_pipeline(s2, 2, patch={"status": "DISABLED"},
                                    expected_revision=1, updated_by="tester")
    assert view2["enabled"] is False and view2["status"] == "DISABLED"
    assert view2["revision"] == 2


def test_update_pipeline_cas_conflict_and_strict_validation(service):
    row = _pipeline(1, revision=5)
    session = _FakeSession(objects=[row])
    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={"description": "x"}), "COMMON-0422")
    assert err.details["field"] == "expected_revision"
    assert err.details["reason"] == "required"

    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={"description": "x"}, expected_revision=4),
        "COMMON-1409")
    assert err.details["expected_revision"] == 4
    assert err.details["current_revision"] == 5
    assert row.revision == 5 and _audits(session) == []

    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={"description": "x"}, expected_revision=0),
        "COMMON-0422")
    assert err.details["field"] == "expected_revision"

    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={}, expected_revision=5), "COMMON-0422")
    assert err.details["field"] == "pipeline"
    assert err.details["reason"] == "empty"

    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={"bogus": 1}, expected_revision=5), "COMMON-0422")
    assert err.details["reason"] == "unknown_field"

    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={"description": 123}, expected_revision=5),
        "COMMON-0422")
    assert err.details["field"] == "description"

    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={"enabled": False, "status": "ACTIVE"},
        expected_revision=5), "COMMON-0422")
    assert err.details["field"] == "enabled"

    err = _api_error(lambda: service.update_pipeline(
        session, 1, patch={"policy": {"allowed_modes": []}},
        expected_revision=5), "COMMON-0422")
    assert err.details["field"] == "allowed_modes"

    # 同名/无变化不产生更新
    s2 = _FakeSession(objects=[_pipeline(3, revision=1)],
                      execute_results=[_FakeResult(first=None)])
    err = _api_error(lambda: service.update_pipeline(
        s2, 3, patch={"name": "流水线3"}, expected_revision=1), "COMMON-0422")
    assert err.details["reason"] == "no_changes"
    assert s2.objects[(KnowledgePipeline, 3)].revision == 1
    assert _audits(s2) == []

    err = _api_error(lambda: service.update_pipeline(
        _FakeSession(), 999, patch={"description": "x"}, expected_revision=1),
        "COMMON-0404")
    assert err.details["resource"] == "knowledge_pipeline"


def test_get_and_list_pipelines(service):
    p1 = _pipeline(1, name="A")
    p2 = _pipeline(2, name="B", enabled=False, status="DISABLED")
    session = _FakeSession(objects=[p1, p2], execute_results=[
        _FakeResult(rows=[p1, p2])])
    assert service.get_pipeline(session, 1)["name"] == "A"
    items = service.list_pipelines(session)
    assert [i["name"] for i in items] == ["A", "B"]
    err = _api_error(lambda: service.get_pipeline(session, 9), "COMMON-0404")
    assert err.details["pipeline_id"] == 9


# ── options 契约 ─────────────────────────────────────────────────────────────
def test_pipeline_options_contains_routes_defaults_fallback_and_limits(
    service, monkeypatch,
):
    monkeypatch.setattr(
        KnowledgeService, "_pipeline_model_routes",
        staticmethod(lambda session: [
            {"route_key": None, "label": "平台默认",
             "model_name": None, "provider": None},
            {"route_key": "chat-a", "label": "chat-a",
             "model_name": "m", "provider": "p"},
        ]))
    opts = service.pipeline_options(_FakeSession())
    assert [r["route_key"] for r in opts["model_routes"]] == [None, "chat-a"]
    assert opts["defaults"]["mode"] == "PARENT_CHILD"
    assert opts["defaults"]["chunk_size"] == 128
    assert opts["defaults"]["parent_size"] == 512
    assert opts["defaults"]["llm_failure_policy"] == "FALLBACK"
    assert opts["bounds"]["chunk_size_min"] == 32
    assert opts["bounds"]["parent_size_max"] == 32768
    assert [p["value"] for p in opts["failure_policies"]] == ["FALLBACK"]
    assert opts["fallback"]["chunk_size"] == 128
    assert opts["fallback"]["parent_size"] == 512
    assert opts["limits"]["parent_size_max"] == 32768
    assert "policy" in opts["limits"]
    assert opts["policy_defaults"]["allowed_modes"] == [
        "GENERAL", "PARENT_CHILD", "HEADING", "QA", "SEMANTIC"]
    assert opts["policy_schema_version"] == 2
    assert opts["clean_config_default"] == {"strategy": "STANDARD"}
    assert opts["policy_defaults"]["clean_config"] == {"strategy": "STANDARD"}
    assert opts["clean_config"] == {"strategy": "STANDARD"}
    assert opts["clean_strategies"]["default"] == {"strategy": "STANDARD"}
    assert [b["value"] for b in opts["clean_strategies"]["builtin"]] == [
        "NONE", "BASIC", "STANDARD", "CUSTOM"]
    assert opts["policy_bounds"]["chunk_size_min"] == [32, 4096]
    assert opts["statuses"] == ["ACTIVE", "DISABLED"]
    assert "FALLBACK" in opts["run_statuses"]
    assert "PLAN" in opts["run_stages"]
    assert opts["planner_prompt_version"] == "knowledge_pipeline_planner_v1"
    assert opts["modes"] and opts["separator_presets"]


# ── 运行查询 / 权限 ──────────────────────────────────────────────────────────
def _run_mapping(**overrides) -> dict:
    mapping = {
        "run_id": 10, "public_id": "kr_10", "pipeline_id": 1,
        "pipeline_revision": 2, "document_id": 2, "doc_version_id": 3,
        "job_id": 4, "parent_run_id": 9, "generation": 2, "trigger": "UPLOAD",
        "status": "FALLBACK", "stage": "DONE", "model_route_key": "chat-a",
        "decision_json": {"fallback": True, "fallback_reason": "x",
                          "applied_config": {"chunk_size": 128}},
        "chunk_config_json": {"mode": "PARENT_CHILD", "chunk_size": 128},
        "error_code": None, "error_summary": None, "started_at": None,
        "finished_at": None, "revision": 2, "created_at": None,
        "created_by": "alice", "updated_at": None, "updated_by": "api",
        "pipeline_name": "默认知识流水线", "doc_title": "指南",
        "version_status": "FAILED", "filename": "knowledge/x/v1",
    }
    mapping.update(overrides)
    return mapping


def test_get_pipeline_run_view_and_object_visibility(service, monkeypatch):
    session = _FakeSession(execute_results=[
        _FakeResult(mappings=[_run_mapping()])])
    view = service.get_pipeline_run(
        session, 10, reader_id=77, reader_username="alice")
    assert view["run_id"] == 10
    assert view["status"] == "FALLBACK"
    assert view["stage"] == "DONE"
    assert view["fallback"] is True
    assert view["decision"] == view["decision_json"]
    assert view["decision"]["fallback"] is True
    assert view["decision"]["fallback_reason"] == "x"
    assert view["job_id"] == 4 and view["pipeline_id"] == 1
    assert view["pipeline_name"] == "默认知识流水线"
    assert view["pipeline_revision"] == 2
    assert view["parent_run_id"] == 9 and view["generation"] == 2
    assert view["trigger"] == "UPLOAD"
    assert view["chunk_config"]["chunk_size"] == 128
    assert view["doc_title"] == "指南" and view["filename"] == "knowledge/x/v1"
    assert view["can_retry"] is False and view["can_replan"] is True
    sql, params = session.executed[0]
    assert "JOIN knowledge_pipeline" in sql and "r.created_by = :reader" in sql
    assert params["reader"] == "alice"

    # 不可见运行按不存在处理（404），不泄露存在性
    denied_session = _FakeSession(
        scalars_rows=[[]], execute_results=[_FakeResult(mappings=[])])
    monkeypatch.setattr(
        service_mod.AuthorizationService, "granted_resource_ids",
        staticmethod(lambda *args, **kwargs: []))
    err = _api_error(lambda: service.get_pipeline_run(
        denied_session, 10, reader_id=77, reader_username="bob"), "COMMON-0404")
    assert err.details["resource"] == "pipeline_run"

    allowed_session = _FakeSession(
        scalars_rows=[[5]],
        execute_results=[_FakeResult(mappings=[_run_mapping(created_by="api")])])
    monkeypatch.setattr(
        service_mod.AuthorizationService, "granted_resource_ids",
        staticmethod(lambda session, user_id, resource, candidates: [5]))
    allowed = service.get_pipeline_run(
        allowed_session, 10, reader_id=77, reader_username="bob")
    assert allowed["run_id"] == 10
    sql2, params2 = allowed_session.executed[0]
    assert "knowledge_set_member" in sql2
    assert params2["allowed"] == [5]


def test_list_pipeline_runs_filters_pagination_and_object_visibility(
    service, monkeypatch,
):
    session = _FakeSession(
        scalars_rows=[[5]],
        execute_results=[
            _FakeResult(scalar_value=1),
            _FakeResult(mappings=[_run_mapping()]),
        ])
    monkeypatch.setattr(
        service_mod.AuthorizationService, "granted_resource_ids",
        staticmethod(lambda session, user_id, resource, candidates: [5]))
    result = service.list_pipeline_runs(
        session, document_id=2, status="fallback", stage="done",
        page=2, page_size=10, reader_id=77, reader_username="bob")
    assert result["total"] == 1
    assert result["page"] == 2 and result["page_size"] == 10
    assert result["items"][0]["run_id"] == 10
    assert result["items"][0]["fallback"] is True
    assert result["items"][0]["decision"]["fallback"] is True
    first_sql, first_params = session.executed[0]
    assert "count(*)" in first_sql
    assert first_params["document_id"] == 2
    assert first_params["st"] == "FALLBACK"
    assert first_params["sg"] == "DONE"
    assert first_params["allowed"] == [5]
    assert first_params["reader"] == "bob"
    second_sql, second_params = session.executed[1]
    assert "ORDER BY r.started_at DESC, r.run_id DESC" in second_sql
    assert second_params["lim"] == 10 and second_params["off"] == 10
    assert "knowledge_set_member" in second_sql

    # 无任何身份（既无授权也无用户名）→ 直接空集，不查运行表
    empty_session = _FakeSession()
    empty = service.list_pipeline_runs(empty_session)
    assert empty == {"items": [], "page": 1, "page_size": 20, "total": 0}
    assert "1=0" in empty_session.executed[0][0]

    # 只读用户有授权 → SQL 加成员/创建者隔离条件
    allowed_session = _FakeSession(
        scalars_rows=[[5]],
        execute_results=[_FakeResult(scalar_value=0), _FakeResult(mappings=[])])
    monkeypatch.setattr(
        service_mod.AuthorizationService, "granted_resource_ids",
        staticmethod(lambda session, user_id, resource, candidates: [5]))
    allowed = service.list_pipeline_runs(
        allowed_session, reader_id=77, reader_username=None)
    assert allowed["total"] == 0 and allowed["items"] == []
    sql, params = allowed_session.executed[0]
    assert "knowledge_set_member" in sql
    assert params["allowed"] == [5]

    for kwargs in (
        {"page": 0}, {"page_size": 0}, {"page_size": 201},
        {"document_id": 0}, {"pipeline_id": -1},
        {"status": "NOPE"}, {"stage": "NOPE"},
    ):
        err = _api_error(lambda kw=kwargs: service.list_pipeline_runs(
            _FakeSession(), **kw), "COMMON-0422")
        assert err.details["field"]


# ── 上传参数：pipeline_id 可选 / 旧人工上传兼容 ───────────────────────────────
class _FakeTaskEngine:
    submissions: list[tuple[str, dict]] = []

    def __init__(self, session):
        self.session = session

    def submit(self, task_type: str, **kwargs):  # noqa: ANN003
        _FakeTaskEngine.submissions.append((task_type, kwargs))
        return 777


@pytest.fixture()
def upload_env(monkeypatch):
    _FakeTaskEngine.submissions = []
    monkeypatch.setattr(task_engine_mod, "TaskEngine", _FakeTaskEngine)
    monkeypatch.setattr(service_mod, "_put_original",
                        lambda key, data, content_type: None)
    return _FakeTaskEngine


def test_upload_with_pipeline_creates_run_and_payload(service, upload_env, monkeypatch):
    pipeline = _pipeline(1, model_route_key="chat-a", revision=3)
    ks = KnowledgeSet(public_id="ks_0000000000000000000000001", name="测试集",
                      status="ACTIVE", created_by="seed", updated_by="seed")
    ks.ks_id = 9
    session = _FakeSession(
        objects=[pipeline], scalars_rows=[[ks]],
        execute_results=[_FakeResult(scalar_value="平台运维部")])
    monkeypatch.setattr(
        service_mod.AuthorizationService, "granted_resource_ids",
        staticmethod(lambda session, user_id, resource, candidates: list(candidates)))
    # 客户端显式伪造 owner_org 必须被忽略，落库值来自认证用户组织查询
    result = service.upload_document(
        session, filename="guide.md", data=b"# hello\n\nworld",
        title="指南", knowledge_set_ids=[9], created_by="tester",
        pipeline_id=1, user_id=88, owner_org="客户端伪造")
    assert result["status"] == "UPLOADED"
    assert result["pipeline_id"] == 1
    assert result["run_id"] == result["pipeline_run_id"]
    assert result["pipeline_run_status"] == "RUNNING"
    assert result["pipeline_run_stage"] == "UPLOAD"
    assert result["chunk_config"]["chunk_size"] == 128
    assert len(_FakeTaskEngine.submissions) == 1
    task_type, kwargs = _FakeTaskEngine.submissions[0]
    assert task_type == "document.process"
    assert kwargs["queue"] == service_mod.QUEUE_DOCUMENT
    assert kwargs["single_active"] is True
    assert kwargs["idempotency_key"] == (
        f"document.process:{result['doc_version_id']}:run:{result['run_id']}")
    payload = kwargs["payload"]
    assert set(payload) == {"doc_version_id", "pipeline_id", "run_id"}
    assert payload["doc_version_id"] == result["doc_version_id"]
    assert payload["pipeline_id"] == 1
    assert payload["run_id"] == result["run_id"]
    run_saved = session.objects[(KnowledgePipelineRun, result["run_id"])]
    assert run_saved.job_id == 777
    assert run_saved.status == "RUNNING" and run_saved.stage == "UPLOAD"
    assert run_saved.model_route_key == "chat-a"
    assert run_saved.pipeline_id == 1
    assert run_saved.pipeline_revision == 3
    assert run_saved.generation == 1 and run_saved.trigger == "UPLOAD"
    assert run_saved.parent_run_id is None
    assert run_saved.chunk_config_json["parent_size"] == 512
    assert run_saved.document_id == result["doc_id"]
    assert run_saved.doc_version_id == result["doc_version_id"]
    doc_saved = session.objects[(KnowledgeDocument, result["doc_id"])]
    assert doc_saved.owner_org == "平台运维部"
    version = session.objects[(DocumentVersion, result["doc_version_id"])]
    assert "chunk_config" in version.parse_meta_json
    assert "clean_config" in version.parse_meta_json
    assert version.parse_meta_json["pipeline"]["run_id"] == result["run_id"]
    assert any(isinstance(o, KnowledgeSetMember) for o in session.added)
    assert any(isinstance(o, KnowledgeDocument) for o in session.added)
    assert any(a.event_code == "knowledge_pipeline_run_started" for a in _audits(session))


def test_upload_default_pipeline_auto_path_and_explicit_conflict(service, upload_env):
    default = _pipeline(5, name="默认知识流水线", is_default=True)
    session = _FakeSession(
        objects=[default], execute_results=[_FakeResult(first=default)])
    result = service.upload_document(
        session, filename="auto.md", data=b"# auto", created_by="tester",
        pipeline_id=None)
    assert result["pipeline_id"] == 5 and result["run_id"]
    saved = session.objects[(KnowledgePipelineRun, result["run_id"])]
    assert saved.pipeline_id == 5 and saved.trigger == "UPLOAD"
    assert saved.pipeline_revision == 1

    # pipeline_id + 显式 chunk_config/clean_config 任一 → COMMON-0422 且无任何写入
    _FakeTaskEngine.submissions = []
    conflict = _FakeSession(objects=[default])
    for kwargs in (
        {"chunk_config": {"chunk_size": 200}},
        {"clean_config": {"strategy": "STANDARD"}},
    ):
        err = _api_error(lambda kw=kwargs: service.upload_document(
            conflict, filename="x.md", data=b"x", pipeline_id=5, **kw),
            "COMMON-0422")
        assert err.details["field"] == "pipeline_id"
        assert err.details["reason"] == "mutually_exclusive_with_manual_config"
    assert conflict.added == [] and conflict.executed == []
    assert _FakeTaskEngine.submissions == []

    # 无默认模板时回退旧手动上传（不失败、不建 run）
    manual = _FakeSession()
    res = service.upload_document(
        manual, filename="manual-default.md", data=b"plain", created_by="tester")
    assert "run_id" not in res
    assert not [o for o in manual.added if isinstance(o, KnowledgePipelineRun)]


def test_upload_knowledge_set_validation(service, upload_env, monkeypatch):
    # 不存在/非 ACTIVE 知识集 → COMMON-0422，无写入
    inactive = KnowledgeSet(public_id="ks_0000000000000000000000002", name="停用",
                            status="DISABLED", created_by="seed",
                            updated_by="seed")
    inactive.ks_id = 12
    session = _FakeSession(scalars_rows=[[inactive]])
    err = _api_error(lambda: service.upload_document(
        session, filename="a.md", data=b"x", knowledge_set_ids=[12],
        created_by="tester", user_id=88), "COMMON-0422")
    assert err.details["field"] == "knowledge_set_ids"
    assert session.added == []
    err = _api_error(lambda: service.upload_document(
        _FakeSession(scalars_rows=[[]]), filename="a.md", data=b"x",
        knowledge_set_ids=[404], created_by="tester"), "COMMON-0422")
    assert err.details["reason"] == "not_found_or_inactive"

    # 无资源授权 → AUTH-1403
    active = KnowledgeSet(public_id="ks_0000000000000000000000003", name="可用",
                          status="ACTIVE", created_by="seed",
                          updated_by="seed")
    active.ks_id = 13
    monkeypatch.setattr(
        service_mod.AuthorizationService, "granted_resource_ids",
        staticmethod(lambda *args, **kwargs: []))
    denied = _FakeSession(scalars_rows=[[active]])
    err = _api_error(lambda: service.upload_document(
        denied, filename="a.md", data=b"x", knowledge_set_ids=[13],
        created_by="tester", user_id=88), "AUTH-1403")
    assert err.details["field"] == "knowledge_set_ids"
    assert denied.added == []


def test_delete_pipeline_protects_default_and_referenced(service):
    default = _pipeline(1, is_default=True)
    session = _FakeSession(objects=[default])
    err = _api_error(lambda: service.delete_pipeline(
        session, 1, deleted_by="tester"), "COMMON-1409")
    assert err.details["reason"] == "default_pipeline_protected"

    referenced = _pipeline(2)
    ref_session = _FakeSession(objects=[referenced],
                               execute_results=[_FakeResult(first=(10,))])
    err = _api_error(lambda: service.delete_pipeline(
        ref_session, 2, deleted_by="tester"), "COMMON-1409")
    assert err.details["reason"] == "referenced_by_runs"

    free = _pipeline(3)
    ok_session = _FakeSession(objects=[free],
                              execute_results=[_FakeResult(first=None)])
    res = service.delete_pipeline(ok_session, 3, deleted_by="tester")
    assert res == {"deleted": True, "pipeline_id": 3}
    assert [a.event_code for a in _audits(ok_session)] == [
        "knowledge_pipeline_deleted"]


def test_manual_upload_without_pipeline_is_unchanged(service, upload_env):
    session = _FakeSession()
    result = service.upload_document(
        session, filename="manual.md", data=b"plain text", created_by="tester")
    assert set(result) == {
        "doc_id", "doc_public_id", "doc_version_id", "version_public_id",
        "status", "chunk_config",
    }
    assert not [o for o in session.added if isinstance(o, KnowledgePipelineRun)]
    assert not [o for o in session.objects if isinstance(o[0], type)
                and o[0] is KnowledgePipelineRun]
    assert len(_FakeTaskEngine.submissions) == 1
    _, kwargs = _FakeTaskEngine.submissions[0]
    assert kwargs["payload"] == {"doc_version_id": result["doc_version_id"]}
    assert result["chunk_config"]["mode"] == "PARENT_CHILD"


def test_upload_invalid_or_disabled_pipeline_rejected(service, upload_env):
    for bad in (0, -1, "1", True):
        err = _api_error(lambda b=bad: service.upload_document(
            _FakeSession(), filename="a.md", data=b"x", pipeline_id=b),
            "COMMON-0422")
        assert err.details["field"] == "pipeline_id"
        assert err.details["reason"] == "must_be_positive_integer"

    err = _api_error(lambda: service.upload_document(
        _FakeSession(), filename="a.md", data=b"x", pipeline_id=404),
        "COMMON-0422")
    assert err.details["reason"] == "not_found"

    disabled = _pipeline(2, enabled=False, status="DISABLED")
    session = _FakeSession(objects=[disabled])
    err = _api_error(lambda: service.upload_document(
        session, filename="a.md", data=b"x", pipeline_id=2), "COMMON-0422")
    assert err.details["reason"] == "disabled"
    assert not [o for o in session.added if isinstance(o, KnowledgeDocument)]
    assert _FakeTaskEngine.submissions == []


def _version(vid: int, did: int, status: str, step: str = "DONE") -> DocumentVersion:
    return DocumentVersion(
        doc_version_id=vid, document_id=did, version=1, status=status,
        process_step=step, embedding_collection=None, minio_key=None,
        revision=1, created_by="seed", updated_by="seed")


def _plain_run(run_id: int = 5, *, doc_id: int = 10, vid: int = 30,
               status: str = "FAILED") -> KnowledgePipelineRun:
    return KnowledgePipelineRun(
        run_id=run_id, public_id=f"kr_{run_id}", pipeline_id=1,
        pipeline_revision=1, document_id=doc_id, doc_version_id=vid,
        job_id=4, generation=1, trigger="UPLOAD", status=status, stage="PARSE",
        decision_json={}, chunk_config_json={}, revision=1,
        created_by="seed", updated_by="seed")


def test_reprocess_replan_rejects_published_and_checks_explicit_version(service):
    published = _version(30, 10, "PUBLISHED")
    session = _FakeSession(objects=[published])
    err = _api_error(lambda: service.reprocess(
        session, 10, replan=True, doc_version_id=30), "KN-1003")
    assert err.details["action"] == "replan" and err.details["status"] == "PUBLISHED"
    assert session.executed == []

    # 显式 doc_version_id 不属于该 doc_id → KN-1002，且无任何写入
    wrong = _FakeSession(objects=[published])
    err = _api_error(lambda: service.reprocess(
        wrong, 11, replan=True, doc_version_id=30), "KN-1002")
    assert err.details["doc_version_id"] == 30
    assert wrong.executed == []


def test_retry_replan_target_run_doc_version_not_latest(service, monkeypatch):
    run = _plain_run()
    old_version = _version(30, 10, "FAILED", "PARSE")
    latest_version = _version(31, 10, "PUBLISHED")
    captured: list[tuple[int, dict]] = []

    def fake_reprocess(session, doc_id, **kwargs):  # noqa: ANN001, ANN201
        captured.append((doc_id, kwargs))
        return {"run_id": 6, "doc_id": doc_id,
                "doc_version_id": kwargs.get("doc_version_id")}

    monkeypatch.setattr(service, "reprocess", fake_reprocess)

    # 旧 run 属于旧版本 30（FAILED），最新版本 31 已 PUBLISHED：retry 必须作用于 30
    s1 = _FakeSession(
        objects=[run, old_version, latest_version],
        execute_results=[_FakeResult(first=None), _FakeResult(first=None)])
    res1 = service.retry_pipeline_run(s1, 5, created_by="tester")
    assert captured[-1][0] == 10
    assert captured[-1][1]["doc_version_id"] == 30
    assert captured[-1][1]["trigger"] == "RETRY"
    assert res1["from_run_id"] == 5
    assert any(a.event_code == "knowledge_pipeline_run_retry" for a in _audits(s1))

    # replan 同样按 run.doc_version_id=30，不能取最新版本 31
    s2 = _FakeSession(
        objects=[run, old_version, latest_version],
        execute_results=[_FakeResult(first=None), _FakeResult(first=None)])
    res2 = service.replan_pipeline_run(s2, 5, created_by="tester")
    assert captured[-1][1]["replan"] is True
    assert captured[-1][1]["doc_version_id"] == 30
    assert captured[-1][1]["trigger"] == "REPLAN"
    assert res2["from_run_id"] == 5
    assert any(a.event_code == "knowledge_pipeline_run_replan" for a in _audits(s2))

    # run 对应版本已 PUBLISHED：retry 拒绝 KN-1003，不调用 reprocess
    captured.clear()
    s3 = _FakeSession(objects=[run, _version(30, 10, "PUBLISHED")])
    err = _api_error(lambda: service.retry_pipeline_run(
        s3, 5, created_by="tester"), "KN-1003")
    assert err.details["action"] == "retry"
    assert captured == []


def test_resume_pipeline_run_restores_failed_run_for_retry(monkeypatch):
    import backend.shared.persistence.base as base
    from backend.core.modules.knowledge import pipeline as pipeline_mod

    class _S:
        def __init__(self, run):
            self.run = run

        def get(self, model, key, with_for_update=False):  # noqa: ANN001, ANN201
            return self.run

    def fake_transactional(*args, **kwargs):  # noqa: ANN002, ANN003
        def deco(fn):
            return fn

        return deco

    monkeypatch.setattr(base, "transactional", fake_transactional)

    def make_run(status="FAILED", vid=30):
        run = KnowledgePipelineRun(
            run_id=5, public_id="kr_5", doc_version_id=vid, status=status,
            stage="PLAN", error_code="KB-1001", error_summary="boom",
            revision=2, finished_at="2026-01-01")
        return run

    run = make_run()
    monkeypatch.setattr(base, "current_session", lambda: _S(run))
    assert pipeline_mod.resume_pipeline_run(5, 30) is True
    assert run.status == "RUNNING"
    assert run.error_code is None and run.error_summary is None
    assert run.finished_at is None and run.revision == 3
    assert run.updated_by == "worker"
    # 已 RUNNING：幂等 no-op
    assert pipeline_mod.resume_pipeline_run(5, 30) is False and run.revision == 3

    canceled = make_run(status="CANCELED")
    monkeypatch.setattr(base, "current_session", lambda: _S(canceled))
    assert pipeline_mod.resume_pipeline_run(5, 30) is False
    assert canceled.status == "CANCELED"

    other = make_run()
    monkeypatch.setattr(base, "current_session", lambda: _S(other))
    assert pipeline_mod.resume_pipeline_run(5, 999) is False
    assert other.status == "FAILED"


def test_worker_retry_resumes_run_on_claim_and_keeps_failed_during_backoff():
    import pathlib

    src = pathlib.Path(
        "backend/core/workers/tasks/document.py").read_text(encoding="utf-8")
    # 退避期间不恢复 run RUNNING；仅 claim 成功后 resume；失败分支收敛 run FAILED
    assert 'if job_status == "RETRYING":' not in src
    assert "resume_pipeline_run(run_id, doc_version_id)" in src
    assert "mark_pipeline_run_failed(" in src
    claim_idx = src.index("resume_pipeline_run(run_id, doc_version_id)")
    process_idx = src.index("final = process_document(")
    assert claim_idx < process_idx


def test_run_view_empty_decision_is_not_fake_fallback():
    view = KnowledgeService._run_view_from_mapping(
        _run_mapping(status="RUNNING", stage="UPLOAD", decision_json={}))
    assert view["decision"] == {}
    assert view["fallback"] is False


def test_pipeline_update_row_lock_and_create_default_lock(service, monkeypatch):
    row = _pipeline(1)
    row.revision = 1
    s = _FakeSession(objects=[row])
    result = service.update_pipeline(
        s, 1, patch={"name": "改名"}, expected_revision=1, updated_by="tester")
    assert result["revision"] == 2
    assert s.get_for_update == [(KnowledgePipeline, 1)]

    # 创建默认流水线：先对现有默认行 FOR UPDATE 串行化，再清理旧默认
    monkeypatch.setattr(service, "_assert_pipeline_route", lambda *a, **k: None)
    s2 = _FakeSession()
    created = service.create_pipeline(
        s2, name="新默认", is_default=True, created_by="tester")
    assert created["is_default"] is True
    stmts = [stmt for stmt, _ in s2.executed]
    assert any("FOR UPDATE" in stmt for stmt in stmts)
    assert any("UPDATE knowledge_pipeline SET is_default = FALSE" in stmt
               for stmt in stmts)


def test_sync_canceled_job_run_converges_run_and_version():
    from backend.core.modules.knowledge.pipeline import sync_canceled_job_run

    run = _plain_run(status="RUNNING")
    run.job_id = 4
    run.revision = 1
    ver = _version(30, 10, "UPLOADED", "PARSE")
    s = _FakeSession(objects=[run, ver],
                     execute_results=[_FakeResult(first=(5,))])
    assert sync_canceled_job_run(s, 4, "用户取消") is True
    assert run.status == "CANCELED" and run.error_code == "CANCELED"
    assert run.error_summary == "CANCELED: 用户取消"
    assert run.finished_at is not None and run.revision == 2
    assert run.updated_by == "cancel_sync"
    assert ver.status == "FAILED" and ver.error_summary == "CANCELED: 用户取消"
    assert ver.revision == 2 and ver.updated_by == "cancel_sync"

    # 幂等：run 已 CANCELED 不再变更
    s2 = _FakeSession(objects=[run], execute_results=[_FakeResult(first=(5,))])
    assert sync_canceled_job_run(s2, 4, "重复取消") is False
    assert run.revision == 2

    # 已发布版本不被取消收敛改写
    run2 = _plain_run(run_id=6, status="RUNNING")
    run2.job_id = 7
    published = _version(30, 10, "PUBLISHED")
    s3 = _FakeSession(objects=[run2, published],
                      execute_results=[_FakeResult(first=(6,))])
    assert sync_canceled_job_run(s3, 7, "取消") is True
    assert run2.status == "CANCELED"
    assert published.status == "PUBLISHED" and published.revision == 1


def test_cancel_job_converges_knowledge_run_and_sweep_covers_pending(monkeypatch):
    from backend.core.modules.task.service import TaskService
    from backend.core.workers.tasks import job_scans

    class _Engine:
        def __init__(self, session=None):
            self.session = session or object()

        def request_cancel(self, job_id, reason, operator):
            return "CANCELED"

        def sweep_cancel_requested(self):
            return [4, 5]

    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "backend.core.modules.task.service.TaskEngine", _Engine)
    monkeypatch.setattr(
        "backend.core.modules.knowledge.pipeline.sync_canceled_job_run",
        lambda session, job_id, reason="": calls.append((job_id, reason)) or True)
    # TaskService.cancel_job 直接 CANCELED 时同步收敛（绕过事务装饰器）
    svc = TaskService()
    res = svc.cancel_job.__wrapped__(svc, 4, "手动取消", "tester")
    assert res == {"job_id": 4, "status": "CANCELED"}
    assert calls == [(4, "手动取消")]

    # job_scans 兜底 sweep 返回的每个 job 都收敛
    calls.clear()
    monkeypatch.setattr(
        "backend.core.engines.task.engine.TaskEngine", _Engine)
    assert job_scans._sweep_cancels(object()) == 2
    assert calls == [(4, "任务已取消"), (5, "任务已取消")]


def test_replan_and_chunk_clean_update_reject_active_job_before_delete(
        service, monkeypatch):
    # replan 前存在活动 run → COMMON-1409，且不得先删除 chunk/term
    version = _version(30, 10, "INDEX_STALE", "PARSE")
    run = _plain_run(status="FAILED")
    s = _FakeSession(objects=[version], execute_results=[
        _FakeResult(first=run),          # _latest_pipeline_run
        _FakeResult(scalar_value=0),     # has_chunks
        _FakeResult(first=(9,))])        # active run
    err = _api_error(lambda: service.reprocess(
        s, 10, replan=True, doc_version_id=30), "COMMON-1409")
    assert err.details["reason"] == "active_run_exists"
    assert not any("DELETE FROM chunk" in stmt for stmt, _ in s.executed)

    # 无活动 run 但有活动 job → 同样在删除前拒绝
    s_job = _FakeSession(objects=[version], execute_results=[
        _FakeResult(first=run), _FakeResult(scalar_value=0),
        _FakeResult(first=None), _FakeResult(first=(7, "RUNNING", "{}"))])
    err_job = _api_error(lambda: service.reprocess(
        s_job, 10, replan=True, doc_version_id=30), "COMMON-1409")
    assert err_job.details["reason"] == "active_job_exists"
    assert not any("DELETE" in stmt for stmt, _ in s_job.executed)

    # update_chunk_config 在活动 job 存在时同样在删除前拒绝
    v2 = _version(31, 10, "INDEX_STALE", "PARSE")
    s2 = _FakeSession(objects=[v2], execute_results=[
        _FakeResult(first=None), _FakeResult(first=(7, "RUNNING", "{}"))])
    err2 = _api_error(lambda: service.update_chunk_config(
        s2, 31, {}), "COMMON-1409")
    assert err2.details["reason"] == "active_job_exists"
    assert not any("DELETE" in stmt for stmt, _ in s2.executed)

    # update_clean_config 同样在删除前拒绝
    monkeypatch.setattr(
        service, "resolve_clean_config",
        lambda session, config: {"strategy": "STANDARD"})
    v3 = _version(32, 10, "INDEX_STALE", "PARSE")
    s3 = _FakeSession(objects=[v3], execute_results=[
        _FakeResult(first=(8,)), ])
    err3 = _api_error(lambda: service.update_clean_config(
        s3, 32, {"strategy": "STANDARD"}), "COMMON-1409")
    assert err3.details["action"] == "update_clean_config"
    assert not any("DELETE" in stmt for stmt, _ in s3.executed)


def test_resolve_owner_org_derives_from_authenticated_user():
    from backend.core.modules.knowledge.service import _resolve_owner_org

    s = _FakeSession(execute_results=[_FakeResult(scalar_value=" 平台运维部 ")])
    assert _resolve_owner_org(s, 88) == "平台运维部"
    stmt, params = s.executed[0]
    assert "JOIN public.sys_user" in stmt and "sys_org" in stmt
    assert params == {"uid": 88}
    assert _resolve_owner_org(_FakeSession(
        execute_results=[_FakeResult(scalar_value=None)]), 88) is None
    assert _resolve_owner_org(_FakeSession(), None) is None
