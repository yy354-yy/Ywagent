import psycopg2
from sqlalchemy import create_engine, text

# 方案A：startup options 伪装 server_version
try:
    eng = create_engine(
        "postgresql+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent",
        connect_args={"options": "-c server_version=13.3"},
        future=True,
    )
    with eng.connect() as conn:
        print("A OK:", conn.execute(text("select 1")).scalar())
except Exception as e:
    print("A FAIL:", type(e).__name__, str(e)[:120])

# 方案B：creator + 连接后改写 info.server_version
try:
    import psycopg2 as pg
    def creator():
        conn = pg.connect(host="192.168.27.129", port=54321, user="ywops",
                          password="ywops-kingbase-2026", dbname="yw_agent")
        try:
            conn.info.server_version = 13_03_00
        except Exception:
            pass
        return conn
    eng2 = create_engine("postgresql+psycopg2://", creator=creator, future=True)
    with eng2.connect() as conn:
        print("B OK:", conn.execute(text("select 1")).scalar())
except Exception as e:
    print("B FAIL:", type(e).__name__, str(e)[:120])
