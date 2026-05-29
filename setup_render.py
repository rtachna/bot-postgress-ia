"""
Recrea en Render todos los objetos de BD que no se migraron:
  - Extensión unaccent
  - Columna search_vector (tsvector) en propiedades y prospectos
  - Función y triggers para mantener search_vector al día
  - Índices GIN (full-text) e índices de performance

Uso:
    python setup_render.py --db "postgresql://remax:...@.../remax"
"""
import argparse
import psycopg2

DDL = """
-- ── Extensiones ─────────────────────────────────────────
CREATE EXTENSION IF NOT EXISTS unaccent;

-- ── Columna search_vector ────────────────────────────────
ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS
    search_vector tsvector;

ALTER TABLE prospectos ADD COLUMN IF NOT EXISTS
    search_vector tsvector;

-- ── Función que recalcula search_vector ──────────────────
CREATE OR REPLACE FUNCTION fn_update_search_vector_propiedades()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.propietario, ''))), 'A') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.area, ''))), 'B') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.tipo_prop, ''))), 'C') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.descripcion, ''))), 'D') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.asesor, ''))), 'D');
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION fn_update_search_vector_prospectos()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.propietario, ''))), 'A') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.area, ''))), 'B') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.tipo_prop, ''))), 'C') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.descripcion, ''))), 'D') ||
        setweight(to_tsvector('spanish',
            unaccent(COALESCE(NEW.asesor, ''))), 'D');
    RETURN NEW;
END;
$$;

-- ── Triggers ─────────────────────────────────────────────
DROP TRIGGER IF EXISTS tg_search_propiedades ON propiedades;
CREATE TRIGGER tg_search_propiedades
    BEFORE INSERT OR UPDATE ON propiedades
    FOR EACH ROW EXECUTE FUNCTION fn_update_search_vector_propiedades();

DROP TRIGGER IF EXISTS tg_search_prospectos ON prospectos;
CREATE TRIGGER tg_search_prospectos
    BEFORE INSERT OR UPDATE ON prospectos
    FOR EACH ROW EXECUTE FUNCTION fn_update_search_vector_prospectos();

-- ── Repoblar search_vector en filas existentes ────────────
UPDATE propiedades SET
    search_vector =
        setweight(to_tsvector('spanish', unaccent(COALESCE(propietario, ''))), 'A') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(area, ''))), 'B') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(tipo_prop, ''))), 'C') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(descripcion, ''))), 'D') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(asesor, ''))), 'D');

UPDATE prospectos SET
    search_vector =
        setweight(to_tsvector('spanish', unaccent(COALESCE(propietario, ''))), 'A') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(area, ''))), 'B') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(tipo_prop, ''))), 'C') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(descripcion, ''))), 'D') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(asesor, ''))), 'D');

-- ── Índices GIN (full-text search) ───────────────────────
CREATE INDEX IF NOT EXISTS idx_propiedades_search
    ON propiedades USING GIN (search_vector);

CREATE INDEX IF NOT EXISTS idx_prospectos_search
    ON prospectos USING GIN (search_vector);

-- ── Índices de performance ────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_propiedades_status
    ON propiedades (status);

CREATE INDEX IF NOT EXISTS idx_propiedades_tipo_op
    ON propiedades (tipo_op);

CREATE INDEX IF NOT EXISTS idx_propiedades_sector
    ON propiedades (sector);

CREATE INDEX IF NOT EXISTS idx_propiedades_asesor
    ON propiedades (asesor);

CREATE INDEX IF NOT EXISTS idx_propiedades_fecha
    ON propiedades (fecha DESC);

CREATE INDEX IF NOT EXISTS idx_prospectos_status
    ON prospectos (status);

CREATE INDEX IF NOT EXISTS idx_prospectos_asesor
    ON prospectos (asesor);

CREATE INDEX IF NOT EXISTS idx_logs_fecha
    ON logs (fecha DESC, hora DESC);

CREATE INDEX IF NOT EXISTS idx_logs_user_id
    ON logs (user_id);
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--db",
        default=None,
        help="URL de conexión PostgreSQL. Si no se pasa, usa DATABASE_URL del entorno."
    )
    args = parser.parse_args()

    import os
    db_url = args.db or os.getenv("DATABASE_URL") or os.getenv("DATABASE_PUBLIC_URL")
    if not db_url:
        print("ERROR: Pasa --db o define DATABASE_URL")
        return

    print("Conectando a la base de datos...")
    conn = psycopg2.connect(db_url, sslmode="require")
    conn.autocommit = False

    # Ejecutar cada bloque por separado para que un error no tire todo
    bloques = [b.strip() for b in DDL.split(";") if b.strip()]
    ok = 0
    for bloque in bloques:
        try:
            with conn.cursor() as cur:
                cur.execute(bloque)
            conn.commit()
            # Mostrar primera línea como label
            label = bloque.splitlines()[0][:80]
            print(f"  OK  {label}")
            ok += 1
        except Exception as e:
            conn.rollback()
            label = bloque.splitlines()[0][:60]
            print(f"  ERR {label}")
            print(f"      {e}")

    conn.close()
    print(f"\nListo: {ok}/{len(bloques)} bloques ejecutados correctamente.")
    print("Ahora el bot y el panel pueden usar search_vector y unaccent sin problemas.")


if __name__ == "__main__":
    main()
