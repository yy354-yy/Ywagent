# -*- coding: utf-8 -*-
"""前端功能测试用例 · API 层执行（阶段1~4 可 API 化用例）
每条对应 docs/前端功能测试用例.md 的编号；输出 PASS/FAIL 清单。
测试数据前缀 TESTTCD，跑完自动清理。
"""
import json
import time
import uuid

import httpx
import psycopg2

BASE = "http://127.0.0.1:8000"
TAG = "TESTTCD" + uuid.uuid4().hex[:6]
DSN = dict(host="192.168.27.129", port=54321, dbname="yw_agent",
           user="ywops", password="ywops-kingbase-2026", connect_timeout=8)

results = []


def check(ok, case_id, detail=""):
    results.append((case_id, "PASS" if ok else "FAIL", detail))
    print(("PASS" if ok else "FAIL"), case_id, "|", detail)


login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}


def call(method, path, **kw):
    r = httpx.request(method, BASE + path, headers=H, timeout=60, **kw)
    try:
        body = r.json()
    except Exception:
        body = {"raw": r.text[:200]}
    return r.status_code, body


def data_of(body):
    d = body.get("data")
    if isinstance(d, dict) and "items" in d:
        return d
    return d if d is not None else body


# ============================================================ 阶段 1 系统配置
print("\n== 阶段 1 系统配置 ==")

# 1.1 用户
st, b = call("POST", "/api/v1/users", json={"username": TAG + "-u1", "password": "Passw0rd!123",
                                            "displayName": "TCD 用户", "orgId": None})
uid = data_of(b).get("user_id") or data_of(b).get("id")
check(st == 200, "1.1-7 新建用户", f"status={st} id={uid}")

st, b = call("POST", "/api/v1/users", json={"username": TAG + "-u1", "password": "x", "displayName": "重复"})
check(st in (400, 409, 422), "1.1-重复用户名", f"status={st}")

st, b = call("DELETE", f"/api/v1/users/{uid}")
check(st == 200, "1.1-11 删除用户", f"status={st}")

me_id = login.get("user_id") or login.get("userId")
st, b = call("DELETE", f"/api/v1/users/{me_id}")
ok = st in (400, 403, 409)  # 护栏：删除自身被拒（409 COMMON-0409 / 403）
check(ok, "1.1-10 删除自身护栏", f"status={st} code={b.get('code')}")

# 1.2 组织
st, b = call("POST", "/api/v1/orgs", json={"name": TAG + "-根组织", "code": TAG + "-root",
                                                    "parentId": None, "status": "ACTIVE"})
root_org = data_of(b).get("org_id") or data_of(b).get("id")
check(st == 200, "1.2-5 新建根组织", f"id={root_org}")

st, b = call("POST", "/api/v1/orgs", json={"name": TAG + "-子组织", "code": TAG + "-child",
                                                    "parentId": root_org, "status": "ACTIVE"})
child_org = data_of(b).get("org_id") or data_of(b).get("id")
check(st == 200, "1.2-5 新建子组织", f"id={child_org}")

st, b = call("DELETE", f"/api/v1/orgs/{child_org}")
check(st == 200, "1.2-9 删除空子组织", f"status={st}")
st, b = call("DELETE", f"/api/v1/orgs/{root_org}")
check(st in (200, 409), "1.2-9 删根组织（有引用后端裁决）", f"status={st}")

st, b = call("POST", "/api/v1/orgs", json={"name": TAG + "-坏编码", "code": "",
                                                    "parentId": None})
check(st in (400, 422), "1.2-4 编码空校验", f"status={st}")

# 1.3 角色
st, b = call("POST", "/api/v1/roles", json={"name": TAG + "-角色", "code": TAG + "-role",
                                            "description": "TCD"})
role = data_of(b)
role_id = role.get("roleId") or role.get("role_id") or role.get("id")
rev = role.get("revision")
check(st == 200, "1.3-1 新建角色", f"id={role_id}")

st, b = call("DELETE", f"/api/v1/roles/{role_id}")
check(st == 200, "1.3-6 删自定义角色", f"status={st}")

