"""
Importa prospectos2.csv a la tabla prospectos2 en PostgreSQL.
Uso: python importar_prospectos2.py
"""
import csv
import os
import sys
from datetime import datetime
import psycopg2
import psycopg2.extras

CSV_PATH = r"C:\Users\LENOVO\Downloads\prospectos2.csv"

DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("DATABASE_PUBLIC_URL")
if not DATABASE_URL:
    sys.exit("❌ Falta DATABASE_URL")

conn = psycopg2.connect(DATABASE_URL, sslmode="require", cursor_factory=psycopg2.extras.RealDictCursor)
conn.autocommit = False

with conn.cursor() as cur:

    # ── 1. Crear tabla si no existe ───────────────────────────────
    cur.execute("""
        CREATE TABLE IF NOT EXISTS prospectos2 (
            id           SERIAL PRIMARY KEY,
            propietario  TEXT,
            asesor       TEXT,
            area         TEXT,
            tipo_op      TEXT,
            sector       TEXT,
            tipo_prop    TEXT,
            status       TEXT DEFAULT 'ACTIVO',
            clasificacion TEXT DEFAULT 'I',
            descripcion  TEXT,
            precio       BIGINT,
            fecha        DATE,
            fecha_import TIMESTAMP DEFAULT NOW()
        )
    """)
    print("✅ Tabla prospectos2 lista")

    # ── 2. Leer CSV (encoding cp1252 para acentos en Windows) ─────
    insertados = 0
    omitidos   = 0

    with open(CSV_PATH, encoding="cp1252") as f:
        reader = csv.reader(f)
        header = next(reader)   # saltar encabezado
        print(f"   Columnas detectadas: {header[:11]}")

        for i, row in enumerate(reader, start=2):
            # Ignorar filas vacías
            if not any(row):
                continue

            def col(idx, upper=False):
                v = row[idx].strip() if idx < len(row) else ""
                return v.upper() if upper and v else v

            propietario  = col(0)
            asesor       = col(1, upper=True)
            area         = col(2, upper=True)
            tipo_op      = col(3, upper=True)
            sector       = col(4, upper=True)
            tipo_prop    = col(5, upper=True)
            status       = col(6, upper=True) or "ACTIVO"
            clasificacion = col(7, upper=True) or "I"
            descripcion  = col(8)
            precio_str   = col(9)
            fecha_str    = col(10)

            # Parsear precio
            try:
                precio = int(float(precio_str.replace(",", ""))) if precio_str else None
            except ValueError:
                precio = None

            # Parsear fecha dd/mm/yyyy
            try:
                fecha = datetime.strptime(fecha_str, "%d/%m/%Y").date() if fecha_str else None
            except ValueError:
                fecha = None

            cur.execute("""
                INSERT INTO prospectos2
                    (propietario, asesor, area, tipo_op, sector, tipo_prop,
                     status, clasificacion, descripcion, precio, fecha)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (propietario, asesor, area, tipo_op, sector, tipo_prop,
                  status, clasificacion, descripcion, precio, fecha))
            insertados += 1

    conn.commit()
    print(f"✅ {insertados} registros importados  |  {omitidos} omitidos")

conn.close()
