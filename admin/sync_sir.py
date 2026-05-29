"""
Lee propiedades del SIR de RE/MAX y las sincroniza con la BD de Render.

Uso:
    # Solo mostrar en pantalla (sin tocar BD)
    python admin/sync_sir.py --usuario rtfelix --contrasena remax2025

    # Sincronizar a Render
    python admin/sync_sir.py --usuario rtfelix --contrasena remax2025 --sync --db-url "postgresql://..."

    # Dry-run (muestra qué haría sin escribir)
    python admin/sync_sir.py --usuario rtfelix --contrasena remax2025 --sync --dry-run --db-url "postgresql://..."

Variables de entorno opcionales:
    SIR_USUARIO      SIR_CONTRASENA
    DATABASE_URL     (URL externa de Render)
"""

import os, sys, argparse
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests

# ── Endpoints ─────────────────────────────────────────────────────────────────
LOGIN_URL     = "https://remax.com.mx/cuentapublico/ingreso"
DATATABLE_URL = "https://remax.com.mx/ajax/FetchPropiedadDataTable/"
LISTINGS_URL  = "https://remax.com.mx/admin/manejarpropiedades"

SIR_USUARIO    = os.getenv("SIR_USUARIO", "")
SIR_CONTRASENA = os.getenv("SIR_CONTRASENA", "")
DATABASE_URL   = os.getenv("DATABASE_URL", "")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-MX,es;q=0.9",
    "X-Requested-With": "XMLHttpRequest",
}

# ── Mapeos ────────────────────────────────────────────────────────────────────
OPERACION_MAP = {"1": "VENTA", "2": "RENTA"}

TIPO_MAP = {
    "1":  "CASA",
    "2":  "CASA EN CONDOMINIO",
    "3":  "DEPARTAMENTO",
    "4":  "DEPARTAMENTO EN CONDOMINIO",
    "5":  "EDIFICIO",
    "6":  "DESARROLLO",
    "7":  "TERRENO",
    "8":  "RANCHO",
    "9":  "LOCAL COMERCIAL",
    "10": "TERRENO COMERCIAL",
    "11": "BODEGA",
    "12": "OFICINA",
    "13": "EDIFICIO COMERCIAL",
    "14": "HOTEL",
    "15": "NAVE INDUSTRIAL",
    "16": "CASA DE CAMPO",
    "17": "VILLA",
    "18": "PENTHOUSE",
    "19": "LOFT",
    "20": "STUDIO",
    "21": "TERRENO RESIDENCIAL",
    "22": "RANCHO GANADERO",
    "23": "TERRENO INDUSTRIAL",
}


def tipo_prop_from_sir(row):
    return TIPO_MAP.get(str(row.get("tipo", "")), (row.get("tipo_nombre") or "").upper())

def tipo_op_from_sir(row):
    return OPERACION_MAP.get(str(row.get("operacion", "")), "VENTA")

def clasificacion_from_sir(row):
    return "E" if str(row.get("exclusiva", "0")) == "1" else "I"

def sector_from_sir(row):
    return (row.get("sector") or "").upper()

def asesor_from_sir(row):
    nombre   = (row.get("nombre")   or "").strip()
    apellido = (row.get("apellido") or "").strip()
    return f"{nombre} {apellido}".strip().upper()

def precio_from_sir(row):
    try:
        return int(float(row.get("mxn_corriente") or 0))
    except (ValueError, TypeError):
        return 0

def link_sir_from_sir(row):
    clave   = row.get("clave") or ""
    oficina = str(row.get("oficina_id", ""))
    if not clave:
        return None
    if oficina and clave.endswith(f"-{oficina}"):
        clave = clave[: -(len(oficina) + 1)]
    clave = clave[3:]
    return f"https://remax.com.mx/propiedad/{clave}"

def coords_from_sir(row):
    try:
        lat = float(row.get("latitud") or 0) or None
        lng = float(row.get("longitud") or 0) or None
    except (ValueError, TypeError):
        lat = lng = None
    return lat, lng