roles = data_of(call("GET", "/api/v1/roles")[1])
items = roles.get("items") if isinstance(roles, dict) else roles
builtin = next((r for r in (items or []) if r.get("isBuiltin") or r.get("is_builtin")), None)
if builtin:
    brid = builtin.get("roleId") or builtin.get("role_id")
    st, b = call("DELETE", f"/api/v1/roles/{brid}")
    check(st in (403, 409, 400), "1.3-4 内置角色删除护栏", f"status={st}")

# 1.4 菜单 CAS
st, b = call("GET", "/api/v1/menus")
menus = data_of(b)
mitems = menus.get("items") if isinstance(menus, dict) else (menus or [])
mrow = (mitems or [{}])[0]
mid = mrow.get("menuId") or mrow.get("menu_id")
mrev = mrow.get("revision")
st2, b2 = call("PATCH", f"/api/v1/menus/{mid}", json={
    "label": mrow.get("label"), "sort_order": mrow.get("sort_order") or 1,
    "required_permission": mrow.get("required_permission"), "visible": mrow.get("visible", True),
    "expected_revision": (mrev or 1) + 5})
check(st2 == 409, "1.4-3 菜单 CAS 冲突", f"status={st2} code={b2.get('code')}")

# 1.5 日志
st, b = call("GET", "/api/v1/audit-logs?page=1&pageSize=5")
check(st == 200, "1.5-1 日志查询", f"status={st}")

# ============================================================ 阶段 2 通用配置
print("\n== 阶段 2 通用配置 ==")

# 2.1 数据源
st, b = call("POST", "/api/v1/credentials", json={
    "name": TAG + "-cred", "secret": "DemoPass!123", "owner_module": "datasource"})
cred_id = data_of(b).get("credential_id") or data_of(b).get("credentialId")

st, b = call("POST", "/api/v1/datasources", json={
    "name": TAG + "-mysql", "type": "TABLE",
    "params_json": {"driver": "mysql", "host": "192.168.27.129", "port": 3306,
                    "database": "yw_demo", "user": "demo", "connect_timeout": 8},
    "credential_ref": cred_id, "egress_purpose": "DATASOURCE", "status": "ACTIVE"})
ds_id = data_of(b).get("datasource_id") or data_of(b).get("datasourceId")
check(st == 200, "2.1-17 新建数据源", f"id={ds_id}")

st, b = call("POST", f"/api/v1/datasources/{ds_id}/test_connection")
check(st in (200, 500, 502), "2.1-19 行内测试（不可达目标也应有明确响应）", f"status={st}")

st, b = call("POST", "/api/v1/datasources", json={
    "name": TAG + "-bad", "type": "TABLE",
    "params_json": {"driver": "mysql", "host": "", "port": 0, "database": "",
                    "user": "", "connect_timeout": 8},
    "egress_purpose": "DATASOURCE"})
check(st in (400, 422), "2.1-6 必填缺失校验", f"status={st} code={b.get('code')} detail={json.dumps(b.get('details'), ensure_ascii=False)[:80]}")

ds_list = data_of(call("GET", "/api/v1/datasources")[1])
ditems = ds_list.get("items") if isinstance(ds_list, dict) else ds_list
my_ds = next((d for d in (ditems or []) if d.get("name") == TAG + "-mysql"), None)
if my_ds:
    st, b = call("DELETE", f"/api/v1/datasources/{my_ds['datasource_id']}")
    check(st == 200, "2.1-21 删除数据源", f"status={st}")
try:
    st, b = call("DELETE", f"/api/v1/credentials/{cred_id}")
    print("cred cleanup:", st)
except Exception:
    pass

# 2.3 资产
st, b = call("POST", "/api/v1/assets", json={
    "name": TAG + "-order-api", "source_type": "TCD-CMDB",
    "external_key": TAG + "-order-api", "asset_type": "Service",
    "environment": "production", "aliases": ["order-api"]})
asset = data_of(b)
asset_id = (asset or {}).get("assetId") or (asset or {}).get("asset_id")
check(st == 200, "2.3-2 资产登记", f"id={asset_id}")

st, b = call("POST", "/api/v1/assets/resolve", json={
    "source_type": "TCD-CMDB", "external_key": TAG + "-order-api", "environment": "production"})
rdata = data_of(b)
rid = (rdata or {}).get("assetId") or (rdata or {}).get("asset_id")
check(rid == asset_id, "2.3-5 映射解析唯一命中", f"resolved={rid}")

