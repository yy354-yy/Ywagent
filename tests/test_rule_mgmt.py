"""M1-RU 规则域集成测试（真金仓；前缀 TESTRU，用例后清理 conftest 统一处理）。

覆盖（任务卡验收）：
- 草稿保存：宽松校验 issues 返回不阻断、x_extensions 透传读回；
- 发布：冻结样例 DRAFT → PUBLISHED（published_at/by）；未实现字段 → RULE-1004 拒发布；
- 不可变：PUBLISHED 后 body 禁改；重复发布 COMMON-1409；停用/启用 CAS；
- DAG：rule_deps 互相引用 → 发布 RULE-1003；
- 回放：MetricStore 注入已知序列 → 单规则单窗口 evaluate + 差异标记；
- YAML 导入：合法 YAML 入草稿；坏 YAML COMMON-0422。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from backend.core.modules.metric.models import MetricDefinition
from backend.core.modules.metric.service import MetricService
from backend.core.modules.rule_mgmt.models import RuleSet, RuleVersion
from backend.core.modules.rule_mgmt.service import RuleService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional

pytestmark = pytest.mark.usefixtures("kingbase_engine")

FIXTURE = Path(__file__).parent / "fixtures" / "db_connection_pressure.yaml"
_svc = RuleService()


def _code() -> str:
    return f"TESTRU_{uuid.uuid4().hex[:8].upper()}"


def _run_tx(fn):
    @transactional()
    def _run():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _run()


def _frozen_body() -> dict:
    body = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    body["code"] = _code()
    return body


def _draft(session, code: str, body: dict | None = None) -> RuleVersion:
    b = dict(body or _frozen_body())
    b["code"] = code
    return _svc.save_draft(session, b, user="pytest-m1ru")


# ---------------------------------------------------------------- 草稿

def test_draft_saved_with_issues_and_extensions(sessionmaker_) -> None:
    code = _code()
    body = {"code": code, "unknown_field": {"a": 1},
            "x_extensions": {"experimental": True}}
    out = _run_tx(lambda s: _svc.save_draft(s, body, user="pytest-m1ru"))
    assert out["status"] == "DRAFT" and out["version"] == 1
    assert any("unknown_field" in i["path"] for i in out["validation_issues"])

    def _read(s):
        rv = s.get(RuleVersion, out["rule_version_id"])
        return rv.body_json

    read_back = _run_tx(_read)
    assert read_back["x_extensions"] == {"experimental": True}  # 原样透传
    assert read_back["unknown_field"] == {"a": 1}


def test_draft_unparseable_rejected(sessionmaker_) -> None:
    with pytest.raises(ApiError) as exc:
        _run_tx(lambda s: _svc.save_draft(s, {"no_code": 1}, user="pytest-m1ru"))
    assert exc.value.code == "COMMON-0422"


# ---------------------------------------------------------------- 发布

def test_publish_frozen_sample_and_immutability(sessionmaker_) -> None:
    code = _code()
    rv_id = _run_tx(lambda s: _draft(s, code)["rule_version_id"])
    out = _run_tx(lambda s: _svc.publish(s, rv_id, user="pytest-m1ru", expected_revision=1))
    assert out["status"] == "PUBLISHED"

    def _read(s):
        rv = s.get(RuleVersion, rv_id)
        return rv.status, rv.published_by, rv.published_at

    status, published_by, published_at = _run_tx(_read)
    assert status == "PUBLISHED" and published_by == "pytest-m1ru" and published_at

    # 重复发布 → 冲突
    with pytest.raises(ApiError) as exc:
        _run_tx(lambda s: _svc.publish(s, rv_id, user="pytest-m1ru", expected_revision=2))
    assert exc.value.code == "COMMON-1409"

    # PUBLISHED 后 body 禁改
    with pytest.raises(ApiError) as exc:
        _run_tx(lambda s: _svc.update_body(s, rv_id, {"code": code}, user="pytest-m1ru"))
    assert exc.value.code == "RULE-1004"


def test_publish_unimplemented_field_rejected(sessionmaker_) -> None:
    body = _frozen_body()
    body["evidence"]["required"] = ["anchor_alert", "symptom_alert",
                                    "active_dependency", "change_event"]

    def _save(s):
        return _svc.save_draft(s, body, user="pytest-m1ru")["rule_version_id"]

    def _do_publish(s):
        _svc.publish(s, rv_id, user="pytest-m1ru", expected_revision=1)

    rv_id = _run_tx(_save)
    with pytest.raises(ApiError) as exc:
        _run_tx(_do_publish)
    assert exc.value.code == "RULE-1004"

    def _status(s):
        return s.get(RuleVersion, rv_id).status

    assert _run_tx(_status) == "DRAFT"  # 草稿未被误发布


def test_disable_enable_cas(sessionmaker_) -> None:
    code = _code()
    rv_id = _run_tx(lambda s: _draft(s, code)["rule_version_id"])
    _run_tx(lambda s: _svc.publish(s, rv_id, user="pytest-m1ru", expected_revision=1))
    out = _run_tx(lambda s: _svc.disable(s, rv_id, user="pytest-m1ru", expected_revision=2))
    assert out["status"] == "DISABLED"
    out = _run_tx(lambda s: _svc.disable(s, rv_id, user="pytest-m1ru",
                                         expected_revision=3, enable=True))
    assert out["status"] == "PUBLISHED"
    with pytest.raises(ApiError) as exc:  # CAS 过期修订号
        _run_tx(lambda s: _svc.disable(s, rv_id, user="pytest-m1ru", expected_revision=1))
    assert exc.value.code == "COMMON-1409"


def test_dag_cycle_rejected_on_publish(sessionmaker_) -> None:
    body_a = _frozen_body()
    body_b = _frozen_body()
    body_b["evidence"] = body_a["evidence"]

    def _setup(s):
        a = _svc.save_draft(s, body_a, user="pytest-m1ru")
        b = _svc.save_draft(s, body_b, user="pytest-m1ru",
                            rule_deps=[body_a["code"]])  # b 依赖 a
        return a["rule_version_id"], b["rule_version_id"]

    id_a, id_b = _run_tx(_setup)
    _run_tx(lambda s: _svc.publish(s, id_a, user="pytest-m1ru", expected_revision=1))

    def _cycle(s):
        # 直接登记 a→b 依赖边（模拟编辑期录入）→ b 依赖 a 且 a 依赖 b 成环 → 发布 b 拒绝
        from backend.core.modules.rule_mgmt.models import RuleRuleDep
        s.add(RuleRuleDep(rule_version_id=id_a, depends_on_rule_version_id=id_b,
                          created_by="pytest-m1ru"))
        _svc.publish(s, id_b, user="pytest-m1ru", expected_revision=1)

    with pytest.raises(ApiError) as exc:
        _run_tx(_cycle)
    assert exc.value.code == "RULE-1003"


# ---------------------------------------------------------------- 回放

def test_replay_with_known_series(sessionmaker_) -> None:
    code = _code()
    body = {
        "code": code, "version": 1, "enabled": True,
        "scope": {"environment": "production"},
        "trigger": {"event_type": "test_anchor"},
        "conditions": {"all": [
            {"metric": None, "operator": "gte", "value": 90,
             "duration_s": 300, "min_coverage_ratio": 0.8, "max_sample_gap_s": 90},
        ]},
        "conclusion": {"code": "test_pressure", "severity": "high"},
        "evidence": {"required": ["anchor_alert", "symptom_alert"]},
    }
    metric_name = f"testmt.{uuid.uuid4().hex[:10]}"

    def _flow(s):
        md = MetricDefinition(
            name=metric_name, unit="percent", sample_period_s=60,
            source_type="CONNECTOR", aggregation="AVG", missing_policy="UNKNOWN",
            created_by="pytest-m1ru",
        )
        s.add(md)
        s.flush()
        body["conditions"]["all"][0]["metric"] = metric_name
        draft = _svc.save_draft(s, body, user="pytest-m1ru")
        _svc.publish(s, draft["rule_version_id"], user="pytest-m1ru", expected_revision=1)
        base = datetime.now(UTC).replace(second=0, microsecond=0)
        samples = [
            {"metric_id": md.metric_id, "asset_id": 990001,
             "ts": base + timedelta(seconds=60 * i), "value": 95.0,
             "source_batch": f"TESTRU-{uuid.uuid4().hex[:6]}"}
            for i in range(6)
        ]
        MetricService().ingest_samples(s, samples)
        return draft["rule_version_id"], base

    rv_id, base = _run_tx(_flow)
    out = _run_tx(lambda s: _svc.replay(
        s, rv_id, start=base, end=base + timedelta(seconds=360), asset_id=990001))
    assert out["verdict"] == "TRUE"
    assert out["conclusion"] == "SUSPECTED"
    assert out["create_ticket_intent"] is True
    assert out["differs_from_baseline"] is False

    # 窗口外回放（无数据）→ UNKNOWN + missing_evidence，不当 FALSE
    out2 = _run_tx(lambda s: _svc.replay(
        s, rv_id, start=base + timedelta(days=10), end=base + timedelta(days=10, seconds=360),
        asset_id=990001))
    assert out2["verdict"] == "UNKNOWN"
    assert out2["missing_evidence"]


# ---------------------------------------------------------------- YAML 导入

def test_import_yaml_ok_and_bad(sessionmaker_) -> None:
    body = _frozen_body()
    text = yaml.safe_dump(body, allow_unicode=True)
    out = _run_tx(lambda s: _svc.import_yaml(s, text, user="pytest-m1ru"))
    assert out["imported"] is True and out["status"] == "DRAFT"
    assert out["validation_issues"] == []

    with pytest.raises(ApiError) as exc:
        _run_tx(lambda s: _svc.import_yaml(s, "code: [unclosed", user="pytest-m1ru"))
    assert exc.value.code == "COMMON-0422"


# ---------------------------------------------------------------- 删除

def test_delete_draft_cascades_set_and_published_guard() -> None:
    """草稿可删且空规则集级联；已发布先停用才能删。"""
    draft = _run_tx(lambda s: _draft(s, _code()))
    rv_id = draft["rule_version_id"]
    rule_set_id = _run_tx(lambda s: s.get(RuleVersion, rv_id).rule_set_id)

    out = _run_tx(lambda s: _svc.delete_version(s, rv_id, user="pytest-m1ru"))
    assert out["deleted"] is True
    assert out["rule_set_deleted"] is True
    assert _run_tx(lambda s: s.get(RuleVersion, rv_id)) is None
    assert _run_tx(lambda s: s.get(RuleSet, rule_set_id)) is None

    published = _run_tx(lambda s: _draft(s, _code()))
    pub_id = published["rule_version_id"]
    _run_tx(lambda s: _svc.publish(
        s, pub_id, user="pytest-m1ru", expected_revision=1))
    with pytest.raises(ApiError) as exc:
        _run_tx(lambda s: _svc.delete_version(s, pub_id, user="pytest-m1ru"))
    assert exc.value.code == "COMMON-1409"
    assert exc.value.details["reason"] == "published_must_disable"
