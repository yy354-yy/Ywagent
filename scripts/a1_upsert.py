import psycopg2
c = psycopg2.connect(host="192.168.27.129", port=54321, user="ywops",
                     password="ywops-kingbase-2026", dbname="yw_agent")
c.autocommit = True
cur = c.cursor()
cur.execute("CREATE TABLE _a1_up(k TEXT PRIMARY KEY, v INT)")
cur.execute("INSERT INTO _a1_up(k,v) VALUES('x',1)")
cur.execute("INSERT INTO _a1_up(k,v) VALUES('x',2) ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v")
cur.execute("SELECT v FROM _a1_up WHERE k='x'")
print("UPSERT ON CONFLICT DO UPDATE ->", cur.fetchone()[0], "(期望 2)")
cur.execute("DROP TABLE _a1_up")
c.close()
