"""M4-21 图谱关系接入：字段映射、行→边投影、CRUD 与预览。

覆盖：
- normalize_mapping 的关系/资产类型白名单与必填校验；
- build_graph_spec 的跳过/去重/行内类型覆盖；
- 关系来源 CRUD（真金仓库，前缀 TESTM4RS）；
- 预览只读（取数用桩，不连业务库）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.core.modules.datasource.models import Datasource
from backend.core.modules.topology import relation_sources as rs
from backend.core.modules.topology.relation_sources import (
    GraphRelationSourceService,
    build_graph_spec,
    normalize_mapping,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m4rs"


def _run(fn):
    @transactional()
    def _inner():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _inner()


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    from backend.shared.persistence.base import _get_default_sessionmaker

    sm = _get_default_sessionmaker()
    with sm() as s, s.begin():
        s.execute(text(
            "DELETE FROM graph_relation_source WHERE created_by = :op"), {"op": OPERATOR})
        s.execute(text(
            "DELETE FROM datasource WHERE created_by = :op"), {"op": OPERATOR})


def _mk_ds(db) -> int:
    ds = Datasource(
        public_id="TESTM4RS" + uuid.uuid4().hex[:17],
        name=f"TESTM4RS-{uuid.uuid4().hex[:10]}",
        type="TABLE",
        params_json={"driver": "postgresql", "host": "127.0.0.1",
                     "port": 1, "database": "demo", "user": "demo"},
        egress_purpose="DATASOURCE", status="ACTIVE", created_by=OPERATOR,
    )
    db.add(ds)
    db.flush()
    return int(ds.datasource_id)


def _mapping(**over):
    base = {
        "from_field": "src", "to_field": "dst", "type": "DEPENDS_ON",
        "asset_type": "Service", "environment": "production",
        "source_type": "cmdb",
    }
    base.update(over)
    return base


# ---------------------------------------------------------------- 纯函数
def test_normalize_mapping_defaults_and_uppercase() -> None:
    out = normalize_mapping({"from_field": "src", "to_field": "dst",
                             "type": "depends_on"})
    assert out["type"] == "DEPENDS_ON"
    assert out["asset_type"] == "Service"
    assert out["environment"] == "default"
    assert out["source_type"] == "relation_source"


@pytest.mark.parametrize("mapping,field", [
    ({"from_field": "a"}, "mapping_json.to_field"),
    ({"from_field": "a", "to_field": "a", "type": "DEPENDS_ON"},
     "mapping_json"),
    ({"from_field": "a", "to_field": "b", "type": "NOT_A_REL"}, "mapping_json.type"),
    ({"from_field": "a", "to_field": "b", "type": "DEPENDS_ON",
      "asset_type": "Table"}, "mapping_json.asset_type"),
    ({"from_field": "a b", "to_field": "b", "type": "DEPENDS_ON"},
     "mapping_json.from_field"),
])
def test_normalize_mapping_rejects(mapping: dict, field: str) -> None:
    with pytest.raises(ApiError) as exc:
        normalize_mapping(mapping)
    assert exc.value.details.get("field") == field


def test_build_graph_spec_maps_dedupes_and_skips() -> None:
    rows = [
        {"src": "order-api", "dst": "order-db"},
        {"src": "order-api", "dst": "order-db"},
        {"src": "", "dst": "x"},
        {"src": "a", "dst": "b"},
    ]
    mapping = normalize_mapping(_mapping())
    spec = build_graph_spec(rows, mapping)
    assert [r["type"] for r in spec["relations"]] == ["DEPENDS_ON", "DEPENDS_ON"]
    assert spec["summary"]["relation_count"] == 2
    assert spec["summary"]["skipped_rows"] == 1
    assert spec["summary"]["duplicate_relations"] == 1
    assert {a["external_key"] for a in spec["assets"]} == {
        "order-api", "order-db", "a", "b"}


def test_build_graph_spec_row_type_field() -> None:
    rows = [
        {"src": "a", "dst": "b", "rel": "CALLS"},
        {"src": "x", "dst": "y", "rel": "NOT_ALLOWED"},
        {"src": "x", "dst": "y"},
    ]
    mapping = normalize_mapping(_mapping(type_field="rel", type=""))
    spec = build_graph_spec(rows, mapping)
    assert [r["type"] for r in spec["relations"]] == ["CALLS"]
    assert spec["summary"]["skipped_rows"] == 2
    assert {a["external_key"] for a in spec["assets"]} == {"a", "b"}


def test_build_graph_spec_empty_rows() -> None:
    spec = build_graph_spec([], normalize_mapping(_mapping()))
    assert spec["relations"] == []
    assert spec["assets"] == []


# ---------------------------------------------------------------- CRUD / 预览
def test_relation_source_crud_and_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    def scenario(db):
        ds_id = _mk_ds(db)
        svc = GraphRelationSourceService()
        created = svc.create_source(
            name="TESTM4RS-cmdb", datasource_id=ds_id,
            config={"table": "public.cmdb_dep", "limit": 100},
            mapping=_mapping(), operator=OPERATOR)
        assert created["kind"] == "TABLE"
        assert created["revision"] == 1

        monkeypatch.setattr(rs, "_fetch_rows", lambda ds, cfg: (
            ["src", "dst"],
            [{"src": "order-api", "dst": "order-db"},
             {"src": "order-api", "dst": "cache"}],
            False,
        ))
        preview = svc.preview(created["relation_source_id"])
        assert preview["ready_to_build"] is True
        assert preview["summary"]["relation_count"] == 2
        assert preview["summary"]["rows_read"] == 2
        assert all(isinstance(a["object_id"], int) and a["object_id"] > 0
               for a in preview["assets"])

        # 截断透传：truncated=True → RELATION-TRUNCATED warning + summary.truncated
        monkeypatch.setattr(rs, "_fetch_rows", lambda ds, cfg: (
            ["src", "dst"],
            [{"src": "order-api", "dst": "order-db"}],
            True,
        ))
        preview_trunc = svc.preview(created["relation_source_id"])
        assert any(i["code"] == "RELATION-TRUNCATED" for i in preview_trunc["issues"])
        assert preview_trunc["summary"].get("truncated") is True

        updated = svc.update_source(
            created["relation_source_id"],
            values={"name": "TESTM4RS-cmdb-2"}, expected_revision=1,
            operator=OPERATOR)
        assert updated["name"] == "TESTM4RS-cmdb-2"
        assert updated["revision"] == 2

        svc.delete_source(created["relation_source_id"], operator=OPERATOR)
        with pytest.raises(ApiError):
            svc.get_source(created["relation_source_id"])
        return True

    assert _run(scenario) is True


def test_relation_source_rejects_object_datasource() -> None:
    def scenario(db):
        ds = Datasource(
            public_id="TESTM4RS" + uuid.uuid4().hex[:17],
            name=f"TESTM4RS-obj-{uuid.uuid4().hex[:8]}", type="OBJECT",
            params_json={"endpoint": "http://127.0.0.1:9000"},
            egress_purpose="DATASOURCE", status="ACTIVE", created_by=OPERATOR)
        db.add(ds)
        db.flush()
        with pytest.raises(ApiError) as exc:
            GraphRelationSourceService().create_source(
                name="TESTM4RS-obj", datasource_id=int(ds.datasource_id),
                config={}, mapping=_mapping(), operator=OPERATOR)
        assert exc.value.details.get("reason") == "must_be_table_or_http"
        return True

    assert _run(scenario) is True
