"""
Genera embeddings para todas las propiedades que aún no tienen uno.
Ejecutar: python embedder_propiedades.py
Seguro re-ejecutarlo: solo procesa las filas con embedding IS NULL.
"""
import os, sys, time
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
from psycopg2.extras import RealDictCursor
import requests

DATABASE_URL   = os.environ.get("DATABASE_URL", "")
VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY", "")

if not DATABASE_URL:
    print("ERROR: DATABASE_URL no configurado"); sys.exit(1)
if not VOYAGE_API_KEY:
    print("ERROR: VOYAGE_API_KEY no configurado en admin/.env"); sys.exit(1)

is_local = "localhost" in DATABASE_URL or "127.0.0.1" in DATABASE_URL
sslmode  = "disable" if is_local else "require"


def voyage_embed_batch(texts):
    """Genera embeddings para una lista de textos. Retorna lista de vectores."""
    r = requests.post(
        "https://api.voyageai.com/v1/embeddings",
        headers={
            "Authorization": f"Bearer {VOYAGE_API_KEY}",
            "Content-Type":  "application/json",
        },
        json={"model": "voyage-3-lite", "input": texts},
        timeout=30,
    )
    r.raise_for_status()
    data = sorted(r.json()["data"], key=lambda x: x["index"])
    return [item["embedding"] for item in data]


def build_text(row):
    """Concatena los campos relevantes de una propiedad para embedding."""
    parts = [
        row.get("tipo_op",     "") or "",
        row.get("tipo_prop",   "") or "",
        row.get("sector",      "") or "",
        row.get("area",        "") or "",
        row.get("propietario", "") or "",
        row.get("descripcion", "") or "",
    ]
    return " ".join(p.strip() for p in parts if p.strip()).upper()


# ── Conexión ─────────────────────────────────────────────────────
conn = psycopg2.connect(DATABASE_URL, sslmode=sslmode)

with conn.cursor(cursor_factory=RealDictCursor) as cur:
    cur.execute("""
        SELECT id, tipo_op, tipo_prop, sector, area, propietario, descripcion
        FROM propiedades
        WHERE embedding IS NULL
        ORDER BY id
    """)
    rows = cur.fetchall()

print(f"Propiedades sin embedding: {len(rows)}")
if not rows:
    print("Nada que procesar. Todo al dia.")
    conn.close()
    sys.exit(0)

BATCH = 20          # Voyage acepta hasta 128; 20 es cómodo
total_ok  = 0
total_err = 0

for i in range(0, len(rows), BATCH):
    batch = rows[i : i + BATCH]
    texts = [build_text(r) for r in batch]

    try:
        vecs = voyage_embed_batch(texts)
    except Exception as e:
        print(f"  ERROR batch {i}-{i+len(batch)}: {e}")
        total_err += len(batch)
        time.sleep(3)
        continue

    with conn.cursor() as cur:
        for row, vec in zip(batch, vecs):
            vec_str = "[" + ",".join(str(v) for v in vec) + "]"
            cur.execute(
                "UPDATE propiedades SET embedding = %s::vector WHERE id = %s",
                (vec_str, row["id"]),
            )
    conn.commit()
    total_ok += len(batch)
    print(f"  {total_ok}/{len(rows)} procesadas...")
    time.sleep(0.3)   # pausa ligera por rate-limit

conn.close()
print(f"\nTerminado: {total_ok} OK, {total_err} errores.")
if total_err:
    print("Re-ejecuta el script para reintentar las fallidas.")
