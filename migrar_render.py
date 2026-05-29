import psycopg2

URL = "postgresql://remax_db_gld0_user:Xpfw35AnlvRjE8zbOXTbDq24RDCenHgJ@dpg-d89s5b4m0tmc739h83f0-a.oregon-postgres.render.com/remax_db_gld0"

print("Conectando a Render...")
conn = psycopg2.connect(URL, sslmode="require")
conn.autocommit = True
cur = conn.cursor()

print("1. Habilitando extension vector...")
cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
print("   OK")

print("2. Agregando columna embedding vector(512)...")
cur.execute("ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS embedding vector(512);")
print("   OK")

print("3. Creando indice ivfflat...")
cur.execute("""
    CREATE INDEX IF NOT EXISTS idx_prop_embedding
    ON propiedades USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 10);
""")
print("   OK")

conn.close()
print("\nMigracion completada exitosamente.")
