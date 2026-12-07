# -*- coding: utf-8 -*-
"""修正演示数据为白名单关系类型并重建。"""
import httpx
import psycopg2

conn = psycopg2.connect(dbname="yw_demo", host="192.168.27.129", port=54321,
                        user="ywops", password="ywops-kingbase-2026", connect_timeout=8)
conn.autocommit = True
cur = conn.cursor()
cur.execute("UPDATE svc_dependency SET dep_type='CONNECTS_TO' "
            "WHERE dep_type IN ('READS_FROM','FEEDS')")
print("rows fixed:", cur.rowcount)
conn.close()

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": f"Bearer {login['access_token']}"}
pv = httpx.post(f"{BASE}/api/v1/topology/relation-sources/10/preview",
                headers=H, timeout=120).json()["data"]
print("[preview] relations:", pv["summary"]["relation_count"],
      "issues:", [i["code"] for i in pv["issues"]],
      "ready:", pv["ready_to_build"])
bd = httpx.post(f"{BASE}/api/v1/topology/relation-sources/10/build", headers=H,
                timeout=180, json={"publish": True}).json()["data"]
print("[build]", {k: bd.get(k) for k in ("build_id", "biz_no", "status", "node_count", "edge_count")})