def maps_from_sir(row):
    lat, lng = coords_from_sir(row)
    if lat and lng:
        return f"https://maps.google.com/?q={lat},{lng}"
    return None

def area_from_sir(row):
    return (row.get("calle") or "").strip().upper() or None

def status_from_sir(row):
    archivado = str(row.get("archivado", "0"))
    publicar  = str(row.get("publicar",  "1"))
    return "BAJA" if archivado == "1" or publicar == "0" else "ACTIVO"


# ── Login ──────────────────────────────────────────────────────────────────────
def crear_sesion(usuario, contrasena):
    from bs4 import BeautifulSoup

    s = requests.Session()
    s.headers.update(HEADERS)

    r = s.get(LOGIN_URL, timeout=30)
    r.raise_for_status()

    soup    = BeautifulSoup(r.text, "html.parser")
    payload = {"usuario": usuario, "contrasena": contrasena, "ingreso": "Ingreso"}
    for inp in soup.find_all("input", {"type": "hidden"}):
        nombre = inp.get("name", "")
        valor  = inp.get("value", "")
        if nombre:
            payload[nombre] = valor

    r2 = s.post(LOGIN_URL, data=payload, timeout=30, allow_redirects=True)
    r2.raise_for_status()

    if "ingreso" in r2.url and "admin" not in r2.url:
        print("ERROR: Login fallido. Verifica usuario y contrasena.")
        sys.exit(1)

    print(f"Login exitoso -> {r2.url}")
    return s


# ── Fetch propiedades ──────────────────────────────────────────────────────────
def fetch_propiedades_sir(sesion):
    from bs4 import BeautifulSoup

    print("   Cargando dashboard admin...")
    sesion.get("https://remax.com.mx/admin", timeout=30, allow_redirects=True)

    print("   Cargando pagina de propiedades...")
    r_page = sesion.get(LISTINGS_URL, timeout=30)
    r_page.raise_for_status()

    soup = BeautifulSoup(r_page.text, "html.parser")
    csrf = ""
    meta = soup.find("meta", {"name": "csrf-token"})
    if meta:
        csrf = meta.get("content", "")
    else:
        inp = soup.find("input", {"name": "_token"})
        if inp:
            csrf = inp.get("value", "")

    if csrf:
        print(f"   CSRF token: {csrf[:20]}...")
        sesion.headers["X-CSRF-TOKEN"] = csrf

    ajax_headers = {
        "Referer":          LISTINGS_URL,
        "X-Requested-With": "XMLHttpRequest",
        "Accept":           "application/json, text/javascript, */*; q=0.01",
    }

    cols = [
        ("agente_id",        False, True),
        ("sector",           False, True),
        ("operacion",        False, True),
        ("exclusiva",        False, True),
        ("destacado",        False, True),
        ("tipo_nombre",      True,  True),
        ("mxn_corriente",    False, True),
        ("fecha_publica",    False, True),
        ("fecha_expiracion", False, True),
        ("clave",            True,  False),
        ("calle",            True,  False),
        ("fechas",           False, False),
        ("publicar",         False, True),
        ("publicar_portal",  False, True),
        ("nombre",           True,  True),
        ("editar",           False, False),
        ("editar",           False, False),
        ("cerrado",          False, False),
        ("archivado",        False, False),
        ("oficina_id",       False, True),
        ("propuesta",        False, True),
        ("venta_pendiente",  False, True),
    ]

    payload = {}
    for i, (data_key, searchable, orderable) in enumerate(cols):
        payload[f"columns[{i}][data]"]          = data_key
        payload[f"columns[{i}][name]"]          = ""
        payload[f"columns[{i}][searchable]"]    = "true" if searchable else "false"
        payload[f"columns[{i}][orderable]"]     = "true" if orderable  else "false"
        payload[f"columns[{i}][search][value]"] = ""
        payload[f"columns[{i}][search][regex]"] = "false"

    payload.update({
        "draw":                "1",
        "order[0][column]":    "7",
        "order[0][dir]":       "desc",
        "start":               "0",
        "length":              "1000",
        "search[value]":       "",
        "search[regex]":       "false",
        "agente_id":           "",
        "sector":              "",
        "operacion":           "",
        "exclusiva":           "",
        "propuesta":           "",
        "venta_pendiente":     "",
        "destacado":           "",
        "portal":              "",
        "manta_colocada":      "",
        "publicar_collection": "",
        "tipo_propiedad":      "",
        "archivado":           "0",
        "porexpirar":          "false",
        "expirado":            "false",
        "cerrado":             "0",
        "publicar":            "1",
        "controller":          "admin",
        "bbox_min_lat":        "",
        "bbox_min_lng":        "",
        "bbox_max_lat":        "",
        "bbox_max_lng":        "",
        "polygon_coords":      "",
        "include_no":          "",
    })
    if csrf:
        payload["_token"] = csrf

    print(f"   Llamando a {DATATABLE_URL} ...")
    r = sesion.post(DATATABLE_URL, data=payload, headers=ajax_headers, timeout=60)
    r.raise_for_status()

    try:
        data = r.json()
    except Exception:
        print(f"ERROR: No se pudo parsear JSON.")
        print(f"Content-Type: {r.headers.get('Content-Type', '')}")
        print(f"Respuesta: {r.text[:500]}")
        sys.exit(1)

    total = data.get("recordsTotal", 0)
    rows  = data.get("data", [])
    print(f"   recordsTotal={total}, recibidos={len(rows)}")

    if total > len(rows) and total > 0:
        payload["length"] = str(total + 100)
        r2   = sesion.post(DATATABLE_URL, data=payload, headers=ajax_headers, timeout=120)
        rows = r2.json().get("data", [])

    print(f"SIR: {len(rows)} propiedades obtenidas (total reportado: {total})")
    return rows


