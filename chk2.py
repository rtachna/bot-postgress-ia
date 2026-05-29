import psycopg2, os
conn = psycopg2.connect(os.environ["DATABASE_URL"], sslmode="require")
with conn.cursor() as cur:
    cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name='propiedades' ORDER BY ordinal_position")
    print("PROPIEDADES:", [r[0] for r in cur.fetchall()])
conn.close()
