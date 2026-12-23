"""REST v1 路由聚合（07 §2 端点，一模块一文件）。"""

from fastapi import APIRouter

from backend.core.api.ingest import alerts as ingest_alerts
from backend.core.api.ingest import graph as ingest_graph
from backend.core.api.v1 import (
    agent_artifacts,
    alert_sources,
    analyses,
    assistant,
    audit_logs,
    auth,
    container,
    conversation,
    credentials,
    datasources,
    graph_connections,
    incidents,
    jobs,
    knowledge,
    menus,
    message_attachments,
    metrics,
    model,
    notify_channels,
    openapi_compat,
    outbox,
    preferences,
    probes,
    report,
    risk,
    rules,
    service_authorization,
    sql_templates,
    system_admin,
    topology,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(auth.router)
api_v1_router.include_router(credentials.router)
api_v1_router.include_router(audit_logs.router)
api_v1_router.include_router(system_admin.users_router)
api_v1_router.include_router(system_admin.orgs_router)
api_v1_router.include_router(system_admin.roles_router)
api_v1_router.include_router(system_admin.permissions_router)
api_v1_router.include_router(service_authorization.router)
api_v1_router.include_router(menus.router)
api_v1_router.include_router(ingest_alerts.router)
api_v1_router.include_router(ingest_graph.router)
api_v1_router.include_router(alert_sources.router)
api_v1_router.include_router(incidents.router)
api_v1_router.include_router(analyses.router)
api_v1_router.include_router(notify_channels.router)
api_v1_router.include_router(rules.router)
api_v1_router.include_router(jobs.router)
api_v1_router.include_router(outbox.router)
api_v1_router.include_router(metrics.router)
api_v1_router.include_router(datasources.router)
api_v1_router.include_router(sql_templates.router)
api_v1_router.include_router(probes.router)
api_v1_router.include_router(topology.router)
api_v1_router.include_router(graph_connections.router)
api_v1_router.include_router(knowledge.router)
api_v1_router.include_router(assistant.router)
api_v1_router.include_router(conversation.router)
api_v1_router.include_router(message_attachments.router)
api_v1_router.include_router(agent_artifacts.router)
api_v1_router.include_router(conversation.audit_router)
api_v1_router.include_router(preferences.router)
api_v1_router.include_router(report.router)
api_v1_router.include_router(risk.router)
api_v1_router.include_router(container.router)
api_v1_router.include_router(model.router)
api_v1_router.include_router(openapi_compat.router)
