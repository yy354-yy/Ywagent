# -*- coding: utf-8 -*-
import psycopg2
conn = psycopg2.connect(host="192.168.27.129", port=54321, dbname="yw_agent",
                        user="ywops", password="ywops-kingbase-2026", connect_timeout=8)
conn.autocommit = True
cur = conn.cursor()
# 找到图谱里 order-api 对应的平台资产
cur.execute("SELECT asset_id, external_key, name FROM public.asset "
            "WHERE external_key = 'order-api' LIMIT 3")
rows = cur.fetchall()
print("order-api assets:", rows)
if rows:
    aid = rows[0][0]
    cur.execute("UPDATE alert_episode SET asset_id = :aid "
                "WHERE episode_id IN (SELECT alert_episode_id FROM public.incident_alert "
                "WHERE incident_id = (SELECT incident_id FROM public.incident "
                "WHERE biz_no = 'INC-20261205-000449'))", {"aid": aid})
    print("episode bound to asset", aid, "rows:", cur.rowcount)
conn.close()