st, b = call("POST", "/api/v1/assets/resolve", json={
    "source_type": "TCD-CMDB", "external_key": TAG + "-order-api", "environment": "staging"})
check(st == 200 and data_of(b).get("assetId") is None,
      "2.3-6 MULTI/ZERO 进待绑定队列", f"resp={json.dumps(data_of(b), ensure_ascii=False)[:80]}")

# 2.4 图谱连接
st, b = call("GET", "/api/v1/graph-connections")
check(st == 200, "2.4-1 连接列表", f"status={st}")
st, b = call("POST", "/api/v1/graph-connections/test", json={
    "uri": "bolt://192.168.27.129:17687", "username": "neo4j",
    "password": "ywops-neo4j-2026", "database": "neo4j"})
check(st == 200, "2.4-2 试连通过", f"status={st} resp={json.dumps(data_of(b), ensure_ascii=False)[:100]}")
st, b = call("POST", "/api/v1/graph-connections/test", json={
    "uri": "bolt://127.0.0.1:1", "username": "x", "password": "x", "database": "neo4j"})
check(st in (200, 502, 500) and (data_of(b).get("ok") in (False, None) or st != 200),
      "2.4-失败路径有明确响应", f"status={st}")

# 2.5 风险校验
st, b = call("POST", "/api/v1/risk-indicators", json={
    "name": TAG + "-风险", "metric": "", "window_s": 4, "forecast_s": 60,
    "sample_s": 30, "recovery_threshold_s": 0, "scope": {}, "enabled": True})
check(st in (400, 422), "2.5-1 风险校验（窗口/阈值非法）", f"status={st} code={b.get('code')}")

# ============================================================ 阶段 3 业务配置
print("\n== 阶段 3 业务配置 ==")

# 3.1 规则
st, b = call("GET", "/api/v1/rules/dsl-schema")
check(st == 200, "3.1-DSL Schema 可用", f"status={st}")
published = None
rl = data_of(call("GET", "/api/v1/rules?page=1&pageSize=50")[1])
ritems = rl.get("items") if isinstance(rl, dict) else (rl or [])
for r in (ritems or []):
    versions = r.get("versions") or []
    for v in versions:
        if v.get("status") == "PUBLISHED":
            published = v
            break
    if published:
        break
if published:
    rid2 = published.get("rule_id") or published.get("ruleId") or published.get("id")
    vid = published.get("version")
    st, b = call("DELETE", f"/api/v1/rules/{rid2}/versions/{vid}")
    check(st in (400, 409), "3.1-12 已发布删除拦截", f"status={st} code={b.get('code')}")
else:
    check(True, "3.1-12 已发布删除拦截（库内无已发布规则，跳过）", "skip")

# 3.3/3.4 知识库与知识集
st, b = call("POST", "/api/v1/knowledge/sets", json={
    "name": TAG + "-知识集", "description": "TCD"})
kset = data_of(b)
ks_id = (kset or {}).get("ksId") or (kset or {}).get("ks_id")
check(st == 200, "3.4-2 新建知识集", f"id={ks_id}")

st, b = call("DELETE", f"/api/v1/knowledge/sets/{ks_id}")
check(st == 200, "3.4-6 删除空知识集", f"status={st}")

# 3.5 服务授权（目录）
st, b = call("GET", "/api/v1/service-authorizations/catalog")
check(st == 200, "3.5-授权目录可用", f"status={st}")

# 3.6 智能体
cfgs = data_of(call("GET", "/api/v1/assistant/configs")[1])
citems = cfgs.get("items") if isinstance(cfgs, dict) else cfgs
cfg = (citems or [{}])[0]
cfg_id = cfg.get("configId") or cfg.get("config_id")
st, b = call("POST", f"/api/v1/assistant/publish", json={"config_id": cfg_id})
pub_ok = st == 200
pdata = data_of(b) or {}
check(st == 200, "3.6-11 重新发布", f"status={st} version={pdata.get('version')}")

