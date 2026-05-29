"""
Genera un backup SQL completo de la base de datos de Render.
Uso: python backup_db.py
Crea: backup_remax_YYYY-MM-DD.sql
"""
import psycopg2
from datetime import datetime

RENDER_URL = "postgresql://remax_db_gld0_user:Xpfw35AnlvRjE8zbOXTbDq24RDCenHgJ@dpg-d89s5b4m0tmc739h83f0-a.oregon-postgres.render.com/remax_db_gld0"

def get_tables(cur):
    cur.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
        ORDER BY table_name
    """)
    return [r[0] for r in cur.fetchall()]

def dump_table(cur, table, f):
    cur.execute(f'SELECT * FROM "{table}"')
    rows = cur.fetchall()
    cols = [d[0] for d in cur.description]
    if not rows:
        return 0
    f.write(f'\n-- {table} ({len(rows)} filas)\n')
    for row in rows:
        values = []
        for v in row:
            if v is None:
                values.append('NULL')
            elif isinstance(v, bool):
                values.append('TRUE' if v else 'FALSE')
            elif isinstance(v, (int, float)):
                values.append(str(v))
            else:
                escaped = str(v).replace("'", "''")
                values.append(f"'{escaped}'")
        cols_str = ', '.join(f'"{c}"' for c in cols)
        vals_str = ', '.join(values)
        f.write(f'INSERT INTO "{table}" ({cols_str}) VALUES ({vals_str}) ON CONFLICT DO NOTHING;\n')
    return len(rows)

def main():
    filename = f"backup_remax_{datetime.now().strftime('%Y-%m-%d_%H%M')}.sql"
    print(f"Conectando a Render...", flush=True)
    conn = psycopg2.connect(RENDER_URL, sslmode='require')
    cur = conn.cursor()

    tables = get_tables(cur)
    print(f"Tablas: {tables}", flush=True)

    with open(filename, 'w', encoding='utf-8') as f:
        f.write(f"-- Backup remax-db generado el {datetime.now()}\n")
        f.write("SET client_encoding = 'UTF8';\n")

        for table in tables:
            print(f"  Exportando {table}...", flush=True)
            n = dump_table(cur, table, f)
            print(f"  -> {n} filas", flush=True)

    conn.close()
    print(f"\nBackup guardado en: {filename}")

if __name__ == '__main__':
    main()
