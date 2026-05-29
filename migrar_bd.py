"""
Migra datos de Railway -> Render usando psycopg2.
Uso:
    python migrar_bd.py --origen "URL_RAILWAY" --destino "URL_RENDER"
"""
import sys, argparse
import psycopg2
import psycopg2.extras

TABLAS = ["propiedades", "prospectos", "usuarios", "pendientes", "logs"]

def conectar(url, label):
    print(f"Conectando a {label}...")
    try:
        conn = psycopg2.connect(url, sslmode="require",
                                cursor_factory=psycopg2.extras.RealDictCursor)
        print(f"  OK")
        return conn
    except Exception as e:
        print(f"  ERROR: {e}")
        sys.exit(1)

def copiar_esquema(src, dst):
    """Copia el DDL de todas las tablas del origen al destino."""
    print("\nCopiando esquema...")
    with src.cursor() as cur:
        cur.execute("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            ORDER BY table_name
        """)
        tablas = [r["table_name"] for r in cur.fetchall()]

    for tabla in tablas:
        with src.cursor() as cur:
            # Obtener columnas con tipos
            cur.execute("""
                SELECT column_name, data_type, character_maximum_length,
                       is_nullable, column_default, numeric_precision, numeric_scale
                FROM information_schema.columns
                WHERE table_name = %s AND table_schema = 'public'
                ORDER BY ordinal_position
            """, (tabla,))
            cols = cur.fetchall()

        if not cols:
            continue

        col_defs = []
        for c in cols:
            tipo = c["data_type"].upper()
            if tipo in ("CHARACTER VARYING", "VARCHAR"):
                lim = c["character_maximum_length"]
                tipo = f"VARCHAR({lim})" if lim else "TEXT"
            elif tipo == "CHARACTER":
                tipo = f"CHAR({c['character_maximum_length'] or 1})"
            elif tipo == "NUMERIC" and c["numeric_precision"]:
                tipo = f"NUMERIC({c['numeric_precision']},{c['numeric_scale'] or 0})"
            elif tipo == "INTEGER":
                if c["column_default"] and "nextval" in str(c["column_default"]):
                    tipo = "SERIAL"
            elif tipo == "BIGINT":
                if c["column_default"] and "nextval" in str(c["column_default"]):
                    tipo = "BIGSERIAL"

            nullable = "" if c["is_nullable"] == "YES" else " NOT NULL"
            default  = ""
            if c["column_default"] and "nextval" not in str(c["column_default"]):
                default = f" DEFAULT {c['column_default']}"

            col_defs.append(f'  "{c["column_name"]}" {tipo}{nullable}{default}')

        # Primary key
        with src.cursor() as cur:
            cur.execute("""
                SELECT kcu.column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                WHERE tc.table_name = %s AND tc.constraint_type = 'PRIMARY KEY'
                  AND tc.table_schema = 'public'
                ORDER BY kcu.ordinal_position
            """, (tabla,))
            pks = [r["column_name"] for r in cur.fetchall()]

        if pks:
            pk_str = ", ".join(f'"{p}"' for p in pks)
            col_defs.append(f"  PRIMARY KEY ({pk_str})")

        ddl = f'CREATE TABLE IF NOT EXISTS {tabla} (\n' + ",\n".join(col_defs) + "\n);"

        try:
            with dst.cursor() as cur:
                cur.execute(ddl)
            dst.commit()
            print(f"  Tabla '{tabla}' creada OK")
        except Exception as e:
            dst.rollback()
            print(f"  Tabla '{tabla}' ERROR: {e}")


TIPOS_SKIP = ("tsvector", "tsquery")  # columnas que se omiten


def columnas_migrables(src, tabla):
    """Devuelve solo las columnas con tipos compatibles (excluye tsvector, etc.)"""
    with src.cursor() as cur:
        cur.execute("""
            SELECT column_name, data_type
            FROM information_schema.columns
            WHERE table_name = %s AND table_schema = 'public'
            ORDER BY ordinal_position
        """, (tabla,))
        cols = cur.fetchall()
    validas = [c["column_name"] for c in cols if c["data_type"] not in TIPOS_SKIP]
    omitidas = [c["column_name"] for c in cols if c["data_type"] in TIPOS_SKIP]
    if omitidas:
        print(f"    Columnas omitidas ({', '.join(omitidas)})")
    return validas


def migrar_tabla(src, dst, tabla):
    with src.cursor() as cur_r:
        cur_r.execute("""
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_name = %s AND table_schema = 'public'
            )
        """, (tabla,))
        if not cur_r.fetchone()["exists"]:
            print(f"  [{tabla}] No existe, omitiendo.")
            return 0

        columnas = columnas_migrables(src, tabla)
        if not columnas:
            print(f"  [{tabla}] Sin columnas migrables.")
            return 0

        cols_q   = ", ".join(f'"{c}"' for c in columnas)
        print(f"  [{tabla}] Leyendo filas...", end=" ", flush=True)
        cur_r.execute(f"SELECT {cols_q} FROM {tabla}")
        filas = cur_r.fetchall()
        print(f"{len(filas)} encontradas")

        if not filas:
            return 0

        vals_str = ", ".join("%s" for _ in columnas)
        sql = f'INSERT INTO {tabla} ({cols_q}) VALUES ({vals_str}) ON CONFLICT DO NOTHING'

        with dst.cursor() as cur_w:
            count = 0
            for i, fila in enumerate(filas, 1):
                try:
                    cur_w.execute(sql, [fila[c] for c in columnas])
                    count += 1
                except Exception as e:
                    print(f"    Fila {i} ignorada: {e}")
                if i % 50 == 0:
                    print(f"    {i}/{len(filas)} procesadas...", flush=True)
            dst.commit()
        print(f"  [{tabla}] {count}/{len(filas)} filas migradas OK")
        return count

def sincronizar_secuencias(dst):
    """Actualiza las secuencias de autoincremento después de insertar datos."""
    with dst.cursor() as cur:
        cur.execute("""
            SELECT sequence_name, table_name, column_name
            FROM information_schema.columns c
            JOIN information_schema.sequences s
              ON s.sequence_name = regexp_replace(column_default, 'nextval\(''(.*)''.*', '\\1')
            WHERE column_default LIKE 'nextval%'
              AND table_schema = 'public'
        """)
        seqs = cur.fetchall()
        for seq in seqs:
            try:
                cur.execute(f"""
                    SELECT setval('{seq['sequence_name']}',
                           COALESCE((SELECT MAX("{seq['column_name']}") FROM {seq['table_name']}), 1))
                """)
                print(f"  Secuencia '{seq['sequence_name']}' actualizada")
            except Exception as e:
                print(f"  Secuencia error: {e}")
        dst.commit()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--origen",  required=True, help="URL Railway")
    parser.add_argument("--destino", required=True, help="URL Render")
    args = parser.parse_args()

    src = conectar(args.origen,  "Railway (origen)")
    dst = conectar(args.destino, "Render  (destino)")

    copiar_esquema(src, dst)

    print("\nMigrando datos...")
    total = 0
    for tabla in TABLAS:
        total += migrar_tabla(src, dst, tabla)

    print("\nActualizando secuencias...")
    sincronizar_secuencias(dst)

    src.close()
    dst.close()
    print(f"\nMigracion completada. {total} filas en total.")

if __name__ == "__main__":
    main()
