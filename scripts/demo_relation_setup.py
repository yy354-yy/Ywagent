# -*- coding: utf-8 -*-
"""端到端演示：凭据 → 数据源(yw_demo) → 关系接入 → 预览 → 构建发布；并验证工具集播种。"""
import httpx
import psycopg2

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": f"Bearer {login['access_token']}"}

# ---- 0. 工具集懒播种验证 ----
ts = httpx.get(f"{BASE}/api/v1/assistant/tool-sets", headers=H, timeout=30).json()["data"]
print("[tool-sets]", [(t["name"], len(t["tools"])) for t in ts])

# ---- 1. 凭据（只进密钥库） ----
cred = httpx.post(f"{BASE}/api/v1/credentials", headers=H, timeout=30,
                  json={"name": "DEMO-ywdemo-cred", "secret": "ywops-kingbase-2026",
                        "owner_module": "datasource"})
print("[credential]", cred.status_code, cred.json().get("data", {}).get("credential_id")
      or cred.json().get("data"))
cred_id = (cred.json().get("data") or {}).get("credential_id")

# 若已存在同名数据源则复用
# 若已存在同名数据源则复用；旧错误记录（credential_ref 误放 params_json）先删
existing = httpx.get(f"{BASE}/api/v1/datasources", headers=H, timeout=30).json()["data"]
items = existing.get("items") if isinstance(existing, dict) else existing
ds = next((d for d in (items or []) if d.get("name") == "演示库-yw_demo"), None)
if ds is not None and not ds.get("credentialRef") and not ds.get("credential_ref"):
    httpx.delete(f"{BASE}/api/v1/datasources/{ds['datasource_id']}", headers=H, timeout=30)
    ds = None
if ds is None:
    create = httpx.post(f"{BASE}/api/v1/datasources", headers=H, timeout=60, json={
        "name": "演示库-yw_demo", "type": "TABLE",
        "params_json": {
            "driver": "kingbase", "host": "192.168.27.129", "port": 54321,
            "database": "yw_demo", "user": "ywops",
            "connect_timeout": 8,
        },
        "credential_ref": cred_id,
        "egress_purpose": "DATASOURCE", "status": "ACTIVE",
    })
    print("[datasource create]", create.status_code, create.json().get("data", {}).get("datasource_id")
          or create.json())
    ds = create.json().get("data") or {}
ds_id = ds.get("datasource_id")

# ---- 2. 元数据接口（选表） ----
tl = httpx.get(f"{BASE}/api/v1/datasources/{ds_id}/tables", headers=H, timeout=60)
print("[tables]", tl.status_code, (tl.json().get("data") or {}).get("tables"))

# ---- 3. 保存关系接入（若不存在） ----
rs_list = httpx.get(f"{BASE}/api/v1/topology/relation-sources", headers=H, timeout=30).json()["data"]
rs = next((r for r in rs_list if r.get("name") == "演示-CMDB服务依赖"), None)
if rs is not None:
    # 无论旧配置指向哪个数据源：删除重建，保证指向当前演示库
    rid = rs.get("relationSourceId") or rs.get("relation_source_id")
    httpx.delete(f"{BASE}/api/v1/topology/relation-sources/{rid}", headers=H, timeout=30)
    rs = None
if rs is None:
    mk = httpx.post(f"{BASE}/api/v1/topology/relation-sources", headers=H, timeout=60, json={
        "name": "演示-CMDB服务依赖", "datasource_id": ds_id, "kind": "TABLE",
        "config_json": {"table": "svc_dependency", "limit": 500},
        "mapping_json": {
            "from_field": "from_svc", "to_field": "to_svc",
            "type": "DEPENDS_ON", "type_field": "dep_type",
            "asset_type": "Service", "asset_type_field": "",
            "from_name_field": "from_name", "to_name": "to_name",
            "to_name_field": "to_name",
            "environment": "production", "source_type": "relation_source",
        },
        "status": "ACTIVE",
    })
    print("[relation-source create]", mk.status_code,
          (mk.json().get("data") or {}).get("relation_source_id") or mk.json())
    rs = mk.json().get("data") or {}
rs_id = rs.get("relation_source_id")

# ---- 4. 预览 ----
pv = httpx.post(f"{BASE}/api/v1/topology/relation-sources/{rs_id}/preview",
                headers=H, timeout=120)
pdata = pv.json().get("data") or {}
print("[preview]", pv.status_code, "relations:", pdata.get("summary", {}).get("relation_count"),
      "assets:", pdata.get("summary", {}).get("rows_read"),
      "issues:", [i.get("code") for i in pdata.get("issues") or []],
      "ready:", pdata.get("ready_to_build"))

# ---- 5. 构建并发布 ----
bd = httpx.post(f"{BASE}/api/v1/topology/relation-sources/{rs_id}/build", headers=H,
                timeout=180, json={"publish": True})
bdata = bd.json().get("data") or {}
print("[build+publish]", bd.status_code,
      {k: bdata.get(k) for k in ("build_id", "biz_no", "status", "node_count", "edge_count")})
