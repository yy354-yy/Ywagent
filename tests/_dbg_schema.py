# -*- coding: utf-8 -*-
import psycopg2

conn = psycopg2.connect(host="192.168.27.129", port=54321, dbname="yw_agent",
                        user="ywops", password="ywops-kingbase-2026", connect_timeout=8)
cur = conn.cursor()
for t in ("model_provider", "model_config", "model_route"):
    cur.execute("SELECT column_name FROM information_schema.columns "
                "WHERE table_name=%s AND table_schema='public' ORDER BY ordinal_position",
                (t,))
    print(t, "->", [c[0] for c in cur.fetchall()])
conn.close()
