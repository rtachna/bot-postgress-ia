import psycopg2, os
conn = psycopg2.connect(os.environ["DATABASE_URL"], sslmode="require")
with conn.cursor() as cur:
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name")
    print("TABLAS:", [r[0] for r in cur.fetchall()])
    cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name='logs' ORDER BY ordinal_position")
    print("LOGS cols:", cur.fetchall())
    cur.execute("SELECT * FROM logs ORDER BY fecha DESC, hora DESC LIMIT 5")
    rows = cur.fetchall()
    for r in rows:
        print("ROW:", r)
conn.close()
