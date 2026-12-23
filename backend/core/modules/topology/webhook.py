# -*- coding: utf-8 -*-
"""图谱推送接入服务（M4-82）：每个上游一种格式映射的 webhook 配置与载荷处理。

- 配置：名称 + code（推送 URL 路径段）+ 令牌 + 映射（行提取路径、
  起点字段、终点字段、关系类型字段/默认、资产类型、环境）+ 发布模式；
- 载荷：上游推任意 JSON——数组、嵌套对象、单对象都接受，
  行提取按配置的 path（点分路径）定位，未配置时自动找第一个对象数组；
- 映射复用 relation_sources.build_graph_spec（行→assets/relations 规格的
  同一份实现），构建/校验/发布/回滚语义与手工导入完全一致。
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from sqlalchemy import select

from backend.core.modules.audit.service import record
from backend.core.modules.topology.models import GraphWebhookSource
from backend.core.modules.topology.relation_sources import build_graph_spec
from backend.core.modules.topology.service import TopologyService
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.persistence.base import current_session, transactional

_MAX_ROWS = 500


class GraphWebhookService:
    """graph_webhook_source 的配置管理与载荷摄取。"""

    # ------------------------------------------------------------ 配置管理
    @staticmethod
    def list_webhooks(session: Any) -> list[dict]:
        rows = session.execute(
            select(GraphWebhookSource).order_by(GraphWebhookSource.webhook_source_id)).scalars().all()
        return [GraphWebhookService._view(r) for r in rows]

    @staticmethod
    def create_webhook(session: Any, *, name: str, code: str, mapping: dict,
                       publish: bool = False, operator: str = "api") -> dict:
        code = code.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", code):
            raise ApiError("COMMON-0422", details={
                "field": "code", "reason": "must_be_slug"})
        exists = session.execute(
            select(GraphWebhookSource).where(GraphWebhookSource.code == code)).scalar_one_or_none()
        if exists is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "graph_webhook", "reason": "code_taken"})
        token = secrets.token_urlsafe(32)
        row = GraphWebhookSource(
            public_id=new_public_id(), name=name.strip(), code=code,
            token=token, mapping_json=mapping or {}, publish=bool(publish),
            created_by=operator, updated_by=operator)
        session.add(row)
        session.flush()
        return GraphWebhookService._view(row, include_token=True)

    @staticmethod
    def delete_webhook(session: Any, webhook_source_id: int, *,
                       operator: str = "api") -> None:
        row = session.get(GraphWebhookSource, int(webhook_source_id))
        if row is not None:
            session.delete(row)

    # ------------------------------------------------------------ 载荷摄取
    @staticmethod
    @transactional()
    def ingest(code: str, token: str, payload: Any, *,
               publish_override: bool | None = None) -> dict:
        from datetime import datetime, timezone

        session = current_session()
        assert session is not None
        row = session.execute(
            select(GraphWebhookSource).where(GraphWebhookSource.code == code.strip().lower())
        ).scalar_one_or_none()
        if row is None or row.status != "ACTIVE":
            raise ApiError("COMMON-0404", details={
                "resource": "graph_webhook", "reason": "unknown_code"})
        if not secrets.compare_digest(str(row.token), str(token)):
            raise ApiError("AUTH-1003", details={"reason": "bad_source_token"})

        mapping = dict(row.mapping_json or {})
        if not mapping.get("from_field") or not mapping.get("to_field"):
            # 映射未配置：把最近一次推送存下来当样例，等管理员配置
            row.last_payload_json = payload if isinstance(payload, dict) else {"_root": payload}
            return {"status": "pending_mapping",
                    "hint": "映射未配置，本次载荷已存为样例；请在平台「配置映射」中完成设置"}

        rows = GraphWebhookService._extract_rows(payload, mapping)
        spec = build_graph_spec(rows, mapping)
        publish = (publish_override if publish_override is not None
                   else bool(row.publish))
        result = TopologyService().import_spec(
            {"assets": spec["assets"], "relations": spec["relations"]},
            publish=publish, operator=f"webhook:{code}")
        record(
            session,
            event_code="graph_webhook_ingest",
            subject_type="GRAPH_WEBHOOK", subject_id=code,
            result="SUCCESS", detail={
                "rows": len(rows), "relations": len(spec["relations"]),
                "published": publish,
            },
            created_by=f"webhook:{code}",
        )
        row.updated_at = datetime.now(timezone.utc)
        row.updated_by = f"webhook:{code}"
        return {**result, "rows_read": len(rows),
                "relation_count": len(spec["relations"]),
                "published": publish}

    # ------------------------------------------------------------ AI 识别
    @staticmethod
    def suggest_mapping(sample: Any) -> dict:
        """LLM 分析样例载荷 → 建议字段映射（人工确认后才应用）。"""
        import json as _json

        from backend.core.engines.model_gateway.engine import ModelGateway
        from backend.core.infrastructure.neo4j.adapter import (
            NODE_LABELS,
            RELATION_TYPES,
        )

        if isinstance(sample, str):
            try:
                sample = _json.loads(sample)
            except _json.JSONDecodeError:
                raise ApiError("COMMON-0422", details={
                    "field": "sample", "reason": "invalid_json"})
        payload_text = _json.dumps(sample, ensure_ascii=False, default=str)[:2500]

        prompt = (
            "你是运维平台的配置映射助手。上游系统推送了一段 JSON 数据，"
            "平台需要把它转换成拓扑关系图：每行数据表示 起点 --关系--> 终点。\n"
            f"数据样例：\n{payload_text}\n\n"
            "可选关系类型（白名单）：DEPENDS_ON(依赖)、CALLS(调用)、"
            "DEPLOYED_ON(部署于)、CONTAINS(包含)、CONNECTS_TO(连接)。\n"
            "可选对象类型（白名单）：BusinessSystem(业务系统)、Application(应用)、"
            "Service(服务)、Host(主机)、DatabaseInstance(数据库)、Middleware(中间件)。\n"
            "请分析样例结构，推断字段映射，只返回严格 JSON（不要 markdown、不要解释）：\n"
            '{"path":"嵌套数组在对象里的点分路径，根数组则空字符串",'
            '"from_field":"起点字段名","to_field":"终点字段名",'
            '"type_field":"关系类型字段名，没有则空字符串",'
            '"type":"默认关系类型","asset_type":"对象类型",'
            '"confidence":"high或medium或low","notes":"一句话中文推断依据"}'
        )

        gateway = ModelGateway()
        result = gateway.chat(
            [{"role": "user", "content": prompt}],
            max_tokens=4096, temperature=0)
        content = str(result.get("content") or "").strip()
        def _parse_json_objects(text: str) -> list[dict]:
            """提取文本里所有平衡的 JSON 对象（思考型模型：答案在思考文本之后）。"""
            import json as _json_mod

            found: list[str] = []
            depth = 0
            start = None
            in_str = False
            esc = False
            for i, ch in enumerate(text):
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    if depth == 0:
                        start = i
                    depth += 1
                elif ch == "}":
                    if depth > 0 and start is not None:
                        depth -= 1
                        if depth == 0:
                            found.append(text[start:i + 1])
            out: list[dict] = []
            for cand in reversed(found):  # 答案通常在思考之后 → 从后往前取
                try:
                    obj = _json_mod.loads(cand)
                    if isinstance(obj, dict):
                        out.append(obj)
                except _json_mod.JSONDecodeError:
                    continue
            return out

        def _field(key: str, text: str) -> str:
            m = re.search('"' + key + r'"\s*:\s*"([^"]*)"', text)
            return m.group(1) if m else ""

        # 思考型模型（qwen3.6 等）会先输出推理文本再给答案：
        # 提取所有平衡 JSON 对象，跳过明显是"模板/说明"的对象，取最后一个有效的
        candidates = _parse_json_objects(content)
        suggestion = None
        for obj in reversed(candidates):
            values = [str(v) for v in obj.values() if isinstance(v, str)]
            if values and all(("字段名" in v or "路径" in v or "推断依据" in v
                               or "白名单" in v or "或medium" in v) for v in values):
                continue  # 模板回显，跳过
            suggestion = obj
            break
        if suggestion is None:
            # 兜底：逐字段正则（截断/无法配平时，模板字段按序在前多数完整）
            suggestion = {
                "path": _field("path", content),
                "from_field": _field("from_field", content),
                "to_field": _field("to_field", content),
                "type_field": _field("type_field", content),
                "type": _field("type", content) or "DEPENDS_ON",
                "asset_type": _field("asset_type", content) or "Service",
                "confidence": _field("confidence", content) or "low",
                "notes": _field("notes", content),
            }

        s_path = str(suggestion.get("path") or "").strip()
        s_from = str(suggestion.get("from_field") or "").strip()
        s_to = str(suggestion.get("to_field") or "").strip()
        s_type = str(suggestion.get("type") or "DEPENDS_ON").strip().upper()
        s_atype = str(suggestion.get("asset_type") or "Service").strip()
        if s_type not in RELATION_TYPES:
            s_type = "DEPENDS_ON"
        if s_atype not in NODE_LABELS:
            s_atype = "Service"

        # 用建议 path 重新提取行，验证字段真实存在
        field_union: set[str] = set()
        row_count = 0
        valid = False
        try:
            rows = GraphWebhookService._extract_rows(sample, {"path": s_path})
            field_union = {k for r in rows for k in r}
            row_count = len(rows)
            valid = bool(s_from and s_to
                         and s_from in field_union and s_to in field_union)
        except ApiError:
            valid = False

        return {
            "path": s_path, "from_field": s_from, "to_field": s_to,
            "type_field": str(suggestion.get("type_field") or ""),
            "type": s_type, "asset_type": s_atype,
            "confidence": str(suggestion.get("confidence") or "low"),
            "notes": str(suggestion.get("notes") or ""),
            "valid": valid, "fields": sorted(field_union), "rows": row_count,
        }

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _extract_rows(payload: Any, mapping: dict) -> list[dict]:
        """任意 JSON 载荷 → 行列表。

        - 根是数组 → 直接作为行；
        - 根是对象且配置了 path（点分路径，如 data.items）→ 按路径取；
        - 根是对象未配 path → 自动找第一个"对象数组"值；
        - 都没有 → 单对象当作一行。
        """

        def _is_row_list(v: Any) -> bool:
            return (isinstance(v, list) and bool(v)
                    and all(isinstance(x, dict) for x in v))

        if _is_row_list(payload):
            return payload[:_MAX_ROWS]
        if isinstance(payload, dict):
            path = str(mapping.get("path") or "").strip()
            if path:
                cur: Any = payload
                for part in path.split("."):
                    if isinstance(cur, dict):
                        cur = cur.get(part)
                    else:
                        cur = None
                    if cur is None:
                        break
                if _is_row_list(cur):
                    return cur[:_MAX_ROWS]
                raise ApiError("COMMON-0422", details={
                    "field": "payload", "reason": f"path_not_found:{path}"})
            # 自动探测：广度优先找第一个对象数组
            queue = [payload]
            while queue:
                cur = queue.pop(0)
                if isinstance(cur, dict):
                    for v in cur.values():
                        if _is_row_list(v):
                            return v[:_MAX_ROWS]
                        if isinstance(v, (dict, list)):
                            queue.append(v)
                elif isinstance(cur, list):
                    queue.extend(x for x in cur if isinstance(x, (dict, list)))
            if isinstance(payload, dict):
                return [payload]
        raise ApiError("COMMON-0422", details={
            "field": "payload", "reason": "cannot_extract_rows"})

    @staticmethod
    def last_payload(session: Any, webhook_source_id: int) -> Any:
        row = session.get(GraphWebhookSource, int(webhook_source_id))
        return row.last_payload_json if row is not None else None

    @staticmethod
    def update_mapping(session: Any, webhook_source_id: int, mapping: dict) -> dict:
        from datetime import datetime, timezone

        row = session.get(GraphWebhookSource, int(webhook_source_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "graph_webhook", "reason": "not_found"})
        if not mapping.get("from_field") or not mapping.get("to_field"):
            raise ApiError("COMMON-0422", details={
                "field": "mapping", "reason": "from_field/to_field_required"})
        row.mapping_json = mapping
        row.updated_at = datetime.now(timezone.utc)
        session.flush()
        return GraphWebhookService._view(row)

    @staticmethod
    def _view(row: GraphWebhookSource, *, include_token: bool = False) -> dict:
        view = {
            "webhookSourceId": int(row.webhook_source_id),
            "publicId": row.public_id,
            "name": row.name,
            "code": row.code,
            "mapping": row.mapping_json or {},
            "publish": bool(row.publish),
            "status": row.status,
            "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
        }
        if include_token:
            view["token"] = row.token
        return view
