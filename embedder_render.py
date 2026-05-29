"""
Vectoriza todas las propiedades sin embedding en la BD de Render.
Ejecutar una sola vez: python embedder_render.py
"""
import os, sys, time
from pathlib import Path

# Cargar VOYAGE_API_KEY del .env
env_path = Path(__file__).parent / "admin" / ".env"
if env_path.exists():
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip())

import psycopg2
from psycopg2.extras import RealDictCursor
import requests

URL = (
    "postgresql://remax_db_gld0_user:Xpfw35AnlvRjE8zbOXTbDq24RDCenHgJ"
    "@dpg-d89s5b4m0tmc739h83f0-a.oregon-postgres.render.com/remax_db_gld0"
)
VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY", "")

if not VOYAGE_API_KEY:
    print("ERROR: VOYAGE_API_KEY no encontrada en admin/.env")
    sys.exit(1)

def voyage_embed_batch(texts):
    r = requests.post(
        "https://api.voyageai.com/v1/embeddings",
        headers={"Authorization": f"Bearer {VOYAGE_API_KEY}", "Content-Type": "application/json"},
        json={"model": "voyage-3-lite", "input": texts},
        timeout=30,
    )
    r.raise_for_status()
    data = sorted(r.json()["data"], key=lambda x: x["index"])
    return [item["embedding"] for item in data]

def build_text(row):
    parts = [
        row.get("tipo_op",     "") or "",
        row.get("tipo_prop",   "") or "",
        row.get("sector",      "") or "",
        row.get("area",        "") or "",
        row.get("propietario", "") or "",
        row.get("descripcion", "") or "",
    ]
    return " ".join(p.strip() for p in parts if p.strip()).upper()

print("Conectando a Render...")
conn = psycopg2.connect(URL, sslmode="require")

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
    print("Todas las propiedades ya tienen embedding. Nada que hacer.")
    conn.close()
    sys.exit(0)

total_ok = 0
total_err= 0

for idx, row in enumerate(rows):
    text = build_text(row)
    vec  = None
    for attempt in range(6):
        try:
            r = requests.post(
                "https://api.voyageai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {VOYAGE_API_KEY}", "Content-Type": "application/json"},
                json={"model": "voyage-3-lite", "input": [text]},
                timeout=20,
            )
            r.raise_for_status()
            vec = r.json()["data"][0]["embedding"]
            break
        except Exception as e:
            wait = 20 * (2 ** attempt)
            print(f"  [{idx+1}/{len(rows)}] intento {attempt+1} fallido — esperando {wait}s...")
            time.sleep(wait)

    if vec is None:
        print(f"  ERROR definitivo id={row['id']}, saltando.")
        total_err += 1
        continue

    vec_str = "[" + ",".join(str(v) for v in vec) + "]"
    with conn.cursor() as cur:
        cur.execute("UPDATE propiedades SET embedding = %s::vector WHERE id = %s",
                    (vec_str, row["id"]))
    conn.commit()
    total_ok += 1
    if total_ok % 5 == 0:
        print(f"  {total_ok}/{len(rows)} procesadas...")
    time.sleep(12)  # 12s entre cada request = ~5 RPM

conn.close()
print(f"\nListo: {total_ok} propiedades vectorizadas, {total_err} errores.")
