"""
Habilita la extensión pgvector y agrega la columna embedding a propiedades.
Ejecutar UNA SOLA VEZ: python habilitar_pgvector.py
Compatible con la BD local (remax_test) y con Render.
"""
import os, sys
from pathlib import Path

# ── Cargar .env ──────────────────────────────────────────────────
env_path = Path(__file__).parent / "admin" / ".env"
if env_path.exists():
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            os.environ[k.strip()] = v.strip()

import psycopg2

DATABASE_URL = os.environ.get("DATABASE_URL", "")
if not DATABASE_URL:
    print("ERROR: DATABASE_URL no configurado")
    sys.exit(1)

is_local = "localhost" in DATABASE_URL or "127.0.0.1" in DATABASE_URL
sslmode  = "disable" if is_local else "require"

print(f"Conectando a: {'LOCAL' if is_local else 'RENDER'}")
conn = psycopg2.connect(DATABASE_URL, sslmode=sslmode)
conn.autocommit = True

with conn.cursor() as cur:
    print("1. Habilitando extensión pgvector...")
    cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    print("   OK")

    print("2. Agregando columna embedding vector(512) a propiedades...")
    cur.execute("""
        ALTER TABLE propiedades
        ADD COLUMN IF NOT EXISTS embedding vector(512);
    """)
    print("   OK")

    print("3. Creando índice ivfflat para búsqueda por coseno...")
    # lists=10 está bien para < 1000 filas; aumentar a sqrt(n) cuando crezca
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_prop_embedding
        ON propiedades USING ivfflat (embedding vector_cosine_ops)
        WITH (lists = 10);
    """)
    print("   OK")

conn.close()
print("\nMigración completada.")
print("Siguiente paso: python embedder_propiedades.py")
