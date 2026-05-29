"""
Reemplaza todas las ocurrencias de SKALLY/skally por SCALLY en la BD.
Ejecutar: python fix_skally.py
"""
import os
import sys
import psycopg2
import psycopg2.extras

# Cargar .env si existe
_env = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin", ".env")
if os.path.exists(_env):
    with open(_env) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("DATABASE_PUBLIC_URL")
if not DATABASE_URL:
    sys.exit("❌ Falta DATABASE_URL en el entorno")

conn = psycopg2.connect(DATABASE_URL, sslmode="require")
conn.autocommit = False

# Tabla → columnas a revisar
TARGETS = {
    "propiedades": [
        "sector", "area", "tipo_prop", "tipo_op",
        "propietario", "descripcion", "asesor", "link_sir", "maps",
    ],
    "prospectos": [
        "sector", "area", "tipo_prop", "tipo_op",
        "propietario", "descripcion", "asesor",
    ],
    "cat_sector":    ["valor", "etiqueta"],
    "cat_tipo_prop": ["valor", "etiqueta", "sector"],
    "cat_tipo_op":   ["valor", "etiqueta"],
    "usuarios":      ["nombre"],
    "cierres":       ["asesor", "notas", "tipo_op"],
    "logs":          ["nombre", "accion"],
}

total = 0
with conn.cursor() as cur:
    for tabla, columnas in TARGETS.items():
        for col in columnas:
            # Verifica que la columna exista antes de tocarla
            cur.execute("""
                SELECT 1 FROM information_schema.columns
                WHERE table_name=%s AND column_name=%s
            """, (tabla, col))
            if not cur.fetchone():
                continue

            cur.execute(f"""
                UPDATE {tabla}
                SET {col} = regexp_replace({col}, 'skally', 'SCALLY', 'gi')
                WHERE {col} ILIKE %s
            """, ('%skally%',))

            n = cur.rowcount
            if n:
                print(f"  ✅ {tabla}.{col} → {n} fila(s) actualizada(s)")
                total += n

if total == 0:
    print("ℹ️  No se encontró ningún valor con SKALLY/skally")
    conn.rollback()
else:
    conn.commit()
    print(f"\n✅ Total: {total} actualización(es) confirmadas")

conn.close()
