# -*- coding: utf-8 -*-
"""在金仓实例上创建演示库 yw_demo + 模拟 CMDB 依赖表与数据。"""
import psycopg2

BASE = dict(host="192.168.27.129", port=54321, user="ywops",
            password="ywops-kingbase-2026", connect_timeout=8)

conn = psycopg2.connect(dbname="test", host="192.168.27.129", port=54321,
                        user="system", password="123456", connect_timeout=8)
conn.autocommit = True
cur = conn.cursor()
cur.execute("SELECT datname FROM sys_database")
dbs = [r[0] for r in cur.fetchall()]
print("databases:", dbs)
if "yw_demo" not in dbs:
    cur.execute("CREATE DATABASE yw_demo OWNER ywops ENCODING 'UTF8'")
    print("database yw_demo created")
else:
    print("yw_demo already exists")
conn.close()

# ---- 建表 + 模拟 CMDB 依赖数据 ----
conn = psycopg2.connect(dbname="yw_demo", **BASE)
conn.autocommit = True
cur = conn.cursor()
cur.execute("""
CREATE TABLE IF NOT EXISTS svc_dependency (
    id           serial PRIMARY KEY,
    from_svc     varchar(64)  NOT NULL,
    to_svc       varchar(64)  NOT NULL,
    dep_type     varchar(32)  NOT NULL,
    from_name    varchar(128) NOT NULL,
    to_name      varchar(128) NOT NULL,
    environment  varchar(32)  NOT NULL DEFAULT 'production',
    updated_at   timestamp    NOT NULL DEFAULT now()
)""")
cur.execute("SELECT count(*) FROM svc_dependency")
if cur.fetchone()[0] == 0:
    rows = [
        ("order-api", "order-db", "DEPENDS_ON", "订单服务(order-api)", "订单库(order-db)", "production"),
        ("order-api", "cache", "DEPENDS_ON", "订单服务(order-api)", "Redis缓存(cache)", "production"),
        ("order-api", "mq", "DEPENDS_ON", "订单服务(order-api)", "消息队列(mq)", "production"),
        ("pay-api", "pay-db", "DEPENDS_ON", "支付服务(pay-api)", "支付库(pay-db)", "production"),
        ("pay-api", "mq", "DEPENDS_ON", "支付服务(pay-api)", "消息队列(mq)", "production"),
        ("pay-api", "risk-svc", "CALLS", "支付服务(pay-api)", "风控服务(risk-svc)", "production"),
        ("web-frontend", "order-api", "CALLS", "Web前端(web-frontend)", "订单服务(order-api)", "production"),
        ("web-frontend", "pay-api", "CALLS", "Web前端(web-frontend)", "支付服务(pay-api)", "production"),
        ("report-svc", "order-db", "READS_FROM", "报表服务(report-svc)", "订单库(order-db)", "production"),
        ("risk-svc", "risk-db", "DEPENDS_ON", "风控服务(risk-svc)", "风控库(risk-db)", "production"),
        ("mq", "report-svc", "FEEDS", "消息队列(mq)", "报表服务(report-svc)", "production"),
        ("batch-job", "order-db", "DEPENDS_ON", "批处理作业(batch-job)", "订单库(order-db)", "production"),
    ]
    cur.executemany(
        "INSERT INTO svc_dependency (from_svc, to_svc, dep_type, from_name, to_name, environment) "
        "VALUES (%s,%s,%s,%s,%s,%s)", rows)
    print(f"inserted {len(rows)} dependency rows")
else:
    print("svc_dependency already has data")
cur.execute("SELECT count(*) FROM svc_dependency")
print("svc_dependency rows:", cur.fetchone()[0])
conn.close()
print("DONE")
