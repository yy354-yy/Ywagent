"""清理 E2E 测试数据（TESTE2E*/TESTGW*/TEST* 前缀），默认只统计不删除。

用法（需服务停止写入更稳妥，或业务低峰执行）：
    python scripts/e2e_cleanup.py                 # dry-run，打印将删除的行数
    python scripts/e2e_cleanup.py --apply         # 实际删除（单事务）
    python scripts/e2e_cleanup.py --apply --keep-graph-builds   # 保留构建历史记录

口径：
- 只按显式前缀/外键关联删除，绝不整表清空；
- 无删除接口的对象（文档、事件、助手配置）通过 SQL 按 TESTE2E 前缀清理；
- 删除顺序：叶子 → 根，避免残留悬挂引用（本库多数关系表无物理外键）。
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DB_DSN = os.environ.get(
    "E2E_DB_DSN",
    "kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent")
PFX = "TEST%"

# (说明, SQL) —— 按依赖顺序排列；每条 SQL 必须自带前缀/子查询过滤
STEPS: list[tuple[str, str]] = [
    # ---- 告警 / 事件 ----
    ("事件复核记录", f"""
        DELETE FROM public.review_record WHERE incident_id IN (
            SELECT incident_id FROM public.incident WHERE title LIKE '{PFX}')"""),
    ("事件-告警关联", f"""
        DELETE FROM public.incident_alert WHERE incident_id IN (
            SELECT incident_id FROM public.incident WHERE title LIKE '{PFX}')"""),
    ("告警发作", f"""
        DELETE FROM public.alert_episode WHERE incident_id IN (
            SELECT incident_id FROM public.incident WHERE title LIKE '{PFX}')"""),
    ("告警投递待办", """
        DELETE FROM public.delivery_processing WHERE delivery_id IN (
            SELECT delivery_id FROM public.alert_delivery WHERE source_id IN (
                SELECT source_id FROM public.alert_source WHERE code LIKE 'TEST%'))"""),
    ("告警投递", """
        DELETE FROM public.alert_delivery WHERE source_id IN (
            SELECT source_id FROM public.alert_source WHERE code LIKE 'TEST%')"""),
    ("告警接收日志", """
        DELETE FROM public.alert_receive_log WHERE source_id IN (
            SELECT source_id FROM public.alert_source WHERE code LIKE 'TEST%')"""),
    ("事件", f"DELETE FROM public.incident WHERE title LIKE '{PFX}'"),
    ("告警来源", "DELETE FROM public.alert_source WHERE code LIKE 'TEST%'"),
    # ---- 对话 / 智能体（仅清理"引用过 TESTE2E 文档"的测试会话，避免误删真实对话）----
    ("测试会话状态", """
        DELETE FROM public.session_state WHERE session_id IN (
            SELECT DISTINCT session_id FROM public.message
            WHERE citations_json::text LIKE '%TESTE2E%')"""),
    ("测试会话运行", """
        DELETE FROM public.agent_run WHERE session_id IN (
            SELECT DISTINCT session_id FROM public.message
            WHERE citations_json::text LIKE '%TESTE2E%')"""),
    ("测试会话消息", """
        DELETE FROM public.message WHERE session_id IN (
            SELECT session_id FROM public.message
            WHERE citations_json::text LIKE '%TESTE2E%')"""),
    ("发布激活历史", """
        DELETE FROM public.release_activation_history WHERE release_id IN (
            SELECT release_id FROM public.release_record
            WHERE object_type = 'ASSISTANT' AND object_ref IN (
                SELECT cast(config_id AS varchar) FROM public.assistant_config
                WHERE name LIKE 'TEST%'))"""),
    ("测试发布指针", """
        DELETE FROM public.release_active_pointer WHERE release_id IN (
            SELECT release_id FROM public.release_record
            WHERE object_type = 'ASSISTANT' AND object_ref IN (
                SELECT cast(config_id AS varchar) FROM public.assistant_config
                WHERE name LIKE 'TEST%'))"""),
    ("发布快照", """
        DELETE FROM public.release_record
        WHERE object_type = 'ASSISTANT' AND object_ref IN (
            SELECT cast(config_id AS varchar) FROM public.assistant_config
            WHERE name LIKE 'TEST%')"""),
    ("助手配置", "DELETE FROM public.assistant_config WHERE name LIKE 'TEST%'"),
    ("工具集", "DELETE FROM public.tool_set WHERE name LIKE 'TEST%'"),
    ("资产范围", "DELETE FROM public.asset_scope WHERE name LIKE 'TEST%'"),
    # ---- 知识库 ----
    ("分段词项", """
        DELETE FROM public.chunk_term WHERE chunk_id IN (
            SELECT c.chunk_id FROM public.chunk c JOIN public.document_version v
              ON v.doc_version_id = c.document_version_id
            JOIN public.knowledge_document d ON d.doc_id = v.document_id
            WHERE d.title LIKE 'TEST%')"""),
    ("分段", """
        DELETE FROM public.chunk WHERE document_version_id IN (
            SELECT v.doc_version_id FROM public.document_version v
            JOIN public.knowledge_document d ON d.doc_id = v.document_id
            WHERE d.title LIKE 'TEST%')"""),
    ("任务尝试", """
        DELETE FROM public.job_attempt WHERE job_id IN (
            SELECT job_id FROM public.job WHERE business_key LIKE 'knowledge:%'
            AND cast(payload_json->>'doc_version_id' AS bigint) IN (
                SELECT v.doc_version_id FROM public.document_version v
                JOIN public.knowledge_document d ON d.doc_id = v.document_id
                WHERE d.title LIKE 'TEST%'))"""),
    ("任务记录", """
        DELETE FROM public.job WHERE business_key LIKE 'knowledge:%'
        AND cast(payload_json->>'doc_version_id' AS bigint) IN (
            SELECT v.doc_version_id FROM public.document_version v
            JOIN public.knowledge_document d ON d.doc_id = v.document_id
            WHERE d.title LIKE 'TEST%')"""),
    ("知识集成员", """
        DELETE FROM public.knowledge_set_member WHERE document_version_id IN (
            SELECT v.doc_version_id FROM public.document_version v
            JOIN public.knowledge_document d ON d.doc_id = v.document_id
            WHERE d.title LIKE 'TEST%') OR ks_id IN (
            SELECT ks_id FROM public.knowledge_set WHERE name LIKE 'TEST%')"""),
    ("文档版本", """
        DELETE FROM public.document_version WHERE document_id IN (
            SELECT doc_id FROM public.knowledge_document WHERE title LIKE 'TEST%')"""),
    ("知识文档", "DELETE FROM public.knowledge_document WHERE title LIKE 'TEST%'"),
    ("知识集", "DELETE FROM public.knowledge_set WHERE name LIKE 'TEST%'"),
    # ---- 图谱 ----
    ("Neo4j 连接配置", "DELETE FROM public.graph_connection WHERE name LIKE 'TEST%'"),
    ("资产别名", """
        DELETE FROM public.asset_alias WHERE asset_id IN (
            SELECT asset_id FROM public.asset
            WHERE source_type LIKE 'TEST%' OR name LIKE 'TEST%')"""),
    ("资产", """
        DELETE FROM public.asset
        WHERE source_type LIKE 'TEST%' OR name LIKE 'TEST%'"""),
    # ---- 数据源 ----
    ("数据源同步状态", """
        DELETE FROM public.datasource_sync_state WHERE datasource_id IN (
            SELECT datasource_id FROM public.datasource WHERE name LIKE 'TEST%')"""),
    ("SQL 模板", "DELETE FROM public.sql_query_template WHERE code LIKE 'TEST%'"),
    ("数据源", "DELETE FROM public.datasource WHERE name LIKE 'TEST%'"),
    ("凭据", "DELETE FROM public.credential WHERE name LIKE 'TEST%'"),
    # ---- 规则 ----
    ("规则依赖", """
        DELETE FROM public.rule_rule_deps WHERE rule_version_id IN (
            SELECT rule_version_id FROM public.rule_version WHERE code LIKE 'TEST%')"""),
    ("规则版本", "DELETE FROM public.rule_version WHERE code LIKE 'TEST%'"),
    ("规则集", "DELETE FROM public.rule_set WHERE name LIKE 'TEST%'"),
    # ---- 身份 / 授权 ----
    ("资源授权", """
        DELETE FROM public.resource_grant WHERE
        (subject_type = 'USER' AND subject_id IN (
            SELECT sys_user_id FROM public.sys_user WHERE lower(username) LIKE 'test%'))
        OR (subject_type = 'ROLE' AND subject_id IN (
            SELECT role_id FROM public.sys_role WHERE lower(code) LIKE 'test%'))"""),
    ("用户角色", """
        DELETE FROM public.sys_user_role WHERE user_id IN (
            SELECT sys_user_id FROM public.sys_user WHERE lower(username) LIKE 'test%')
        OR role_id IN (SELECT role_id FROM public.sys_role WHERE lower(code) LIKE 'test%')"""),
    ("角色权限", """
        DELETE FROM public.sys_role_permission WHERE role_id IN (
            SELECT role_id FROM public.sys_role WHERE lower(code) LIKE 'test%')"""),
    ("会话", """
        DELETE FROM public.sys_session WHERE user_id IN (
            SELECT sys_user_id FROM public.sys_user WHERE lower(username) LIKE 'test%')"""),
    ("用户", "DELETE FROM public.sys_user WHERE lower(username) LIKE 'test%'"),
    ("角色", "DELETE FROM public.sys_role WHERE lower(code) LIKE 'test%'"),
    ("组织", "DELETE FROM public.sys_org WHERE lower(name) LIKE 'test%'"),
]


def _engine():
    import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401
    from sqlalchemy import create_engine

    return create_engine(DB_DSN)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际执行删除（默认 dry-run）")
    args = ap.parse_args()

    from sqlalchemy import text

    eng = _engine()
    total = 0
    print(f"{'APPLY' if args.apply else 'DRY-RUN'} 目标库={DB_DSN.rsplit('@', 1)[-1]}")
    if args.apply:
        with eng.begin() as conn:
            for label, sql in STEPS:
                res = conn.execute(text(sql))
                n = int(res.rowcount or 0)
                total += n
                if n:
                    print(f"  {label}: {n}")
    else:
        with eng.connect() as conn:
            import re

            for label, sql in STEPS:
                count_sql = re.sub(r"^\s*DELETE\s+FROM\s+", "SELECT count(*) FROM ",
                                   sql.strip(), count=1, flags=re.IGNORECASE)
                n = int(conn.execute(text(count_sql)).scalar() or 0)
                total += n
                if n:
                    print(f"  {label}: {n}")
    print(f"合计 {total} 行{'已删除' if args.apply else '待删除（加 --apply 执行）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
