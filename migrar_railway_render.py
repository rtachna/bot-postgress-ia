"""
Migra la base de datos de Railway a Render.
Uso: python migrar_railway_render.py
"""
import psycopg2
from psycopg2.extras import execute_values

RAILWAY_URL = "postgresql://postgres:dpVgQPCfZMpkJYXHiihgmMacMUVPOINM@tramway.proxy.rlwy.net:42646/railway"
RENDER_URL  = "postgresql://remax_db_gld0_user:Xpfw35AnlvRjE8zbOXTbDq24RDCenHgJ@dpg-d89s5b4m0tmc739h83f0-a.oregon-postgres.render.com/remax_db_gld0"

def get_tables(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            ORDER BY table_name
        """)
        return [r[0] for r in cur.fetchall()]

def get_columns(conn, table):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT column_name, data_type, character_maximum_length,
                   is_nullable, column_default, udt_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            ORDER BY ordinal_position
        """, (table,))
        return cur.fetchall()

def build_create_table(table, columns):
    defs = []
    for name, dtype, max_len, nullable, default, udt in columns:
        if dtype == 'character varying':
            sql_type = f'VARCHAR({max_len})' if max_len else 'VARCHAR'
        elif dtype == 'character':
            sql_type = f'CHAR({max_len})' if max_len else 'CHAR'
        elif dtype == 'USER-DEFINED':
            sql_type = udt
        elif dtype == 'ARRAY':
            sql_type = udt.lstrip('_') + '[]'
        elif dtype == 'integer' and default and 'nextval' in default:
            sql_type = 'SERIAL'
            default = None
        elif dtype == 'bigint' and default and 'nextval' in default:
            sql_type = 'BIGSERIAL'
            default = None
        else:
            sql_type = dtype.upper()

        col_def = f'"{name}" {sql_type}'
        if default and 'nextval' not in str(default):
            col_def += f' DEFAULT {default}'
        if nullable == 'NO':
            col_def += ' NOT NULL'
        defs.append(col_def)

    return f'CREATE TABLE IF NOT EXISTS "{table}" (\n  ' + ',\n  '.join(defs) + '\n);'

def copy_table(src, dst, table):
    with src.cursor() as cur:
        cur.execute(f'SELECT * FROM "{table}"')
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]

    if not rows:
        print(f'  {table}: vacía')
        return 0

    # Excluir columnas tsvector (se regeneran via trigger)
    with dst.cursor() as cur:
        cur.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema='public' AND table_name=%s AND udt_name='tsvector'
        """, (table,))
        tsvector_cols = {r[0] for r in cur.fetchall()}

    if tsvector_cols:
        idx = [i for i, c in enumerate(cols) if c not in tsvector_cols]
        cols  = [cols[i] for i in idx]
        rows  = [tuple(r[i] for i in idx) for r in rows]

    col_str = ', '.join(f'"{c}"' for c in cols)

    with dst.cursor() as cur:
        cur.execute(f'DELETE FROM "{table}"')
        execute_values(cur, f'INSERT INTO "{table}" ({col_str}) VALUES %s ON CONFLICT DO NOTHING', rows)
    dst.commit()
    return len(rows)

def main():
    print('Conectando a Railway...')
    src = psycopg2.connect(RAILWAY_URL, sslmode='require')
    print('Conectando a Render...')
    dst = psycopg2.connect(RENDER_URL,  sslmode='require')

    # Extensiones
    with dst.cursor() as cur:
        cur.execute('CREATE EXTENSION IF NOT EXISTS unaccent;')
        cur.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";')
    dst.commit()
    print('Extensiones creadas.')

    tables = get_tables(src)
    print(f'\nTablas encontradas en Railway: {tables}\n')

    # Crear tablas en Render
    for table in tables:
        cols = get_columns(src, table)
        ddl  = build_create_table(table, cols)
        with dst.cursor() as cur:
            cur.execute(ddl)
        dst.commit()
        print(f'  Tabla "{table}" creada.')

    print()

    # Copiar datos
    for table in tables:
        n = copy_table(src, dst, table)
        print(f'  {table}: {n} filas copiadas.')

    # Aplicar setup_render (search_vector, triggers, índices)
    try:
        import subprocess, sys
        db_url = RENDER_URL
        print('\nAplicando setup_render.py...')
        subprocess.run([sys.executable, 'setup_render.py', '--db', db_url], check=True)
    except Exception as e:
        print(f'  (setup_render.py omitido: {e})')

    src.close()
    dst.close()
    print('\nMigración completada.')

if __name__ == '__main__':
    main()