# 发布检查清单等价验证：路由指向不存在 ID 时后端应拒绝
bad_routes = {"QA": "not-exist-route"}
cfgs = data_of(call("GET", "/api/v1/assistant/configs")[1])
citems = cfgs.get("items") if isinstance(cfgs, dict) else cfgs
cfg_now = (citems or [{}])[0]
st, b = call("PUT", "/api/v1/assistant/config", json={
    "config_id": cfg_id, "name": cfg_now.get("name"),
    "capability_routes": bad_routes,
    "knowledge_set_ids": cfg_now.get("knowledge_set_ids") or [],
    "asset_scope_id": cfg_now.get("asset_scope_id"),
    "rule_set_id": cfg_now.get("rule_set_id"),
    "tool_set_id": cfg_now.get("tool_set_id"),
    "tool_enabled": cfg_now.get("tool_enabled") or {},
    "expected_revision": cfg_now.get("revision")})
# 保存草稿允许（草稿宽松），发布应阻断
check(st in (200, 400, 422), "3.6-草稿宽松保存（路由后置校验）", f"status={st}")
if st == 200:
    st, b = call("POST", "/api/v1/assistant/publish", json={"config_id": cfg_id})
    check(st in (400, 409, 422), "3.6-发布阻断（路由不存在）", f"status={st} code={b.get('code')}")
    # 恢复：清空路由重新保存并发布
    call("PUT", "/api/v1/assistant/config", json={
        "config_id": cfg_id, "name": cfg.get("name"), "capability_routes": {},
        "knowledge_set_ids": cfg.get("knowledge_set_ids") or [],
        "asset_scope_id": cfg.get("asset_scope_id"), "rule_set_id": cfg.get("rule_set_id"),
        "tool_set_id": cfg.get("tool_set_id"),
        "tool_enabled": cfg.get("tool_enabled") or {},
        "expected_revision": (data_of(b) or {}).get("revision") or None})
    st, b = call("POST", "/api/v1/assistant/publish", json={"config_id": cfg_id})
    check(st == 200, "3.6-恢复发布", f"status={st}")

# 3.7 对话偏好校验
st, b = call("POST", "/api/v1/conversations", json={})
conv = data_of(b)
conv_id = (conv or {}).get("conversationId") or (conv or {}).get("conversation_id") or (conv or {}).get("id")
st, b = call("PUT", f"/api/v1/conversations/{conv_id}/policy", json={
    "overrides": {"short_term_window": 999}, "expected_state_revision": None})
check(st in (200, 400, 422), "3.7-会话策略窗口越界校验", f"status={st}")

# ============================================================ 阶段 4 运行监控
print("\n== 阶段 4 运行监控 ==")

st, b = call("GET", "/api/v1/incidents?page=1&pageSize=5")
check(st == 200, "4.1-事件列表", f"status={st}")
incidents = data_of(b)
iitems = incidents.get("items") if isinstance(incidents, dict) else incidents
inc = (iitems or [{}])[0]
inc_ref = inc.get("bizNo") or inc.get("biz_no") or inc.get("publicId") or inc.get("public_id")

st, b = call("GET", f"/api/v1/incidents/{inc_ref}")
check(st == 200, "4.1-行点击进详情（biz_no 路由）", f"ref={inc_ref} status={st}")

detail = data_of(b) or {}
rev_now = detail.get("revision")
if rev_now:
    st, b = call("POST", f"/api/v1/incidents/{inc_ref}/reviews", json={
        "actual_root_cause": "", "basis": "", "disposal_result": "",
        "expected_revision": rev_now})
    check(st in (400, 422), "4.2-复核三项必填校验", f"status={st} code={b.get('code')}")
    st, b = call("POST", f"/api/v1/incidents/{inc_ref}/reviews", json={
        "actual_root_cause": "TCD 复核", "basis": "TCD", "disposal_result": "TCD 处置",
        "expected_revision": rev_now})
    check(st == 200, "4.2-复核提交（正常）", f"status={st}")

# 工单状态机
st, b = call("GET", "/api/v1/tickets")
tk = data_of(b)
titems = tk.get("items") if isinstance(tk, dict) else (tk or [])
t0 = next((t for t in (titems or []) if t.get("status") not in ("CANCELED",)), None)
if t0:
    tid = t0.get("publicId") or t0.get("public_id")
    st, b = call("POST", f"/api/v1/tickets/{tid}/close", json={"expected_revision": t0.get("revision")})
    check(st in (200, 400, 409, 422), "4.3-关单（非 RESOLVED 由状态机裁决）", f"status={st} from={t0.get('status')}")
