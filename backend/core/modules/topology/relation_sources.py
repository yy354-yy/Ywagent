"""图谱关系接入（M4-21）：把库表/接口返回的“起点-终点-关系”行映射成图谱边。

设计取舍：
- 不爬外键、不猜结构：由用户选字段（from/to/type），平台只做校验与投影；
- 只读业务数据：每次预览/构建实时取数，最多 500 行，不落平台库；
- 复用现有构建链路：生成与 YAML 同构的 assets/relations 规格后交给
  TopologyService.import_spec，发布、回滚、批次隔离语义不变。
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select

from backend.core.infrastructure.neo4j.adapter import NODE_LABELS, RELATION_TYPES
from backend.core.modules.asset.service import AssetService
from backend.core.modules.audit.service import record
from backend.core.modules.datasource.service import (
    DataSourceService,
    _execute_table_query,
    _guard,
    _rows_from_payload,
    mask_row,
    validate_template_definition,
)
from backend.core.modules.topology.models import GraphRelationSource
from backend.core.modules.topology.service import TopologyService
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.persistence.base import (
    current_session,
    guarded_update,
    transactional,
)

DEFAULT_LIMIT = 200
MAX_LIMIT = 500
HTTP_TIMEOUT_S = 10.0
RELATION_TABLE_TIMEOUT_S = 10
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
ENV_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SOURCE_TYPE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
STATUSES = ("ACTIVE", "DISABLED")
MAX_ISSUES = 20


def _session() -> Any:
    session = current_session()
    if session is None:
        raise RuntimeError("GraphRelationSourceService 需在 @transactional 上下文中调用")
    return session


def _invalid(field: str, reason: str) -> ApiError:
    return ApiError("COMMON-0422", details={"field": field, "reason": reason})


def _ident(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not IDENT_RE.match(text):
        raise _invalid(field, "invalid_identifier")
    return text


def normalize_mapping(raw: dict[str, Any] | None) -> dict[str, Any]:
    """校验并归一化字段映射（保存时执行，预览/构建不再重复猜）。"""
    if not isinstance(raw, dict):
        raise _invalid("mapping_json", "must_be_object")
    from_field = _ident(raw.get("from_field"), "mapping_json.from_field")
    to_field = _ident(raw.get("to_field"), "mapping_json.to_field")
    if from_field == to_field:
        raise _invalid("mapping_json", "from_to_must_differ")

    type_field = raw.get("type_field")
    if type_field:
        type_field = _ident(type_field, "mapping_json.type_field")
        rel_type = ""
    else:
        rel_type = str(raw.get("type") or "").strip().upper()
        if rel_type not in RELATION_TYPES:
            raise _invalid("mapping_json.type",
                           f"not_in_whitelist:{raw.get('type')}")

    asset_type = str(raw.get("asset_type") or "Service").strip()
    if asset_type not in NODE_LABELS:
        raise _invalid("mapping_json.asset_type", f"not_in_first_six:{asset_type}")
    asset_type_field = raw.get("asset_type_field")
    if asset_type_field:
        asset_type_field = _ident(asset_type_field, "mapping_json.asset_type_field")

    environment = str(raw.get("environment") or "default").strip() or "default"
    if not ENV_RE.match(environment):
        raise _invalid("mapping_json.environment", "invalid")
    source_type = str(raw.get("source_type") or "relation_source").strip()
    if not SOURCE_TYPE_RE.match(source_type):
        raise _invalid("mapping_json.source_type", "invalid")

    mapping = {
        "from_field": from_field,
        "to_field": to_field,
        "type": rel_type,
        "type_field": type_field,
        "asset_type": asset_type,
        "asset_type_field": asset_type_field,
        "environment": environment,
        "source_type": source_type,
    }
    for key in ("from_name_field", "to_name_field"):
        if raw.get(key):
            mapping[key] = _ident(raw.get(key), f"mapping_json.{key}")
        else:
            mapping[key] = None
    return mapping


def _normalize_config(ds: Any, raw: dict[str, Any] | None) -> dict[str, Any]:
    """按数据源类型校验取数配置；不在此处访问目标库。"""
    if not isinstance(raw, dict):
        raise _invalid("config_json", "must_be_object")
    limit = int(raw.get("limit") or DEFAULT_LIMIT)
    if not 1 <= limit <= MAX_LIMIT:
        raise _invalid("config_json.limit", f"allowed:[1,{MAX_LIMIT}]")
    if str(ds.type) == "TABLE":
        table = str(raw.get("table") or "").strip()
        sql_text = str(raw.get("sql_text") or "").strip()
        if not table and not sql_text:
            raise _invalid("config_json", "table_or_sql_text_required")
        if table:
            parts = table.split(".")
            if len(parts) not in (1, 2) or any(not IDENT_RE.match(p) for p in parts):
                raise _invalid("config_json.table", "invalid_table_name")
        if sql_text:
            validate_template_definition(sql_text, {})
        return {"table": table, "sql_text": sql_text, "limit": limit}
    if str(ds.type) == "HTTP":
        url = str(raw.get("url") or "").strip()
        row_path = str(raw.get("row_path") or "").strip()
        if url and not url.lower().startswith(("http://", "https://")):
            raise _invalid("config_json.url", "must_be_http_url")
        return {"url": url, "row_path": row_path, "limit": limit}
    raise _invalid("datasource_id", "unsupported_datasource_type")


def _quoted_table(table: str) -> str:
    return ".".join(f'"{p}"' for p in table.split("."))


def _fetch_rows(ds: Any, config: dict[str, Any]) -> tuple[list[str], list[dict], bool]:
    """只读取数：TABLE 走只读查询，HTTP 走受控出站 GET；返回 (列, 行, 是否截断)。"""
    limit = int(config.get("limit") or DEFAULT_LIMIT)
    if str(ds.type) == "TABLE":
        sql_text = str(config.get("sql_text") or "").strip()
        if not sql_text:
            sql_text = f"SELECT * FROM {_quoted_table(str(config['table']))} LIMIT {limit}"
        raw = _execute_table_query(
            ds, sql_text, [], RELATION_TABLE_TIMEOUT_S, limit)
        return list(raw["columns"]), list(raw["rows"]), bool(raw.get("truncated"))

    params = ds.params_json or {}
    url = str(config.get("url") or params.get("url") or "")
    if not url:
        raise _invalid("config_json.url", "required")
    row_path = str(config.get("row_path") or params.get("row_path") or "") or None
    try:
        with _guard().client(purpose=ds.egress_purpose or "DATASOURCE",
                             timeout_s=HTTP_TIMEOUT_S) as client:
            resp = client.get(url)
        if not 200 <= resp.status_code < 300:
            raise ApiError("DS-1002", details={"reason": f"non-2xx:{resp.status_code}"})
        payload = resp.json()
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 细节不外泄
        raise ApiError("DS-1002", details={"reason": type(exc).__name__}) from exc
    rows = _rows_from_payload(payload, row_path)[:limit]
    columns = sorted({str(k) for row in rows for k in row})
    return columns, rows, len(rows) >= limit


def build_graph_spec(
    rows: list[dict], mapping: dict[str, Any],
) -> dict[str, Any]:
    """纯函数：行 → assets/relations 规格（可在单测中直接验证）。

    - 起点/终点为空 → 跳过并记一条 issue（最多 MAX_ISSUES 条）；
    - 关系类型按 type_field 取行内值，非法值跳过；
    - 资产类型按 asset_type_field 覆盖，非法值跳过；
    - 同 (from,to,type) 去重，重复计数进 summary。
    """
    assets: dict[tuple[str, str], dict[str, Any]] = {}
    relations: dict[tuple[str, str, str], dict[str, Any]] = {}
    issues: list[dict[str, Any]] = []
    skipped = 0
    duplicates = 0
    env = str(mapping.get("environment") or "default")

    def _issue(index: int, reason: str, detail: str = "") -> None:
        if len(issues) < MAX_ISSUES:
            issues.append({
                "code": "RELATION-ROW-SKIPPED",
                "path": f"rows[{index}]",
                "message": f"{reason}{(':' + detail) if detail else ''}",
                "level": "warning",
            })

    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            skipped += 1
            _issue(index, "行不是对象")
            continue
        frm = str(row.get(mapping["from_field"]) or "").strip()
        to = str(row.get(mapping["to_field"]) or "").strip()
        if not frm or not to:
            skipped += 1
            _issue(index, "起点或终点为空")
            continue
        rel_type = (
            str(row.get(mapping["type_field"]) or "").strip().upper()
            if mapping.get("type_field") else str(mapping.get("type") or "")
        )
        if rel_type not in RELATION_TYPES:
            skipped += 1
            _issue(index, "关系类型不在白名单", rel_type)
            continue
        asset_type = str(mapping.get("asset_type") or "Service")
        if mapping.get("asset_type_field"):
            asset_type = str(row.get(mapping["asset_type_field"]) or "").strip()
        if asset_type not in NODE_LABELS:
            skipped += 1
            _issue(index, "资产类型不在首期六类", asset_type)
            continue

        for side, key, name_field in (
            ("from", frm, mapping.get("from_name_field")),
            ("to", to, mapping.get("to_name_field")),
        ):
            name = str(row.get(name_field) or key).strip() if name_field else key
            assets.setdefault((key, env), {
                "asset_type": asset_type,
                "name": name or key,
                "source_type": mapping.get("source_type") or "relation_source",
                "external_key": key,
                "environment": env,
            })
        rel_key = (frm, to, rel_type)
        if rel_key in relations:
            duplicates += 1
            continue
        relations[rel_key] = {
            "type": rel_type, "from": frm, "to": to, "environment": env,
        }

    return {
        "assets": list(assets.values()),
        "relations": list(relations.values()),
        "issues": issues,
        "summary": {
            "rows_read": len(rows),
            "asset_count": len(assets),
            "relation_count": len(relations),
            "skipped_rows": skipped,
            "duplicate_relations": duplicates,
            "issue_count": len(issues),
        },
    }


class GraphRelationSourceService:
    """关系来源的配置 CRUD + 预览 + 一键构建。"""

    # ------------------------------------------------------------ CRUD
    @transactional()
    def list_sources(self) -> list[dict]:
        session = _session()
        rows = session.execute(
            select(GraphRelationSource).order_by(GraphRelationSource.relation_source_id)
        ).scalars().all()
        return [self._view(row) for row in rows]

    @transactional()
    def get_source(self, relation_source_id: int) -> dict:
        return self._view(self._get(_session(), relation_source_id))

    @transactional()
    def create_source(
        self, *, name: str, datasource_id: int, config: dict, mapping: dict,
        status: str = "ACTIVE", operator: str = "system",
    ) -> dict:
        session = _session()
        name = self._name(name)
        status = self._status(status)
        self._ensure_unique(session, name)
        ds = DataSourceService.get(session, int(datasource_id))
        self._ensure_datasource_usable(ds)
        row = GraphRelationSource(
            public_id=new_public_id(), name=name,
            datasource_id=int(datasource_id), kind=str(ds.type),
            config_json=_normalize_config(ds, config),
            mapping_json=normalize_mapping(mapping),
            status=status, created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        self._audit(session, "graph_relation_source_create", row, operator,
                    {"datasource_id": int(datasource_id)})
        return self._view(row)

    @transactional()
    def update_source(
        self, relation_source_id: int, *, values: dict,
        expected_revision: int, operator: str = "system",
    ) -> dict:
        session = _session()
        row = self._get(session, relation_source_id)
        allowed: dict[str, Any] = {}
        if values.get("name") is not None:
            allowed["name"] = self._name(values["name"])
            self._ensure_unique(session, allowed["name"], exclude_id=row.relation_source_id)
        datasource_id = int(values.get("datasource_id") or row.datasource_id)
        ds = DataSourceService.get(session, datasource_id)
        self._ensure_datasource_usable(ds)
        if values.get("config_json") is not None:
            allowed["config_json"] = _normalize_config(ds, values["config_json"])
        if values.get("mapping_json") is not None:
            allowed["mapping_json"] = normalize_mapping(values["mapping_json"])
        if values.get("status") is not None:
            allowed["status"] = self._status(values["status"])
        if int(datasource_id) != int(row.datasource_id):
            allowed["datasource_id"] = int(datasource_id)
            allowed["kind"] = str(ds.type)
        if not allowed:
            return self._view(row)
        guarded_update(session, GraphRelationSource, int(row.relation_source_id),
                       int(expected_revision), allowed)
        self._audit(session, "graph_relation_source_update", row, operator,
                    {"fields": sorted(allowed)})
        session.flush()
        return self._view(self._get(session, relation_source_id))

    @transactional()
    def delete_source(self, relation_source_id: int, *,
                      operator: str = "system") -> None:
        session = _session()
        row = self._get(session, relation_source_id)
        self._audit(session, "graph_relation_source_delete", row, operator,
                    {"name": row.name})
        session.delete(row)
        session.flush()

    # ------------------------------------------------------------ 预览 / 构建
    @transactional()
    def preview(self, relation_source_id: int) -> dict:
        return self._preview_in_session(_session(), self._get(
            _session(), relation_source_id), persist_audit=False)

    @transactional()
    def preview_draft(
        self, *, datasource_id: int, config: dict, mapping: dict,
        name: str = "草稿",
    ) -> dict:
        """未保存预览：用当前表单参数实时取数，不落库（先预览再保存）。"""
        session = _session()
        ds = DataSourceService.get(session, int(datasource_id))
        self._ensure_datasource_usable(ds)
        row = GraphRelationSource(
            relation_source_id=0, public_id="draft", name=str(name or "草稿")[:128],
            datasource_id=int(datasource_id), kind=str(ds.type),
            config_json=_normalize_config(ds, config),
            mapping_json=normalize_mapping(mapping),
            status="ACTIVE", revision=1, created_by="draft", updated_by="draft",
        )
        return self._preview_in_session(session, row, persist_audit=False)

    @transactional()
    def build(self, relation_source_id: int, *, publish: bool = False,
              operator: str = "system") -> dict:
        session = _session()
        row = self._get(session, relation_source_id)
        preview = self._preview_in_session(session, row, persist_audit=True,
                                           operator=operator)
        if not preview["ready_to_build"]:
            raise ApiError("COMMON-0422", details={
                "reason": "relation_preview_not_ready",
                "issue_count": preview["summary"]["issue_count"],
                "relation_count": preview["summary"]["relation_count"],
            })
        doc = {"assets": preview["assets"], "relations": preview["relations"]}
        result = TopologyService().import_spec(
            doc, publish=publish, operator=operator)
        return {**result, "relation_source": self._view(row),
                "relation_summary": preview["summary"]}

    # ------------------------------------------------------------ 内部
    def _preview_in_session(
        self, session: Any, row: GraphRelationSource, *,
        persist_audit: bool, operator: str = "system",
    ) -> dict:
        ds = DataSourceService.get(session, int(row.datasource_id))
        self._ensure_datasource_usable(ds)
        columns, rows, truncated = _fetch_rows(ds, row.config_json or {})
        spec = build_graph_spec(rows, row.mapping_json or {})
        asset_service = AssetService()
        assets_view: list[dict[str, Any]] = []
        for item in spec["assets"]:
            existing = asset_service.find_asset(
                str(item["source_type"]), str(item["external_key"]),
                environment=str(item["environment"]))
            assets_view.append({
                **item,
                "matched": existing is not None,
                "asset_id": int(existing["asset_id"]) if existing else None,
                "action": "REUSE" if existing else "NEW",
            })
        summary = dict(spec["summary"])
        summary["matched_count"] = sum(1 for a in assets_view if a["matched"])
        summary["new_count"] = len(assets_view) - summary["matched_count"]
        issues = list(spec["issues"])
        if truncated:
            # 只读了前 limit 行：图谱边可能不完整，必须显式提示（不静默截断）
            issues.append({
                "code": "RELATION-TRUNCATED", "path": "rows",
                "message": f"数据源行数超过读取上限，本次仅读取前 {len(rows)} 行，"
                           "生成的图谱关系可能不完整",
                "level": "warning",
            })
            summary["truncated"] = True
        if not spec["relations"]:
            issues.append({
                "code": "RELATION-EMPTY", "path": "relations",
                "message": "没有生成任何关系，请检查字段映射或表数据",
                "level": "error",
            })
        ready = bool(spec["relations"]) and not any(
            i.get("level") == "error" for i in issues)
        result = {
            "relation_source_id": int(row.relation_source_id),
            "name": row.name,
            "kind": row.kind,
            "datasource_id": int(row.datasource_id),
            "columns": columns,
            "sample_rows": [mask_row(r) for r in rows[:10]],
            "assets": assets_view,
            "relations": spec["relations"],
            "summary": summary,
            "issues": issues,
            "ready_to_build": ready,
        }
        if persist_audit:
            self._audit(session, "graph_relation_source_preview", row, operator,
                        {"rows": summary["rows_read"],
                         "relations": summary["relation_count"]})
        return result

    @staticmethod
    def _ensure_datasource_usable(ds: Any) -> None:
        if str(ds.status) != "ACTIVE":
            raise _invalid("datasource_id", "datasource_not_active")
        if str(ds.type) not in ("TABLE", "HTTP"):
            raise _invalid("datasource_id", "must_be_table_or_http")

    @staticmethod
    def _name(value: Any) -> str:
        name = str(value or "").strip()
        if not 1 <= len(name) <= 128:
            raise _invalid("name", "length_1_128")
        return name

    @staticmethod
    def _status(value: Any) -> str:
        status = str(value or "").strip().upper()
        if status not in STATUSES:
            raise _invalid("status", f"allowed:{list(STATUSES)}")
        return status

    @staticmethod
    def _ensure_unique(session: Any, name: str,
                       exclude_id: int | None = None) -> None:
        stmt = select(func.count()).select_from(GraphRelationSource).where(
            GraphRelationSource.name == name)
        if exclude_id is not None:
            stmt = stmt.where(
                GraphRelationSource.relation_source_id != int(exclude_id))
        if int(session.execute(stmt).scalar_one()) > 0:
            raise ApiError("COMMON-0409", details={
                "resource": "graph_relation_source", "reason": "name_exists",
                "name": name})

    @staticmethod
    def _get(session: Any, relation_source_id: int) -> GraphRelationSource:
        row = session.get(GraphRelationSource, int(relation_source_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "relation_source_id": int(relation_source_id)})
        return row

    @staticmethod
    def _audit(session: Any, event_code: str, row: GraphRelationSource,
               operator: str, detail: dict[str, Any]) -> None:
        record(
            session, event_code=event_code,
            subject_type="GRAPH_SOURCE", subject_id=row.public_id,
            object_type="graph_relation_source",
            object_id=str(row.relation_source_id),
            detail=detail, created_by=operator,
        )

    @staticmethod
    def _view(row: GraphRelationSource) -> dict[str, Any]:
        return {
            "relation_source_id": int(row.relation_source_id),
            "public_id": row.public_id,
            "name": row.name,
            "datasource_id": int(row.datasource_id),
            "kind": row.kind,
            "config_json": dict(row.config_json or {}),
            "mapping_json": dict(row.mapping_json or {}),
            "status": row.status,
            "revision": int(row.revision),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "created_by": row.created_by,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "updated_by": row.updated_by,
        }


__all__ = [
    "GraphRelationSourceService",
    "build_graph_spec",
    "normalize_mapping",
]
