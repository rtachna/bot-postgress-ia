"""
Clona la BD remota (Render) a la BD local (remax_test).
Uso: python clonar_bd.py
Borra y recrea los datos locales — no toca produccion.
"""
import psycopg2
import psycopg2.extras
import os

REMOTE_URL = (
    os.getenv("REMOTE_URL") or
    "postgresql://remax_db_gld0_user:Xpfw35AnlvRjE8zbOXTbDq24RDCenHgJ"
    "@dpg-d89s5b4m0tmc739h83f0-a.oregon-postgres.render.com/remax_db_gld0"
)
# Usamos postgres (superusuario) para tener todos los permisos locales
LOCAL_URL = "postgresql://postgres:romulito01@localhost:5432/remax_test"

# Orden respetando foreign keys
TABLAS = [
    "cat_tipo_op",
    "cat_sector",
    "cat_tipo_prop",
    "cat_motivo_baja",
    "cat_motivo_baja_prospecto",
    "usuarios",
    "pendientes",
    "propiedades",
    "prospectos",
    "notas",
    "logs",
    "cierres",
]

SKIP_COLS = {"search_vector"}


def get_cols(cur, tabla):
    cur.execute("""
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s
        ORDER BY ordinal_position
    """, (tabla,))
    return {r[0]: r[1] for r in cur.fetchall()}


def tabla_existe(cur, tabla):
    cur.execute(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='public' AND table_name=%s", (tabla,)
    )
    return cur.fetchone() is not None


def clonar_tabla(src_cur, dst_conn, tabla):
    if not tabla_existe(src_cur, tabla):
        print("SKIP (no existe en origen)")
        return 0

    with dst_conn.cursor() as dst_cur:
        if not tabla_existe(dst_cur, tabla):
            print("SKIP (no existe en destino)")
            return 0

        # Columnas comunes en ambas BDs, sin tsvector
        src_cols = set(get_cols(src_cur, tabla).keys()) - SKIP_COLS
        dst_info = get_cols(dst_cur, tabla)
        dst_cols = set(dst_info.keys()) - SKIP_COLS
        cols = sorted(src_cols & dst_cols)

        if not cols:
            print("SKIP (sin columnas comunes)")
            return 0

        cols_q = ", ".join(f'"{c}"' for c in cols)

        # Leer origen
        src_cur.execute(f'SELECT {cols_q} FROM "{tabla}"')
        rows = src_cur.fetchall()

        # Limpiar destino desactivando FK checks temporalmente
        dst_cur.execute("SET session_replication_role = replica")
        dst_cur.execute(f'DELETE FROM "{tabla}"')

        if rows:
            placeholders = ", ".join(["%s"] * len(cols))
            sql = (
                f'INSERT INTO "{tabla}" ({cols_q}) VALUES ({placeholders})'
                f' ON CONFLICT DO NOTHING'
            )
            psycopg2.extras.execute_batch(dst_cur, sql, rows, page_size=200)

        # Resetear secuencia si id es integer/bigint
        if "id" in cols and dst_info.get("id") in ("integer", "bigint"):
            dst_cur.execute(f"""
                SELECT setval(
                    pg_get_serial_sequence('"{tabla}"', 'id'),
                    COALESCE(MAX(id), 1)
                ) FROM "{tabla}"
            """)

        dst_cur.execute("SET session_replication_role = DEFAULT")

    dst_conn.commit()
    return len(rows)


def main():
    print("Conectando a Render...")
    src = psycopg2.connect(REMOTE_URL, sslmode="require")
    src.autocommit = True
    src_cur = src.cursor()

    print("Conectando a local (postgres)...")
    dst = psycopg2.connect(LOCAL_URL, sslmode="disable")

    total = 0
    errores = 0
    for tabla in TABLAS:
        print(f"  {tabla}...", end=" ", flush=True)
        try:
            n = clonar_tabla(src_cur, dst, tabla)
            print(f"{n} filas")
            total += n
        except Exception as e:
            dst.rollback()
            print(f"ERROR: {e}")
            errores += 1

    src_cur.close()
    src.close()
    dst.close()
    print(f"\nListo: {total} filas copiadas, {errores} errores.")


if __name__ == "__main__":
    main()
