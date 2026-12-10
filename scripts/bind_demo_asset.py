# -*- coding: utf-8 -*-
"""演示用：把事件 episode 绑定到指定对象标识（M4-56 后资产表已删除）。

对象标识 = object_id(external_key, source_type)，与图谱节点键一致。
用法：python scripts/bind_demo_asset.py [external_key] [biz_no]
"""
import sys

import psycopg2

sys.path.insert(0, ".")
from backend.shared.identity.object_key import object_id  # noqa: E402

EXT = sys.argv[1] if len(sys.argv) > 1 else "order-api"
BIZ = sys.argv[2] if len(sys.argv) > 2 else "INC-20261205-000449"

oid = object_id(EXT, source_type="relation_source")
print("object_id:", oid)

conn = psycopg2.connect(host="192.168.27.129", port=54321, dbname="yw_agent",
                        user="ywops", password="ywops-kingbase-2026", connect_timeout=8)
conn.autocommit = True
cur = conn.cursor()
cur.execute(
    "UPDATE alert_episode SET asset_id = %s, asset_external_key = %s "
    "WHERE episode_id IN (SELECT alert_episode_id FROM public.incident_alert "
    "WHERE incident_id = (SELECT incident_id FROM public.incident WHERE biz_no = %s))",
    (oid, EXT, BIZ),
)
print("episode bound to object", oid, "rows:", cur.rowcount)
conn.close()