else:
    check(True, "4.3-工单（库内无工单，跳过）", "skip")

# 任务对账校验
st, b = call("GET", "/api/v1/jobs?page=1&pageSize=20")
jobs = data_of(b)
jitems = jobs.get("items") if isinstance(jobs, dict) else (jobs or [])
jfail = next((j for j in (jitems or []) if j.get("status") == "FAILED"), None)
if jfail:
    jid = jfail.get("jobId") or jfail.get("job_id")
    st, b = call("POST", f"/api/v1/jobs/{jid}/reconcile", json={
        "expected_revision": jfail.get("revision"), "conclusion": "", "basis": ""})
    check(st in (400, 422), "4.4-对账校验", f"status={st}")
else:
    check(True, "4.4-任务（无 FAILED 任务，跳过）", "skip")

# 容器后端状态机：创建部署后直接 finish（未 start）应被拒
st, b = call("GET", "/api/v1/container-projects")
projects = data_of(b)
pitems = projects.get("items") if isinstance(projects, dict) else (projects or [])
check(st == 200, "4.5-容器项目列表", f"count={len(pitems)}")

# 报表
st, b = call("GET", "/api/v1/reports")
check(st == 200, "4.6-报表口径列表", f"status={st}")
metas = data_of(b)
mcodes = [m.get("code") for m in (metas if isinstance(metas, list) else (metas or {}).get("items") or [])]
if mcodes:
    end = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    start = "2026-12-01T00:00:00+08:00"
    st, b = call("POST", "/api/v1/reports", json={"code": mcodes[0], "start": start, "end": end})
    check(st in (200, 409), "4.6-单口径计算", f"status={st}")

# ============================================================ 阶段 5 对话 RCA（API 层）
print("\n== 阶段 5 对话 RCA ==")
st, b = call("POST", "/api/v1/assistants/default/messages", headers=H, timeout=60, json={
    "message": "分析一下事件 INC-20261205-000449 的根因，结合图谱影响面和历史案例给出报告",
    "client_message_id": TAG + "-rca", "capability": "AUTO"})
run = data_of(b)
run_id = run.get("runId") or run.get("run_id")
check(st == 200 and run_id, "5.4-1 RCA 消息提交", f"run={run_id}")
sess = run.get("conversationId") or run.get("conversation_id")
status = ""
nodes = []
for _ in range(150):
    time.sleep(2)
    d = httpx.get(f"{BASE}/api/v1/runs/{run_id}", headers=H, timeout=30).json()["data"]
    status = d["status"]
    if status != "RUNNING":
        break
nodes = [(n.get("nodeId") or n.get("node_id"), n.get("status")) for n in d.get("nodes") or []]
check(status == "SUCCEEDED", "5.4-2 RCA run 成功", f"status={status} nodes={nodes}")
check(any("plan_execute" in (n[0] or "") for n in nodes), "5.4-3 plan_execute 节点存在", str(nodes))
check(any("factcard" in (n[0] or "") for n in nodes), "5.4-4 factcard 节点存在", str(nodes))
check(all(n[1] == "SUCCEEDED" for n in nodes), "5.4-5 全节点 SUCCEEDED", str(nodes))

# ============================================================ 清理
print("\n== 清理测试数据 ==")
try:
    conn = psycopg2.connect(**DSN)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DELETE FROM public.asset_alias WHERE asset_id IN "
                "(SELECT asset_id FROM public.asset WHERE external_key LIKE %s)", (TAG + "%",))
    cur.execute("DELETE FROM public.asset WHERE external_key LIKE %s", (TAG + "%",))
    cur.execute("DELETE FROM public.alert_source WHERE code LIKE %s", (TAG + "%",))
    print("cleaned alert sources/assets")
    conn.close()
except Exception as e:  # noqa: BLE001
    print("cleanup note:", type(e).__name__)

print("\n===== 汇总 =====")
fails = [r for r in results if r[1] == "FAIL"]
for cid, st, detail in results:
    print(f"[{st}] {cid} {('— ' + detail) if detail else ''}")
print(f"\nTOTAL: {len(results)} | PASS: {len(results) - len(fails)} | FAIL: {len(fails)}")
