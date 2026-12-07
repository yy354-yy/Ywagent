# -*- coding: utf-8 -*-
import psycopg2
from neo4j import GraphDatabase

conn = psycopg2.connect(host="192.168.27.129", port=54321, dbname="yw_agent",
                        user="ywops", password="ywops-kingbase-2026", connect_timeout=8)
cur = conn.cursor()
cur.execute("SELECT asset_id, external_key, environment, name FROM public.asset "
            "WHERE external_key IN ('order-api','order-db') ORDER BY asset_id")
print("asset rows:")
for r in cur.fetchall():
    print(" ", r)
conn.close()

drv = GraphDatabase.driver("bolt://192.168.27.129:17687",
                           auth=("neo4j", "ywops-neo4j-2026"))
with drv.session() as session:
    rec = session.run(
        "MATCH (n) WHERE n.build_id = 279 RETURN n.asset_id AS aid, "
        "n.asset_type AS t, n.name AS name LIMIT 6")
    for r in rec:
        print("neo4j:", dict(r))
drv.close()