# ── Mostrar en pantalla ────────────────────────────────────────────────────────
def mostrar(rows):
    print(f"\n{'#':<4} {'CLAVE':<22} {'ASESOR':<25} {'OP':<6} {'TIPO':<25} {'SECTOR':<20} {'PRECIO':>14} {'C':<2} {'STATUS'}")
    print("-" * 125)
    for i, row in enumerate(rows, 1):
        clave     = row.get("clave", "")
        asesor    = asesor_from_sir(row)
        tipo_op   = tipo_op_from_sir(row)
        tipo_prop = tipo_prop_from_sir(row)
        sector    = sector_from_sir(row)
        precio    = precio_from_sir(row)
        clas      = clasificacion_from_sir(row)
        status    = status_from_sir(row)
        print(f"{i:<4} {clave:<22} {asesor:<25} {tipo_op:<6} {tipo_prop:<25} {sector:<20} ${precio:>13,.0f} {clas:<2} {status}")
    print("-" * 125)
    print(f"Total: {len(rows)} propiedades\n")


# ── Detalle de propiedad (visita página editar) ───────────────────────────────
def fetch_detalle(sesion, propiedad_id):
    import re, json
    from bs4 import BeautifulSoup

    url  = f"https://remax.com.mx/admin/editarpropiedad/{propiedad_id}"
    resp = sesion.get(url, timeout=30)
    if resp.status_code != 200:
        return {}
    m = re.search(r"var property_data\s*=\s*(\{.+?\});", resp.text, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(m.group(1))
    except Exception:
        return {}


def propiedad_id_from_clave(clave, oficina_id):
    c = clave
    if oficina_id and c.endswith(f"-{oficina_id}"):
        c = c[: -(len(str(oficina_id)) + 1)]
    return c[3:]


def limpiar_html(texto):
    if not texto:
        return ""
    from bs4 import BeautifulSoup
    return BeautifulSoup(texto, "html.parser").get_text(separator=" ").strip()


# ── Sincronizar a Render -> propiedades_sir ────────────────────────────────────
DDL_PROPIEDADES_SIR = """
CREATE TABLE IF NOT EXISTS propiedades_sir (
    id               SERIAL PRIMARY KEY,
    clave            TEXT UNIQUE NOT NULL,
    agente_id        TEXT,
    oficina_id       TEXT,
    asesor           TEXT,
    operacion        TEXT,
    tipo_op          TEXT,
    tipo             TEXT,
    tipo_prop        TEXT,
    sector           TEXT,
    calle            TEXT,
    propietario      TEXT,
    zona             TEXT,
    colonia_nombre   TEXT,
    mxn_corriente    NUMERIC,
    mxn_original     NUMERIC,
    m2_terreno       NUMERIC,
    m2_construccion  NUMERIC,
    cuartos          INTEGER,
    banos            NUMERIC,
    descripcion      TEXT,
    exclusiva        BOOLEAN,
    clasificacion    TEXT,
    destacado        BOOLEAN,
    publicar         BOOLEAN,
    publicar_portal  BOOLEAN,
    archivado        BOOLEAN,
    cerrado          BOOLEAN,
    propuesta        BOOLEAN,
    venta_pendiente  BOOLEAN,
    fecha_publica    TEXT,
    fecha_expiracion TEXT,
    latitud          DOUBLE PRECISION,
    longitud         DOUBLE PRECISION,
    link_sir         TEXT,
    maps             TEXT,
    status           TEXT,
    sincronizado_at  TIMESTAMP DEFAULT NOW()
);
"""

ALTER_NUEVOS_CAMPOS = [
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS propietario     TEXT",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS zona            TEXT",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS colonia_nombre  TEXT",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS mxn_original    NUMERIC",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS m2_terreno      NUMERIC",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS m2_construccion NUMERIC",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS cuartos         INTEGER",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS banos           NUMERIC",
    "ALTER TABLE propiedades_sir ADD COLUMN IF NOT EXISTS descripcion     TEXT",
]


def sincronizar(rows, db_url, sesion, dry_run=False):
    import psycopg2
    import psycopg2.extras

    print(f"Conectando a Render ({db_url[:40]}...)...")
    conn = psycopg2.connect(
        db_url,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
        cursor_factory=psycopg2.extras.RealDictCursor,
    )

    insertadas   = 0
    actualizadas = 0

    with conn.cursor() as cur:
        if not dry_run:
            cur.execute(DDL_PROPIEDADES_SIR)
            for sql in ALTER_NUEVOS_CAMPOS:
                cur.execute(sql)
            print("Tabla 'propiedades_sir' lista.")

        total = len(rows)
        for i, row in enumerate(rows, 1):
            clave = (row.get("clave") or "").strip()
            if not clave:
                continue

            oficina_id  = str(row.get("oficina_id") or "")
            prop_id     = propiedad_id_from_clave(clave, oficina_id)
            lat, lng    = coords_from_sir(row)

            # Obtener detalle individual
            print(f"  [{i}/{total}] {clave} ...", end=" ", flush=True)
            detalle = fetch_detalle(sesion, prop_id)

            try:
                m2t    = float(detalle.get("m2_terreno")     or 0) or None
                m2c    = float(detalle.get("m2_construccion") or 0) or None
                cuartos= int(detalle.get("cuartos") or 0) or None
                banos  = float(detalle.get("banos")  or 0) or None
            except (ValueError, TypeError):
                m2t = m2c = cuartos = banos = None

            try:
                mxn_orig = float(detalle.get("mxn_original") or 0) or None
            except (ValueError, TypeError):
                mxn_orig = None

            zona          = (detalle.get("zona")          or "").strip().upper() or None
            colonia_nombre= (detalle.get("colonia_nombre") or "").strip().upper() or None
            cn = (detalle.get("cliente_nombre")   or "").strip()
            ca = (detalle.get("cliente_apellido") or "").strip()
            propietario   = f"{cn} {ca}".strip().upper() or None
            descripcion   = limpiar_html(detalle.get("descripcion")) or None

            vals = {
                "clave":            clave,
                "agente_id":        str(row.get("agente_id") or ""),
                "oficina_id":       oficina_id,
                "asesor":           asesor_from_sir(row),
                "operacion":        str(row.get("operacion") or ""),
                "tipo_op":          tipo_op_from_sir(row),
                "tipo":             str(row.get("tipo") or ""),
                "tipo_prop":        tipo_prop_from_sir(row),
                "sector":           sector_from_sir(row),
                "calle":            (row.get("calle") or "").strip().upper(),
                "propietario":      propietario,
                "zona":             zona,
                "colonia_nombre":   colonia_nombre,
                "mxn_corriente":    precio_from_sir(row),
                "mxn_original":     mxn_orig,
                "m2_terreno":       m2t,
                "m2_construccion":  m2c,
                "cuartos":          cuartos,
                "banos":            banos,
                "descripcion":      descripcion,
                "exclusiva":        str(row.get("exclusiva", "0")) == "1",
                "clasificacion":    clasificacion_from_sir(row),
                "destacado":        str(row.get("destacado",        "0")) == "1",
                "publicar":         str(row.get("publicar",         "1")) == "1",
                "publicar_portal":  str(row.get("publicar_portal",  "0")) == "1",
                "archivado":        str(row.get("archivado",        "0")) == "1",
                "cerrado":          str(row.get("cerrado",          "0")) == "1",
                "propuesta":        str(row.get("propuesta",        "0")) == "1",
                "venta_pendiente":  str(row.get("venta_pendiente",  "0")) == "1",
                "fecha_publica":    str(row.get("fecha_publica")    or ""),
                "fecha_expiracion": str(row.get("fecha_expiracion") or ""),
                "latitud":          lat,
                "longitud":         lng,
                "link_sir":         link_sir_from_sir(row),
                "maps":             maps_from_sir(row),
                "status":           status_from_sir(row),
            }

            if not dry_run:
                cur.execute("""
                    INSERT INTO propiedades_sir
                        (clave, agente_id, oficina_id, asesor, operacion, tipo_op,
                         tipo, tipo_prop, sector, calle, propietario, zona, colonia_nombre,
                         mxn_corriente, mxn_original, m2_terreno, m2_construccion,
                         cuartos, banos, descripcion, exclusiva, clasificacion, destacado,
                         publicar, publicar_portal, archivado, cerrado, propuesta,
                         venta_pendiente, fecha_publica, fecha_expiracion,
                         latitud, longitud, link_sir, maps, status, sincronizado_at)
                    VALUES
                        (%(clave)s, %(agente_id)s, %(oficina_id)s, %(asesor)s,
                         %(operacion)s, %(tipo_op)s, %(tipo)s, %(tipo_prop)s,
                         %(sector)s, %(calle)s, %(propietario)s, %(zona)s, %(colonia_nombre)s,
                         %(mxn_corriente)s, %(mxn_original)s, %(m2_terreno)s,
                         %(m2_construccion)s, %(cuartos)s, %(banos)s, %(descripcion)s,
                         %(exclusiva)s, %(clasificacion)s, %(destacado)s,
                         %(publicar)s, %(publicar_portal)s, %(archivado)s,
                         %(cerrado)s, %(propuesta)s, %(venta_pendiente)s,
                         %(fecha_publica)s, %(fecha_expiracion)s,
                         %(latitud)s, %(longitud)s, %(link_sir)s, %(maps)s,
                         %(status)s, NOW())
                    ON CONFLICT (clave) DO UPDATE SET
                        agente_id        = EXCLUDED.agente_id,
                        asesor           = EXCLUDED.asesor,
                        operacion        = EXCLUDED.operacion,
                        tipo_op          = EXCLUDED.tipo_op,
                        tipo_prop        = EXCLUDED.tipo_prop,
                        sector           = EXCLUDED.sector,
                        calle            = EXCLUDED.calle,
                        propietario      = EXCLUDED.propietario,
                        zona             = EXCLUDED.zona,
                        colonia_nombre   = EXCLUDED.colonia_nombre,
                        mxn_corriente    = EXCLUDED.mxn_corriente,
                        mxn_original     = EXCLUDED.mxn_original,
                        m2_terreno       = EXCLUDED.m2_terreno,
                        m2_construccion  = EXCLUDED.m2_construccion,
                        cuartos          = EXCLUDED.cuartos,
                        banos            = EXCLUDED.banos,
                        descripcion      = EXCLUDED.descripcion,
                        exclusiva        = EXCLUDED.exclusiva,
                        clasificacion    = EXCLUDED.clasificacion,
                        destacado        = EXCLUDED.destacado,
                        publicar         = EXCLUDED.publicar,
                        publicar_portal  = EXCLUDED.publicar_portal,
                        archivado        = EXCLUDED.archivado,
                        cerrado          = EXCLUDED.cerrado,
                        propuesta        = EXCLUDED.propuesta,
                        venta_pendiente  = EXCLUDED.venta_pendiente,
                        fecha_publica    = EXCLUDED.fecha_publica,
                        fecha_expiracion = EXCLUDED.fecha_expiracion,
                        latitud          = EXCLUDED.latitud,
                        longitud         = EXCLUDED.longitud,
                        link_sir         = EXCLUDED.link_sir,
                        maps             = EXCLUDED.maps,
                        status           = EXCLUDED.status,
                        sincronizado_at  = NOW()
                    RETURNING (xmax = 0) AS es_nuevo
                """, vals)
                es_nuevo = cur.fetchone()["es_nuevo"]
            else:
                es_nuevo = True

            tag = "NEW" if es_nuevo else "ACT"
            print(f"{tag} | m2t={m2t} m2c={m2c} cuartos={cuartos} colonia={colonia_nombre}")
            if es_nuevo:
                insertadas += 1
            else:
                actualizadas += 1

            if not dry_run and i % 20 == 0:
                conn.commit()

    if not dry_run:
        conn.commit()
    conn.close()

    prefijo = "[DRY RUN] " if dry_run else ""
    print(f"\n{prefijo}Resultado en 'propiedades_sir':")
    print(f"  Nuevas      : {insertadas}")
    print(f"  Actualizadas: {actualizadas}")
    print(f"  Total SIR   : {len(rows)}")


# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="SIR RE/MAX -> Render")
    parser.add_argument("--usuario",    default=SIR_USUARIO)
    parser.add_argument("--contrasena", default=SIR_CONTRASENA)
    parser.add_argument("--sync",       action="store_true",
                        help="Sincronizar a la BD de Render (default: solo mostrar)")
    parser.add_argument("--dry-run",    action="store_true",
                        help="Con --sync: muestra cambios sin escribir en la BD")
    parser.add_argument("--db-url",     default=DATABASE_URL,
                        help="URL externa de Render (o variable DATABASE_URL)")
    args = parser.parse_args()

    if not args.usuario or not args.contrasena:
        print("Faltan credenciales SIR. Usa --usuario y --contrasena")
        sys.exit(1)

    if args.sync and not args.db_url:
        print("Falta --db-url o variable DATABASE_URL para sincronizar.")
        sys.exit(1)

    print(f"Iniciando sesion como '{args.usuario}'...")
    sesion = crear_sesion(args.usuario, args.contrasena)

    print("Obteniendo propiedades del SIR...")
    rows = fetch_propiedades_sir(sesion)

    mostrar(rows)

    if args.sync:
        if args.dry_run:
            print("[DRY RUN] No se escribira nada en la BD.\n")
        sincronizar(rows, db_url=args.db_url, sesion=sesion, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
