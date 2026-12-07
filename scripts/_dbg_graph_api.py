# -*- coding: utf-8 -*-
import httpx

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}
g = httpx.get(f"{BASE}/api/v1/topology/graph", headers=H, timeout=60).json()["data"]
nodes = g.get("nodes") or []
edges = g.get("edges") or []
print("active graph: nodes", g.get("nodeCount"), "edges", g.get("edgeCount"))
for n in nodes:
    print("  node:", n.get("assetId"), n.get("assetType"), n.get("name"))
for e in edges:
    print("  edge:", e.get("fromAssetId"), "->", e.get("toAssetId"), e.get("relType"))
