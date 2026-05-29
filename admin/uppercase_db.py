"""
Convierte a mayúsculas todos los campos de texto de propiedades y prospectos,
excepto columnas de links (maps, link_drive, link_sir).
Ejecutar una sola vez: python admin/uppercase_db.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import psycopg2

en_railway = bool(os.getenv("RAILWAY_ENVIRONMENT"))
DATABASE_URL = os.getenv("DATABASE_URL" if en_railway else "DATABASE_PUBLIC_URL")
if not DATABASE_URL:
    raise RuntimeError("Falta DATABASE_URL o DATABASE_PUBLIC_URL")

conn = psycopg2.connect(DATABASE_URL, sslmode="require")

UPDATES = [
    # tabla, columnas de texto a convertir
    ("propiedades", ["propietario","asesor","area","tipo_op","sector","tipo_prop","status","clasificacion","comentarios"]),
    ("prospectos",  ["propietario","asesor","area","tipo_op","sector","tipo_prop","status","clasificacion","comentarios"]),
    ("usuarios",    ["nombre","rol"]),
]

with conn.cursor() as cur:
    for tabla, cols in UPDATES:
        sets = ", ".join(f"{c} = UPPER({c})" for c in cols)
        sql = f"UPDATE {tabla} SET {sets} WHERE 1=1"
        cur.execute(sql)
        print(f"  {tabla}: {cur.rowcount} filas actualizadas")

conn.commit()
conn.close()
print("Listo.")
