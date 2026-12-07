# -*- coding: utf-8 -*-
"""RCA 演示环境一键准备：
1. 知识集「RCA演示手册」+ 运维手册文档（呼应图谱依赖与历史案例）→ 等索引发布
2. 智能体配置并入新知识集 + 开启知识/图谱/指标工具 → 重新发布
3. 模拟告警（order-api 三条：502/连接池/下游慢查询）→ 等事件生成
4. 自动发一轮 RCA 对话验证（计划取证 + 引用），打印结论摘要
"""
import io
import json
import time
import uuid

import httpx

BASE = "http://127.0.0.1:8000"
TAG = "RCAD" + uuid.uuid4().hex[:6]
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": f"Bearer {login['access_token']}"}

# ---- 1. 知识集 + 手册文档 ----
ks = httpx.post(f"{BASE}/api/v1/knowledge/sets", headers=H, timeout=30, json={
    "name": f"RCA演示手册-{TAG}", "description": "根因分析演示：处置手册与历史案例",
    "category": "运维手册", "grade": "INTERNAL",
}).json()["data"]
ks_id = ks["ksId"] if isinstance(ks, dict) and "ksId" in ks else ks.get("ks_id")
print("[1] knowledge set:", ks_id)

MANUAL = f"""# 数据库连接数过高处置手册（order-api 域）

## 1. 适用范围
本手册适用于演示环境 order-api / order-db 相关的「数据库连接数过高」「连接池耗尽」类告警。

## 2. 典型根因（按历史频率排序）
1. **连接池配置不足**：order-api 连接池上限 20，促销期间并发翻倍后耗尽，
   表现为 HTTP 502/504、获取连接超时（占历史同类事件 60%）。
2. **order-db 慢查询占满连接**：订单明细查询缺索引，单查询 8s+，
   连接被长期占用，池外排队（占 30%）。
3. **连接泄漏**：代码未归还连接（占 10%），特征是连接数阶梯式上涨不回落。

## 3. 处置步骤
1. 确认告警资产与指标：`db.connection_usage` ≥ 90% 且持续 5 分钟。
2. 查图谱影响面：order-db 的上游调用方（order-api、batch-job、report-svc）。
3. 判断根因类别：看 order-api 日志是否有 "connection timeout"；
   看 order-db 慢查询日志是否有 >5s 查询。
4. 应急处置：扩容连接池至 50；慢查询加索引或限流报表服务。
5. 根本处置：连接池参数写入配置中心；慢查询纳入发布前扫描。

## 4. 历史案例（2026-11-18 促销演练）
- 现象：order-api 大面积 502，下游 order-db 连接数 95%。
- 根因：**连接池配置不足 + order-db 慢查询叠加**（案例编号 RCA-2026-1118）。
- 处置：连接池 20→50，慢查询加索引后连接数回落至 45%。
- 教训：报表服务直连订单库放大了连接压力，应走只读副本。

## 5. 依赖关系（与图谱一致）
order-api 依赖 order-db（主库）、cache（Redis）、mq（消息队列）；
web-frontend 调用 order-api 与 pay-api；batch-job 直连 order-db。
"""
files = {"file": (f"RCA手册-{TAG}.md", io.BytesIO(MANUAL.encode("utf-8")), "text/markdown")}
up = httpx.post(f"{BASE}/api/v1/knowledge/documents", headers=H, timeout=60,
                files=files, data={"title": f"数据库连接数过高处置手册 {TAG}",
                                   "knowledge_set_ids": str(ks_id),
                                   "doc_type": "MANUAL"})
print("[1] upload:", up.status_code, up.json().get("data", {}).get("docVersionId"))
doc_version = (up.json().get("data") or {}).get("docVersionId")

# 等索引发布
for _ in range(90):
    time.sleep(2)
    docs = httpx.get(f"{BASE}/api/v1/knowledge/documents?knowledge_set_id={ks_id}",
                     headers=H, timeout=30).json()["data"]
    items = docs.get("items") if isinstance(docs, dict) else docs
    row = (items or [{}])[0]
    if (row.get("status") or "") == "PUBLISHED" and (row.get("versionStatus") or row.get("version_status") or "") == "PUBLISHED":
        break
    if (row.get("status") or "") in ("FAILED",):
        raise SystemExit(f"索引失败: {row}")
print("[1] doc indexed & published")

# ---- 2. 智能体配置并入知识集 + 工具开关 → 发布 ----
cfgs = httpx.get(f"{BASE}/api/v1/assistant/configs", headers=H, timeout=30).json()["data"]
cfg = cfgs[0]
new_ks = sorted(set((cfg.get("knowledgeSetIds") or cfg.get("knowledge_set_ids") or []) + [ks_id]))
tools = dict(cfg.get("toolEnabled") or cfg.get("tool_enabled") or {})
for t in ("knowledge.search", "graph.query", "metric.query", "incident.search", "incident.get", "evidence.get"):
    tools[t] = True
