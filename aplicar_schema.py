"""
Aplica el schema completo actual a la BD de Render.
Usa IF NOT EXISTS / ADD COLUMN IF NOT EXISTS — no borra datos.
Uso: python aplicar_schema.py
"""
import psycopg2

import os
RENDER_URL = os.environ.get("DATABASE_URL", "postgresql://remax_db_gld0_user:Xpfw35AnlvRjE8zbOXTbDq24RDCenHgJ@dpg-d89s5b4m0tmc739h83f0-a.oregon-postgres.render.com/remax_db_gld0")

STEPS = [

# ── Extensiones ───────────────────────────────────────────────────────────
("extensiones", """
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
"""),

# ── propiedades ───────────────────────────────────────────────────────────
("tabla propiedades", """
CREATE TABLE IF NOT EXISTS propiedades (
    id           SERIAL PRIMARY KEY,
    propietario  TEXT,
    asesor       TEXT,
    area         TEXT,
    tipo_op      TEXT,
    sector       TEXT,
    tipo_prop    TEXT,
    status       TEXT DEFAULT 'ACTIVO',
    clasificacion TEXT,
    descripcion  TEXT,
    precio       BIGINT,
    m2t          REAL,
    m2c          REAL,
    maps         TEXT,
    link_drive   TEXT,
    link_sir     TEXT,
    fecha        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""),
("propiedades.fecha_baja",   "ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS fecha_baja   TIMESTAMP"),
("propiedades.motivo_baja",  "ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS motivo_baja  TEXT"),
("propiedades.foto_portada", "ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS foto_portada TEXT"),
("propiedades.lat",          "ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS lat          DOUBLE PRECISION"),
("propiedades.lng",          "ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS lng          DOUBLE PRECISION"),
("propiedades.search_vector","ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS search_vector tsvector"),

# ── prospectos ────────────────────────────────────────────────────────────
("tabla prospectos", """
CREATE TABLE IF NOT EXISTS prospectos (
    id            SERIAL PRIMARY KEY,
    propietario   TEXT,
    asesor        TEXT,
    area          TEXT,
    tipo_op       TEXT,
    sector        TEXT,
    tipo_prop     TEXT,
    status        TEXT DEFAULT 'ACTIVO',
    clasificacion TEXT,
    descripcion   TEXT,
    precio        BIGINT,
    m2t           REAL,
    m2c           REAL,
    fecha         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""),
("prospectos.fecha_baja",    "ALTER TABLE prospectos ADD COLUMN IF NOT EXISTS fecha_baja    TIMESTAMP"),
("prospectos.etapa",         "ALTER TABLE prospectos ADD COLUMN IF NOT EXISTS etapa         TEXT DEFAULT 'NUEVO'"),
("prospectos.motivo_baja",   "ALTER TABLE prospectos ADD COLUMN IF NOT EXISTS motivo_baja   TEXT"),
("prospectos.search_vector", "ALTER TABLE prospectos ADD COLUMN IF NOT EXISTS search_vector tsvector"),

# ── usuarios ──────────────────────────────────────────────────────────────
("tabla usuarios", """
CREATE TABLE IF NOT EXISTS usuarios (
    id            TEXT PRIMARY KEY,
    nombre        TEXT,
    rol           TEXT DEFAULT 'ASESOR',
    autorizado    BOOLEAN DEFAULT FALSE,
    web_usuario   TEXT,
    web_contrasena TEXT
);
"""),

# ── pendientes ────────────────────────────────────────────────────────────
("tabla pendientes", """
CREATE TABLE IF NOT EXISTS pendientes (
    id       TEXT PRIMARY KEY,
    nombre   TEXT,
    username TEXT
);
"""),

# ── logs ──────────────────────────────────────────────────────────────────
("tabla logs", """
CREATE TABLE IF NOT EXISTS logs (
    id      SERIAL PRIMARY KEY,
    fecha   DATE,
    hora    TEXT,
    user_id TEXT,
    nombre  TEXT,
    accion  TEXT
);
"""),

# ── notas ─────────────────────────────────────────────────────────────────
("tabla notas", """
CREATE TABLE IF NOT EXISTS notas (
    id          SERIAL PRIMARY KEY,
    tabla       TEXT,
    registro_id INT,
    autor       TEXT,
    texto       TEXT,
    fecha       TIMESTAMP DEFAULT NOW()
);
"""),

# ── cierres ───────────────────────────────────────────────────────────────
("tabla cierres", """
CREATE TABLE IF NOT EXISTS cierres (
    id             SERIAL PRIMARY KEY,
    prospecto_id   INT REFERENCES prospectos(id) ON DELETE SET NULL,
    propiedad_id   INT REFERENCES propiedades(id) ON DELETE SET NULL,
    propiedad_ext  TEXT,
    tipo_op        TEXT NOT NULL,
    precio_cierre  BIGINT,
    fecha_cierre   DATE NOT NULL DEFAULT CURRENT_DATE,
    asesor         TEXT,
    notas          TEXT,
    created_at     TIMESTAMP DEFAULT NOW()
);
"""),

# ── catálogos ─────────────────────────────────────────────────────────────
("cat_tipo_op", """
CREATE TABLE IF NOT EXISTS cat_tipo_op (
    id       SERIAL PRIMARY KEY,
    valor    TEXT NOT NULL UNIQUE,
    etiqueta TEXT NOT NULL,
    orden    INT  DEFAULT 0,
    activo   BOOLEAN DEFAULT TRUE
);
"""),
("cat_sector", """
CREATE TABLE IF NOT EXISTS cat_sector (
    id       SERIAL PRIMARY KEY,
    valor    TEXT NOT NULL UNIQUE,
    etiqueta TEXT NOT NULL,
    orden    INT  DEFAULT 0,
    activo   BOOLEAN DEFAULT TRUE
);
"""),
("cat_tipo_prop", """
CREATE TABLE IF NOT EXISTS cat_tipo_prop (
    id       SERIAL PRIMARY KEY,
    valor    TEXT NOT NULL UNIQUE,
    etiqueta TEXT NOT NULL,
    sector   TEXT NOT NULL,
    orden    INT  DEFAULT 0,
    activo   BOOLEAN DEFAULT TRUE
);
"""),
("cat_motivo_baja", """
CREATE TABLE IF NOT EXISTS cat_motivo_baja (
    id     SERIAL PRIMARY KEY,
    valor  TEXT NOT NULL UNIQUE,
    activo BOOLEAN DEFAULT TRUE
);
"""),
("cat_motivo_baja_prospecto", """
CREATE TABLE IF NOT EXISTS cat_motivo_baja_prospecto (
    id     SERIAL PRIMARY KEY,
    valor  TEXT NOT NULL UNIQUE,
    activo BOOLEAN DEFAULT TRUE
);
"""),

# ── seeds catálogos ───────────────────────────────────────────────────────
("seed cat_tipo_op", """
INSERT INTO cat_tipo_op (valor, etiqueta, orden) VALUES
    ('VENTA',       'VENTA',       0),
    ('RENTA',       'RENTA',       1),
    ('VENTA/RENTA', 'VENTA/RENTA', 2)
ON CONFLICT (valor) DO NOTHING;
"""),
("seed cat_sector", """
INSERT INTO cat_sector (valor, etiqueta, orden) VALUES
    ('RESIDENCIAL',  'RESIDENCIAL',  0),
    ('COMERCIAL',    'COMERCIAL',    1),
    ('INDUSTRIAL',   'INDUSTRIAL',   2),
    ('AGROPECUARIO', 'AGROPECUARIO', 3)
ON CONFLICT (valor) DO NOTHING;
"""),
("seed cat_tipo_prop", """
INSERT INTO cat_tipo_prop (valor, etiqueta, sector, orden) VALUES
    ('BOD',   'BODEGA',                'COMERCIAL',    0),
    ('BODI',  'BODEGA',                'INDUSTRIAL',   1),
    ('CASA',  'CASA',                  'RESIDENCIAL',  2),
    ('CASAC', 'CASA COMERCIAL',        'RESIDENCIAL',  3),
    ('COND',  'CASA EN CONDOMINIO',    'RESIDENCIAL',  4),
    ('CEN',   'CENTRO COMERCIAL',      'COMERCIAL',    5),
    ('CONDC', 'CONDOMINIO COMERCIAL',  'COMERCIAL',    6),
    ('CONS',  'CONSULTORIO COMERCIAL', 'COMERCIAL',    7),
    ('DEP',   'DEPARTAMENTO',          'RESIDENCIAL',  8),
    ('DES',   'DESARROLLO',            'RESIDENCIAL',  9),
    ('EDI',   'EDIFICIO',              'RESIDENCIAL',  10),
    ('EDIC',  'EDIFICIO COMERCIAL',    'COMERCIAL',    11),
    ('FAB',   'FABRICA INDUSTRIAL',    'INDUSTRIAL',   12),
    ('FIN',   'FINCA/RANCHO',          'AGROPECUARIO', 13),
    ('FINC',  'FINCA/RANCHO COMERCIAL','COMERCIAL',    14),
    ('HOS',   'HOSPITAL COMERCIAL',    'COMERCIAL',    15),
    ('HOT',   'HOTEL COMERCIAL',       'COMERCIAL',    16),
    ('LOC',   'LOCAL COMERCIAL',       'COMERCIAL',    17),
    ('NAV',   'NAVE INDUSTRIAL',       'INDUSTRIAL',   18),
    ('OFI',   'OFICINA COMERCIAL',     'COMERCIAL',    19),
    ('PAR',   'PARQUE INDUSTRIAL',     'INDUSTRIAL',   20),
    ('PLA',   'PLAZA COMERCIAL',       'COMERCIAL',    21),
    ('TER',   'TERRENO',               'COMERCIAL',    22),
    ('TERC',  'TERRENO COMERCIAL',     'COMERCIAL',    23),
    ('TERI',  'TERRENO INDUSTRIAL',    'INDUSTRIAL',   24),
    ('TERR',  'TERRENO RESIDENCIAL',   'RESIDENCIAL',  25)
ON CONFLICT (valor) DO NOTHING;
"""),
("seed cat_motivo_baja", """
INSERT INTO cat_motivo_baja (valor) VALUES
    ('PRECIO NO COMPETITIVO'), ('PROPIETARIO RETIRO'), ('DUPLICADO'),
    ('SIN ESCRITURAS'), ('FUERA DE ZONA'), ('PERMUTA'), ('OTRO')
ON CONFLICT (valor) DO NOTHING;
"""),
("seed cat_motivo_baja_prospecto", """
INSERT INTO cat_motivo_baja_prospecto (valor) VALUES
    ('ENCONTRO PROPIEDAD'), ('COMPRO DIRECTO'), ('PRESUPUESTO INSUFICIENTE'),
    ('YA NO BUSCA'), ('SIN RESPUESTA'), ('FUERA DE ZONA'), ('DUPLICADO'), ('OTRO')
ON CONFLICT (valor) DO NOTHING;
"""),

# ── índices ───────────────────────────────────────────────────────────────
("idx propiedades tipo_op",  "CREATE INDEX IF NOT EXISTS idx_propiedades_tipo_op  ON propiedades(tipo_op)"),
("idx propiedades sector",   "CREATE INDEX IF NOT EXISTS idx_propiedades_sector   ON propiedades(sector)"),
("idx propiedades asesor",   "CREATE INDEX IF NOT EXISTS idx_propiedades_asesor   ON propiedades(asesor)"),
("idx propiedades fecha",    "CREATE INDEX IF NOT EXISTS idx_propiedades_fecha    ON propiedades(fecha)"),
("idx prospectos status",    "CREATE INDEX IF NOT EXISTS idx_prospectos_status    ON prospectos(status)"),
("idx prospectos asesor",    "CREATE INDEX IF NOT EXISTS idx_prospectos_asesor    ON prospectos(asesor)"),
("idx prospectos search",    "CREATE INDEX IF NOT EXISTS idx_prospectos_search    ON prospectos USING GIN(search_vector)"),
("idx logs fecha",           "CREATE INDEX IF NOT EXISTS idx_logs_fecha           ON logs(fecha)"),
("idx logs user_id",         "CREATE INDEX IF NOT EXISTS idx_logs_user_id         ON logs(user_id)"),

# ── triggers search_vector ────────────────────────────────────────────────
("fn search propiedades", """
CREATE OR REPLACE FUNCTION fn_update_search_vector_propiedades()
RETURNS trigger LANGUAGE plpgsql AS $func$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.propietario,''))), 'A') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.area,''))),        'B') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.tipo_prop,''))),   'C') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.descripcion,''))), 'D') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.asesor,''))),      'D');
    RETURN NEW;
END;
$func$;
"""),
("fn search prospectos", """
CREATE OR REPLACE FUNCTION fn_update_search_vector_prospectos()
RETURNS trigger LANGUAGE plpgsql AS $func$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.propietario,''))), 'A') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.area,''))),        'B') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.tipo_prop,''))),   'C') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.descripcion,''))), 'D') ||
        setweight(to_tsvector('spanish', unaccent(COALESCE(NEW.asesor,''))),      'D');
    RETURN NEW;
END;
$func$;
"""),
("trigger search propiedades", """
DROP TRIGGER IF EXISTS tg_search_propiedades ON propiedades;
CREATE TRIGGER tg_search_propiedades
BEFORE INSERT OR UPDATE ON propiedades
FOR EACH ROW EXECUTE FUNCTION fn_update_search_vector_propiedades();
"""),
("trigger search prospectos", """
DROP TRIGGER IF EXISTS tg_search_prospectos ON prospectos;
CREATE TRIGGER tg_search_prospectos
BEFORE INSERT OR UPDATE ON prospectos
FOR EACH ROW EXECUTE FUNCTION fn_update_search_vector_prospectos();
"""),

# ── repoblar search_vector ────────────────────────────────────────────────
("repoblar search propiedades", """
UPDATE propiedades SET search_vector =
    setweight(to_tsvector('spanish', unaccent(COALESCE(propietario,''))), 'A') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(area,''))),        'B') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(tipo_prop,''))),   'C') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(descripcion,''))), 'D') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(asesor,''))),      'D');
"""),
("repoblar search prospectos", """
UPDATE prospectos SET search_vector =
    setweight(to_tsvector('spanish', unaccent(COALESCE(propietario,''))), 'A') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(area,''))),        'B') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(tipo_prop,''))),   'C') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(descripcion,''))), 'D') ||
    setweight(to_tsvector('spanish', unaccent(COALESCE(asesor,''))),      'D');
"""),
]

def main():
    import sys
    def log(msg):
        print(msg, flush=True)

    is_local = "localhost" in RENDER_URL or "127.0.0.1" in RENDER_URL
    destino  = "local" if is_local else "Render"
    sslmode  = "disable" if is_local else "require"
    log(f"Conectando a {destino}...")
    conn = psycopg2.connect(RENDER_URL, sslmode=sslmode)
    conn.autocommit = True
    ok = err = 0
    total = len(STEPS)
    with conn.cursor() as cur:
        for i, (label, sql) in enumerate(STEPS, 1):
            log(f"[{i}/{total}] {label}...")
            try:
                cur.execute(sql)
                log(f"  -> OK")
                ok += 1
            except Exception as e:
                log(f"  -> ERR: {e}")
                err += 1
    conn.close()
    log(f"\nListo: {ok}/{total} OK, {err} errores.")

if __name__ == "__main__":
    main()