save = httpx.put(f"{BASE}/api/v1/assistant/config", headers=H, timeout=60, json={
    "config_id": cfg.get("configId") or cfg.get("config_id"),
    "name": cfg.get("name"),
    "capability_routes": cfg.get("capabilityRoutes") or cfg.get("capability_routes") or {},
    "knowledge_set_ids": new_ks,
    "asset_scope_id": cfg.get("assetScopeId") or cfg.get("asset_scope_id") or None,
    "rule_set_id": cfg.get("ruleSetId") or cfg.get("rule_set_id") or None,
    "tool_set_id": cfg.get("toolSetId") or cfg.get("tool_set_id") or None,
    "tool_enabled": tools,
    "prompt_template_ref": cfg.get("promptTemplateRef") or cfg.get("prompt_template_ref") or None,
    "expected_revision": cfg.get("revision"),
})
print("[2] save draft:", save.status_code, save.text[:160])
pub = httpx.post(f"{BASE}/api/v1/assistant/publish", headers=H, timeout=60, json={
    "config_id": cfg.get("configId") or cfg.get("config_id")})
print("[2] publish:", pub.status_code, pub.text[:160])

# ---- 3. 模拟告警 → 事件 ----
import psycopg2  # noqa: E402

eng = psycopg2.connect(host="192.168.27.129", port=54321, dbname="yw_agent",
                       user="ywops", password="ywops-kingbase-2026", connect_timeout=8)
eng.autocommit = True
cur = eng.cursor()
src_code = f"{TAG}-src"
cur.execute("SELECT 1 FROM public.alert_source WHERE code = %s", (src_code,))
if not cur.fetchone():
    cur.execute(
        "INSERT INTO public.alert_source "
        "(public_id, code, name, source_type, auth_type, status, source_token, "
        " rate_limit_per_min, bp_concurrency, bp_batch_max, circuit_state, "
        " revision, created_at, created_by, updated_at, updated_by) "
        "VALUES (%s, %s, %s, 'PUSH', 'TOKEN', 'ACTIVE', %s, "
        " 6000, 8, 500, 'CLOSED', 1, now(), 'demo-rca', now(), 'demo-rca')",
        (uuid.uuid4().hex[:26].upper(), src_code, f"{TAG} 演示来源",
         f"{TAG}-token"))
print("[3] alert source:", src_code)

now = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
alerts = [
    {"delivery_key": f"{TAG}-a1", "alert_type": "http_502",
     "occurred_at": now, "environment": "production",
     "labels": {"service": "order-api", "error": "502"},
     "asset_ref": {"source_type": "relation_source", "external_key": "order-api"}},
    {"delivery_key": f"{TAG}-a2", "alert_type": "pool_exhausted",
     "occurred_at": now, "environment": "production",
     "labels": {"service": "order-api", "pool_usage": "95%"},
     "asset_ref": {"source_type": "relation_source", "external_key": "order-api"}},
    {"delivery_key": f"{TAG}-a3", "alert_type": "db_slow_query",
     "occurred_at": now, "environment": "production",
     "labels": {"service": "order-api", "downstream": "order-db", "max_query_s": "8.2"},
     "asset_ref": {"source_type": "relation_source", "external_key": "order-api"}},
]
ig = httpx.post(f"{BASE}/api/v1/ingest/alerts", timeout=60,
                headers={"Authorization": f"Bearer {TAG}-token"},
                json={"items": alerts})
print("[3] ingest:", ig.status_code, ig.json().get("data"))

incident_ref = ""
deadline = time.time() + 120
while time.time() < deadline:
    time.sleep(3)
    rows = httpx.get(f"{BASE}/api/v1/incidents?page_size=50", headers=H, timeout=30).json()["data"]
    row = next((r for r in rows if str(r.get("title") or "").startswith("http_502")), None)
    if row:
        incident_ref = str(row.get("biz_no") or row.get("public_id"))
        break
print("[3] incident:", incident_ref)

# ---- 4. RCA 对话验证 ----
msg = httpx.post(f"{BASE}/api/v1/assistants/default/messages", headers=H, timeout=60, json={
    "message": f"分析一下事件 {incident_ref} 的根因，结合图谱影响面和历史案例给出分析报告",
    "client_message_id": f"{TAG}-rca", "capability": "AUTO",
    "conversation_id": None} if False else {
    "message": f"分析一下事件 {incident_ref} 的根因，结合图谱影响面和历史案例给出分析报告",
    "client_message_id": f"{TAG}-rca", "capability": "AUTO"})
run = msg.json()["data"]
run_id, sess = run["run_id"], run["conversation_id"]
print("[4] run:", run_id)
status = ""
for _ in range(150):
    time.sleep(2)
    d = httpx.get(f"{BASE}/api/v1/runs/{run_id}", headers=H, timeout=30).json()["data"]
    status = d["status"]
    if status != "RUNNING":
        break
print("[4] final status:", status, "nodes:", [(n["node_id"], n["status"]) for n in d["nodes"]])
hist = httpx.get(f"{BASE}/api/v1/conversations/{sess}/messages?limit=2",
                 headers=H, timeout=30).json()["data"]
last = hist[0]
print("[4] citations:", len(last.get("citations") or []))
print("[4] answer head:", (last.get("content") or "")[:500])
print("\nDONE — 事件:", incident_ref, "| 会话:", sess)
print("在对话页继续该会话即可体验 RCA；提问示例：'order-db 挂了还会影响什么'")
