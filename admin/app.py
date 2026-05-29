"""
Panel de administración web para la base de datos del bot inmobiliario.
Ejecutar: python admin/app.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Cargar .env local si existe (ambiente de desarrollo/pruebas)
# Usa asignacion directa para que .env SIEMPRE sobreescriba variables del sistema
_env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_env_path):
    with open(_env_path) as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                os.environ[_k.strip()] = _v.strip()

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify
)
import psycopg2
import psycopg2.extras
import psycopg2.pool
from functools import wraps
from datetime import datetime, timedelta
from werkzeug.security import generate_password_hash, check_password_hash
import shutil
import tempfile
import io
import threading
import requests as _requests

app = Flask(__name__, static_folder="images", static_url_path="/images")
app.secret_key = os.getenv("ADMIN_SECRET_KEY", "cambiar-en-produccion-123")


# ── Google Drive (lazy init) ──────────────────────────────────────
_drive_service = None

def get_drive():
    global _drive_service
    if _drive_service:
        return _drive_service
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        tok = os.getenv("GOOGLE_TOKEN_JSON")
        if tok:
            import json as _j
            creds = Credentials.from_authorized_user_info(_j.loads(tok))
        else:
            creds = Credentials.from_authorized_user_file("token.json")
        _drive_service = build("drive", "v3", credentials=creds)
        return _drive_service
    except Exception as e:
        print(f"⚠️  Drive init error: {e}")
        return None

_DRIVE_FOLDER_ID = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "")

def _drive_crear_carpeta(nombre: str) -> str | None:
    svc = get_drive()
    if not svc or not _DRIVE_FOLDER_ID:
        return None
    meta = {"name": nombre, "mimeType": "application/vnd.google-apps.folder",
            "parents": [_DRIVE_FOLDER_ID]}
    return svc.files().create(body=meta, fields="id").execute().get("id")

def _drive_crear_subcarpeta(nombre: str, parent_id: str) -> str | None:
    svc = get_drive()
    if not svc:
        return None
    meta = {"name": nombre, "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id]}
    return svc.files().create(body=meta, fields="id").execute().get("id")

def _drive_subir_bytes(nombre: str, data: bytes, mimetype: str, folder_id: str) -> None:
    from googleapiclient.http import MediaIoBaseUpload
    svc = get_drive()
    if not svc:
        return
    meta  = {"name": nombre, "parents": [folder_id]}
    media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mimetype, resumable=False)
    svc.files().create(body=meta, media_body=media).execute()

def _drive_hacer_publico(folder_id: str) -> None:
    svc = get_drive()
    if not svc:
        return
    try:
        svc.permissions().create(
            fileId=folder_id,
            body={"type": "anyone", "role": "reader"},
        ).execute()
    except Exception as e:
        print(f"⚠️  Drive permisos error: {e}")


# ── DB: connection pool (ThreadedConnectionPool = thread-safe) ────
_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock    = __import__("threading").Lock()
_pool_fail_at: float | None = None  # monotonic timestamp de la última falla; None = nunca falló
_POOL_RETRY_S: float = 15.0         # no reintentar antes de N segundos tras una falla

_LOCK_TIMEOUT_S: float = 8.0  # max espera para adquirir _pool_lock

def get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """
    Devuelve el pool de conexiones.
    Tras un fallo de conexión, espera _POOL_RETRY_S antes de reintentar
    (fail-fast) para no acumular bloqueos de 5 s por query.
    El lock de creación tiene timeout de _LOCK_TIMEOUT_S para que
    el gunicorn worker nunca espere >60 s y muera por WORKER TIMEOUT.
    """
    import time as _time
    global _pool, _pool_fail_at
    if _pool is not None and not _pool.closed:
        return _pool
    # fail-fast si ya falló y el cooldown no expiró
    if (_pool_fail_at is not None
            and _time.monotonic() - _pool_fail_at < _POOL_RETRY_S):
        raise RuntimeError("DB no disponible (reintentando en breve)")
    # Adquirir con timeout para no bloquear al worker indefinidamente
    acquired = _pool_lock.acquire(timeout=_LOCK_TIMEOUT_S)
    if not acquired:
        raise RuntimeError("DB no disponible (pool lock timeout)")
    try:
        if _pool is not None and not _pool.closed:
            return _pool
        DATABASE_URL = (
            os.getenv("DATABASE_URL") or
            os.getenv("DATABASE_PUBLIC_URL")
        )
        if not DATABASE_URL:
            raise RuntimeError("Falta DATABASE_URL o DATABASE_PUBLIC_URL")
        _is_local = "localhost" in DATABASE_URL or "127.0.0.1" in DATABASE_URL
        _sslmode  = "disable" if _is_local else "require"
        try:
            _pool = psycopg2.pool.ThreadedConnectionPool(
                1, 5,
                DATABASE_URL,
                sslmode=_sslmode,
                connect_timeout=5,
                cursor_factory=psycopg2.extras.RealDictCursor,
            )
        except Exception:
            _pool_fail_at = _time.monotonic()
            raise
    finally:
        _pool_lock.release()
    return _pool

def get_db():
    return get_pool().getconn()

def release_db(conn):
    try:
        get_pool().putconn(conn)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


def query(sql, params=(), fetchone=False):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            if fetchone:
                return cur.fetchone()
            return cur.fetchall()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db(conn)


def execute(sql, params=()):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db(conn)


def query_write(sql, params=()):
    """Ejecuta un INSERT/UPDATE con RETURNING y hace commit. Devuelve lista de filas."""
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.commit()
        return rows
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db(conn)


# ── Telegram Bot API (notificaciones al grupo) ───────────────────
_TG_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
_TG_GROUP_ID  = os.getenv("TELEGRAM_GROUP_ID", "")


def _formatear_precio(valor) -> str:
    try:
        valor = int(str(valor).replace(",", "").replace("$", ""))
        return f"${valor:,.0f}"
    except Exception:
        return str(valor) if valor else "—"


def _tarjeta_propiedad(d: dict) -> str:
    clas      = d.get("clasificacion", "")
    fecha     = d.get("fecha")
    fecha_str = fecha.strftime("%d-%b-%y").lower() if fecha else "—"
    m2t    = d.get("m2t") or "—"
    m2c    = d.get("m2c") or "—"
    status = d.get("status") or "ACTIVO"
    lineas = []
    if clas == "E":
        lineas.append(f"<b>🏢 EXTERNO — {d.get('propietario','')}</b>")
    lineas += [
        f"🏠 <b>{str(d.get('tipo_prop','')).upper()}</b>  {d.get('tipo_op','')}  {d.get('sector','')}",
        f"📍 {d.get('area') or '—'}",
        f"💰 <b>{_formatear_precio(d.get('precio'))}</b>",
        f"📐 MT: {m2t}  |  MC: {m2c}  |  {status}",
        f"👤 {d.get('asesor','—')}  |  ID: {d.get('id','')}  |  🗓 {fecha_str}",
    ]
    if d.get("descripcion"):
        lineas.append(f"\n{d['descripcion']}")
    return "\n".join(lineas)


def _tg_enviar_grupo(texto: str, botones: list | None = None):
    """Envía un mensaje HTML al grupo de Telegram con botones inline opcionales."""
    if not _TG_BOT_TOKEN or not _TG_GROUP_ID:
        print("⚠️  Telegram: faltan TELEGRAM_BOT_TOKEN o TELEGRAM_GROUP_ID")
        return
    payload = {
        "chat_id": _TG_GROUP_ID,
        "text": texto,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if botones:
        import json as _j
        payload["reply_markup"] = _j.dumps({"inline_keyboard": [botones]})
    try:
        r = _requests.post(
            f"https://api.telegram.org/bot{_TG_BOT_TOKEN}/sendMessage",
            json=payload,
            timeout=10,
        )
        if not r.ok:
            print(f"⚠️  Telegram API error {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"⚠️  Telegram send error: {e}")


# ── Google Drive ──────────────────────────────────
_BASE_DIR     = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DRIVE_SVC    = None
_DRIVE_FOLDER = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "")

def _get_drive():
    global _DRIVE_SVC
    if _DRIVE_SVC is None:
        try:
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
            import json as _json
            tok = os.getenv("GOOGLE_TOKEN_JSON")
            if tok:
                creds = Credentials.from_authorized_user_info(_json.loads(tok))
            else:
                creds = Credentials.from_authorized_user_file(
                    os.path.join(_BASE_DIR, "token.json"))
            _DRIVE_SVC = build("drive", "v3", credentials=creds)
        except Exception as e:
            print(f"Drive init error: {e}")
    return _DRIVE_SVC


def _limpiar_nombre_drive(texto):
    import re as _r
    return _r.sub(r"[^a-zA-Z0-9_]", "", str(texto).strip().replace(" ", "_"))[:30]


def _nombre_carpeta(propietario, asesor, area, tipo_op, sector, tipo_prop):
    partes = [propietario, asesor, area, tipo_op, sector, tipo_prop]
    return "_".join(_limpiar_nombre_drive(p) for p in partes if p).upper()[:150]


def _drive_crear_carpeta(nombre, parent_id=None):
    svc = _get_drive()
    if not svc:
        return None
    parent = parent_id or _DRIVE_FOLDER
    meta = {"name": nombre,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent]}
    return svc.files().create(body=meta, fields="id").execute().get("id")


def _drive_buscar_subcarpeta(parent_id, nombre):
    svc = _get_drive()
    if not svc:
        return None
    results = svc.files().list(
        q=(f"'{parent_id}' in parents "
           f"and mimeType='application/vnd.google-apps.folder' "
           f"and name='{nombre}'"),
        fields="files(id,name)"
    ).execute()
    files = results.get("files", [])
    return files[0]["id"] if files else None


def _drive_subir_archivo(ruta, folder_id, nombre_archivo=None):
    svc = _get_drive()
    if not svc:
        return
    from googleapiclient.http import MediaFileUpload
    name  = nombre_archivo or os.path.basename(ruta)
    meta  = {"name": name, "parents": [folder_id]}
    media = MediaFileUpload(ruta, resumable=True)
    svc.files().create(body=meta, media_body=media).execute()


def _procesar_watermark(path):
    """Añade marca de agua con logo (mismo criterio que el bot)."""
    try:
        from PIL import Image
        logo_path = os.path.join(_BASE_DIR, "logo.png")
        img = Image.open(path).convert("RGBA")
        img.thumbnail((1600, 1600))
        if os.path.exists(logo_path):
            logo = Image.open(logo_path).convert("RGBA")
            ancho_logo = int(img.width * 1.25)
            ratio = ancho_logo / logo.width
            logo  = logo.resize((ancho_logo, int(logo.height * ratio)))
            alpha = logo.split()[3].point(lambda p: p * 0.25)
            logo.putalpha(alpha)
            x = (img.width  - logo.width)  // 2
            y = (img.height - logo.height) // 2
            img.paste(logo, (x, y), logo)
        img.convert("RGB").save(path, quality=100, subsampling=0)
    except Exception as e:
        print(f"Watermark error: {e}")


def _drive_obtener_link_publico(file_id):
    """Devuelve URL de vista previa pública de un archivo Drive."""
    return f"https://drive.google.com/uc?id={file_id}&export=view"


def _drive_resolver_o_crear_carpeta(link_drive, propietario, asesor, area,
                                     tipo_op, sector, tipo_prop):
    """
    Devuelve (folder_id, link_drive) resolviendo el ID de la carpeta Drive.
    Si link_drive no tiene ID válido, crea la carpeta con la misma lógica que el bot.
    """
    folder_id = None
    if link_drive and "folders/" in link_drive:
        try:
            folder_id = link_drive.split("folders/")[1].split("?")[0]
        except Exception:
            pass
    if not folder_id:
        nombre    = _nombre_carpeta(propietario, asesor, area, tipo_op, sector, tipo_prop)
        folder_id = _drive_crear_carpeta(nombre)
        if folder_id:
            link_drive = f"https://drive.google.com/drive/folders/{folder_id}"
    return folder_id, link_drive


def _drive_asegurar_subcarpetas(folder_id):
    """Garantiza que existen ORIGINAL y MARCA dentro de folder_id. Devuelve (fid_orig, fid_marca)."""
    fid_orig  = (_drive_buscar_subcarpeta(folder_id, "ORIGINAL")
                 or _drive_crear_carpeta("ORIGINAL", folder_id))
    fid_marca = (_drive_buscar_subcarpeta(folder_id, "MARCA")
                 or _drive_crear_carpeta("MARCA", folder_id))
    return fid_orig, fid_marca


def _drive_listar_fotos_marca(folder_id):
    """
    Lista archivos en la subcarpeta MARCA de folder_id.
    Devuelve lista de {id, name, url, thumb}.
    """
    svc = _get_drive()
    if not svc or not folder_id:
        print(f"_drive_listar_fotos_marca: svc={bool(svc)} folder_id={folder_id}")
        return []
    try:
        # Buscar MARCA con nombre exacto y también listar hijos del folder para debug
        marca_id = _drive_buscar_subcarpeta(folder_id, "MARCA")
        print(f"_drive_listar_fotos_marca: folder_id={folder_id} marca_id={marca_id}")

        if not marca_id:
            # Listar todas las subcarpetas para ver qué nombres tiene
            res_debug = svc.files().list(
                q=f"'{folder_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false",
                fields="files(id,name)"
            ).execute()
            subcarpetas = [f["name"] for f in res_debug.get("files", [])]
            print(f"_drive_listar_fotos_marca: subcarpetas encontradas={subcarpetas}")
            return []

        results = svc.files().list(
            q=(f"'{marca_id}' in parents and trashed=false "
               f"and mimeType != 'application/vnd.google-apps.folder'"),
            fields="files(id,name,mimeType)",
            orderBy="name"
        ).execute()
        archivos = results.get("files", [])
        print(f"_drive_listar_fotos_marca: total={len(archivos)}"
              + (f" tipos={[f['mimeType'] for f in archivos[:3]]}" if archivos else ""))
        fotos = []
        for f in archivos:
            fid = f["id"]
            fotos.append({
                "id":    fid,
                "name":  f["name"],
                "url":   _drive_obtener_link_publico(fid),
                "thumb": f"https://drive.google.com/thumbnail?id={fid}&sz=w200",
            })
        return fotos
    except Exception as e:
        print(f"_drive_listar_fotos_marca error: {e}")
        return []


def _procesar_y_subir_fotos(fotos_fileobjs, propietario, asesor, area,
                             tipo_op, sector, tipo_prop,
                             link_drive_actual=None):
    """
    Crea (o reutiliza) carpeta Drive y sube cada foto a ORIGINAL (original) y
    MARCA (con marca de agua). Los nombres llevan marca de tiempo para no pisar
    archivos existentes.
    Devuelve link_drive (puede ser el mismo link_drive_actual si falla).
    """
    svc = _get_drive()
    if not svc:
        return link_drive_actual

    folder_id, link_drive = _drive_resolver_o_crear_carpeta(
        link_drive_actual, propietario, asesor, area, tipo_op, sector, tipo_prop)
    if not folder_id:
        return link_drive_actual

    fid_orig, fid_marca = _drive_asegurar_subcarpetas(folder_id)

    from datetime import datetime as _dt
    ts = _dt.now().strftime("%Y%m%d_%H%M%S")

    fotos_validas = [fo for fo in fotos_fileobjs if fo and getattr(fo, "filename", None)]
    for i, fileobj in enumerate(fotos_validas):
        nombre_base = f"foto_{ts}_{i:03d}.jpg"
        tmp_orig  = tempfile.mktemp(suffix=".jpg")
        tmp_marca = tempfile.mktemp(suffix=".jpg")
        try:
            fileobj.save(tmp_orig)
            if fid_orig:
                _drive_subir_archivo(tmp_orig, fid_orig, nombre_base)
            if fid_marca:
                shutil.copy(tmp_orig, tmp_marca)
                _procesar_watermark(tmp_marca)
                from googleapiclient.http import MediaFileUpload as _MFU
                svc.files().create(
                    body={"name": nombre_base, "parents": [fid_marca]},
                    media_body=_MFU(tmp_marca, resumable=True),
                    fields="id"
                ).execute()
        except Exception as e:
            print(f"Error subiendo foto {i}: {e}")
        finally:
            for p in (tmp_orig, tmp_marca):
                if os.path.exists(p):
                    os.unlink(p)

    return link_drive


# ── Catálogos con caché en memoria (TTL 5 min) ───
_cat_cache: dict = {"data": None, "expires": datetime.min}

def get_catalogos():
    global _cat_cache
    if _cat_cache["data"] is None or datetime.now() > _cat_cache["expires"]:
        try:
            tipos_op   = list(query("SELECT valor, etiqueta FROM cat_tipo_op  WHERE activo ORDER BY orden"))
            sectores   = list(query("SELECT valor, etiqueta FROM cat_sector   WHERE activo ORDER BY orden"))
            tipos_prop = list(query("SELECT valor, etiqueta, sector FROM cat_tipo_prop WHERE activo ORDER BY sector, orden"))
            _cat_cache["data"]    = (tipos_op, sectores, tipos_prop)
            _cat_cache["expires"] = datetime.now() + timedelta(minutes=5)
        except Exception:
            if _cat_cache["data"] is None:
                _cat_cache["data"] = (
                    [{"valor": v, "etiqueta": v} for v in ["VENTA", "RENTA", "VENTA/RENTA"]],
                    [{"valor": v, "etiqueta": v} for v in ["RESIDENCIAL", "COMERCIAL", "INDUSTRIAL", "AGRICOLA"]],
                    [
                        {"valor": "BOD",  "etiqueta": "BODEGA",          "sector": "COMERCIAL"},
                        {"valor": "BODI", "etiqueta": "BODEGA",          "sector": "INDUSTRIAL"},
                        {"valor": "CASA", "etiqueta": "CASA",            "sector": "RESIDENCIAL"},
                        {"valor": "DEP",  "etiqueta": "DEPARTAMENTO",    "sector": "RESIDENCIAL"},
                        {"valor": "LOC",  "etiqueta": "LOCAL COMERCIAL", "sector": "COMERCIAL"},
                        {"valor": "NAV",  "etiqueta": "NAVE INDUSTRIAL", "sector": "INDUSTRIAL"},
                        {"valor": "TER",  "etiqueta": "TERRENO",         "sector": "COMERCIAL"},
                    ],
                )
    return _cat_cache["data"]


_DB_URL_FOR_ENV = os.getenv("DATABASE_URL", "")
IS_LOCAL_ENV = "localhost" in _DB_URL_FOR_ENV or "127.0.0.1" in _DB_URL_FOR_ENV

@app.context_processor
def inject_globals():
    try:
        tipos_op, sectores, tipos_prop = get_catalogos()
    except Exception as e:
        print(f"inject_globals get_catalogos error: {e}")
        tipos_op, sectores, tipos_prop = [], [], []
    try:
        asesores = query("SELECT nombre FROM usuarios WHERE autorizado=TRUE ORDER BY nombre")
    except Exception as e:
        print(f"inject_globals asesores error: {e}")
        asesores = []
    try:
        motivos_baja = query("SELECT valor FROM cat_motivo_baja WHERE activo ORDER BY valor")
    except Exception as e:
        if "does not exist" not in str(e):
            print(f"inject_globals motivos_baja error: {e}")
        motivos_baja = []
    try:
        motivos_baja_prospecto = query("SELECT valor FROM cat_motivo_baja_prospecto WHERE activo ORDER BY valor")
    except Exception as e:
        if "does not exist" not in str(e):
            print(f"inject_globals motivos_baja_prospecto error: {e}")
        motivos_baja_prospecto = []
    return {
        "now":                      datetime.now(),
        "is_local":                 IS_LOCAL_ENV,
        "session_nombre":           session.get("nombre", ""),
        "session_rol":              session.get("rol", ""),
        "cat_tipos_op":             tipos_op,
        "cat_sectores":             sectores,
        "cat_tipos_prop":           tipos_prop,
        "asesores":                 [r["nombre"] for r in asesores],
        "motivos_baja":             [r["valor"] for r in motivos_baja],
        "motivos_baja_prospecto":   [r["valor"] for r in motivos_baja_prospecto],
    }


def init_db():
    """Garantiza que los objetos esenciales existan. Sin ALTER TABLE sobre tablas de datos."""
    conn = get_db()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            # Extensión necesaria para búsqueda de texto
            cur.execute("CREATE EXTENSION IF NOT EXISTS unaccent")

            # Tablas de catálogos (sólo si no existen)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cat_tipo_op (
                    id       SERIAL PRIMARY KEY,
                    valor    TEXT NOT NULL UNIQUE,
                    etiqueta TEXT NOT NULL,
                    orden    INT  DEFAULT 0,
                    activo   BOOLEAN DEFAULT TRUE
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cat_sector (
                    id       SERIAL PRIMARY KEY,
                    valor    TEXT NOT NULL UNIQUE,
                    etiqueta TEXT NOT NULL,
                    orden    INT  DEFAULT 0,
                    activo   BOOLEAN DEFAULT TRUE
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cat_tipo_prop (
                    id       SERIAL PRIMARY KEY,
                    valor    TEXT NOT NULL UNIQUE,
                    etiqueta TEXT NOT NULL,
                    sector   TEXT NOT NULL,
                    orden    INT  DEFAULT 0,
                    activo   BOOLEAN DEFAULT TRUE
                )
            """)

            # Seed catálogos (upsert seguro, no toca otras tablas)
            for orden, (val, etiq) in enumerate([
                ('VENTA','VENTA'), ('RENTA','RENTA'), ('VENTA/RENTA','VENTA/RENTA')
            ]):
                cur.execute("""
                    INSERT INTO cat_tipo_op (valor, etiqueta, orden)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (valor) DO NOTHING
                """, (val, etiq, orden))

            for orden, val in enumerate(['RESIDENCIAL','COMERCIAL','INDUSTRIAL','AGROPECUARIO']):
                cur.execute("""
                    INSERT INTO cat_sector (valor, etiqueta, orden)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (valor) DO NOTHING
                """, (val, val, orden))

            # Columna etapa en prospectos (pipeline kanban)
            cur.execute("""
                ALTER TABLE prospectos
                ADD COLUMN IF NOT EXISTS etapa TEXT DEFAULT 'NUEVO'
            """)

            # Catálogo de motivos de baja
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cat_motivo_baja (
                    id     SERIAL PRIMARY KEY,
                    valor  TEXT NOT NULL UNIQUE,
                    activo BOOLEAN DEFAULT TRUE
                )
            """)
            for motivo in [
                'PRECIO NO COMPETITIVO', 'PROPIETARIO RETIRÓ', 'DUPLICADO',
                'SIN ESCRITURAS', 'FUERA DE ZONA', 'PERMUTA', 'OTRO'
            ]:
                cur.execute(
                    "INSERT INTO cat_motivo_baja (valor) VALUES (%s) ON CONFLICT (valor) DO NOTHING",
                    (motivo,)
                )

            # Columna motivo_baja en propiedades
            cur.execute("""
                ALTER TABLE propiedades
                ADD COLUMN IF NOT EXISTS motivo_baja TEXT
            """)

            # Catálogo de motivos de baja de PROSPECTOS
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cat_motivo_baja_prospecto (
                    id     SERIAL PRIMARY KEY,
                    valor  TEXT NOT NULL UNIQUE,
                    activo BOOLEAN DEFAULT TRUE
                )
            """)
            for motivo in [
                'ENCONTRÓ PROPIEDAD', 'COMPRÓ DIRECTO', 'PRESUPUESTO INSUFICIENTE',
                'YA NO BUSCA', 'SIN RESPUESTA', 'FUERA DE ZONA', 'DUPLICADO', 'OTRO'
            ]:
                cur.execute(
                    "INSERT INTO cat_motivo_baja_prospecto (valor) VALUES (%s) ON CONFLICT (valor) DO NOTHING",
                    (motivo,)
                )

            # Columnas motivo_baja y fecha_baja en prospectos
            cur.execute("""
                ALTER TABLE prospectos
                ADD COLUMN IF NOT EXISTS motivo_baja TEXT
            """)
            cur.execute("""
                ALTER TABLE prospectos
                ADD COLUMN IF NOT EXISTS fecha_baja TIMESTAMP
            """)

            # Tabla de cierres de operaciones
            cur.execute("""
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
                )
            """)

            # Columnas lat/lng para el mapa
            cur.execute("""
                ALTER TABLE propiedades
                ADD COLUMN IF NOT EXISTS lat DOUBLE PRECISION
            """)
            cur.execute("""
                ALTER TABLE propiedades
                ADD COLUMN IF NOT EXISTS lng DOUBLE PRECISION
            """)
            cur.execute("""
                ALTER TABLE propiedades
                ADD COLUMN IF NOT EXISTS foto_portada TEXT
            """)

            for val, etiq, sec, orden in [
                ('BOD',   'BODEGA',                 'COMERCIAL',    0),
                ('BODI',  'BODEGA',                 'INDUSTRIAL',   1),
                ('CASA',  'CASA',                   'RESIDENCIAL',  2),
                ('CASAC', 'CASA COMERCIAL',         'RESIDENCIAL',  3),
                ('COND',  'CASA EN CONDOMINIO',     'RESIDENCIAL',  4),
                ('CEN',   'CENTRO COMERCIAL',       'COMERCIAL',    5),
                ('CONDC', 'CONDOMINIO COMERCIAL',   'COMERCIAL',    6),
                ('CONS',  'CONSULTORIO COMERCIAL',  'COMERCIAL',    7),
                ('DEP',   'DEPARTAMENTO',           'RESIDENCIAL',  8),
                ('DES',   'DESARROLLO',             'RESIDENCIAL',  9),
                ('EDI',   'EDIFICIO',               'RESIDENCIAL',  10),
                ('EDIC',  'EDIFICIO COMERCIAL',     'COMERCIAL',    11),
                ('FAB',   'FABRICA INDUSTRIAL',     'INDUSTRIAL',   12),
                ('FIN',   'FINCA/RANCHO',           'AGROPECUARIO', 13),
                ('FINC',  'FINCA/RANCHO COMERCIAL', 'COMERCIAL',    14),
                ('HOS',   'HOSPITAL COMERCIAL',     'COMERCIAL',    15),
                ('HOT',   'HOTEL COMERCIAL',        'COMERCIAL',    16),
                ('LOC',   'LOCAL COMERCIAL',        'COMERCIAL',    17),
                ('NAV',   'NAVE INDUSTRIAL',        'INDUSTRIAL',   18),
                ('OFI',   'OFICINA COMERCIAL',      'COMERCIAL',    19),
                ('PAR',   'PARQUE INDUSTRIAL',      'INDUSTRIAL',   20),
                ('PLA',   'PLAZA COMERCIAL',        'COMERCIAL',    21),
                ('TER',   'TERRENO',                'COMERCIAL',    22),
                ('TERC',  'TERRENO COMERCIAL',      'COMERCIAL',    23),
                ('TERI',  'TERRENO INDUSTRIAL',     'INDUSTRIAL',   24),
                ('TERR',  'TERRENO RESIDENCIAL',    'RESIDENCIAL',  25),
            ]:
                cur.execute("""
                    INSERT INTO cat_tipo_prop (valor, etiqueta, sector, orden)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (valor) DO NOTHING
                """, (val, etiq, sec, orden))
    finally:
        conn.autocommit = False
        release_db(conn)


# ── Auth ──────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        if session.get("rol") != "ADMIN":
            flash("Solo administradores pueden realizar esta acción", "error")
            return redirect(url_for("dashboard"))
        return f(*args, **kwargs)
    return decorated


def is_admin():
    """True si el usuario logueado tiene rol ADMIN."""
    return session.get("rol", "").upper() == "ADMIN"


def require_owner(tabla, record_id):
    """
    Verifica que el registro pertenece al usuario actual o es ADMIN.
    Retorna (registro, None) si OK.
    Retorna (None, redirect_response) si no autorizado o no existe.
    """
    row = query(f'SELECT * FROM "{tabla}" WHERE id=%s', (record_id,), fetchone=True)
    if not row:
        flash("Registro no encontrado", "error")
        return None, redirect(url_for("dashboard"))
    if is_admin():
        return row, None
    nombre_sesion = session.get("nombre", "").upper()
    asesor_registro = (row.get("asesor") or "").upper()
    if asesor_registro != nombre_sesion:
        flash("No tienes permiso para acceder a este registro", "error")
        dest = "propiedades" if tabla == "propiedades" else "prospectos"
        return None, redirect(url_for(dest))
    return row, None


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("logged_in"):
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        usuario = request.form.get("usuario", "").strip()
        password = request.form.get("password", "")
        row = query(
            "SELECT id, nombre, rol, web_contrasena FROM usuarios WHERE LOWER(web_usuario)=LOWER(%s) AND autorizado=TRUE",
            (usuario,), fetchone=True
        )
        if row and row["web_contrasena"] and check_password_hash(row["web_contrasena"], password):
            session["logged_in"] = True
            session["user_id"]   = row["id"]
            session["nombre"]    = row["nombre"]
            session["rol"]       = row["rol"]
            return redirect(url_for("dashboard"))
        flash("Usuario o contraseña incorrectos", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ── Mi cuenta (cambiar contraseña) ────────────────
@app.route("/mi-cuenta", methods=["GET", "POST"])
@login_required
def mi_cuenta():
    if request.method == "POST":
        actual   = request.form.get("actual", "")
        nueva    = request.form.get("nueva", "")
        confirma = request.form.get("confirma", "")
        row = query("SELECT web_contrasena FROM usuarios WHERE id=%s",
                    (session["user_id"],), fetchone=True)
        if not row or not check_password_hash(row["web_contrasena"], actual):
            flash("Contraseña actual incorrecta", "error")
        elif len(nueva) < 6:
            flash("La nueva contraseña debe tener al menos 6 caracteres", "error")
        elif nueva != confirma:
            flash("Las contraseñas no coinciden", "error")
        else:
            execute("UPDATE usuarios SET web_contrasena=%s WHERE id=%s",
                    (generate_password_hash(nueva), session["user_id"]))
            flash("Contraseña actualizada correctamente", "success")
    return render_template("mi_cuenta.html")


# ── Dashboard ─────────────────────────────────────
def _safe_query(sql, params=()):
    """Igual que query() pero devuelve [] en caso de error (no explota el dashboard)."""
    try:
        return list(query(sql, params))
    except Exception as e:
        print(f"dashboard query error: {e}")
        return []

def _safe_scalar(sql, default=0):
    try:
        r = query(sql, fetchone=True)
        return list(r.values())[0] if r else default
    except Exception as e:
        print(f"dashboard scalar error: {e}")
        return default

@app.route("/")
@login_required
def dashboard():
    stats = {
        "propiedades":      _safe_scalar("SELECT COUNT(*) FROM propiedades"),
        "propiedades_baja": _safe_scalar("SELECT COUNT(*) FROM propiedades WHERE UPPER(COALESCE(status,''))='BAJA'"),
        "props_sin_sir":    _safe_scalar(
            "SELECT COUNT(*) FROM propiedades WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' AND (link_sir IS NULL OR TRIM(link_sir)='')"),
        "prospectos":       _safe_scalar("SELECT COUNT(*) FROM prospectos"),
        "prospectos_baja":  _safe_scalar("SELECT COUNT(*) FROM prospectos WHERE UPPER(COALESCE(status,''))='BAJA'"),
        "usuarios":         _safe_scalar("SELECT COUNT(*) FROM usuarios"),
        "pendientes":       _safe_scalar("SELECT COUNT(*) FROM pendientes"),
    }
    por_asesor    = [dict(r) for r in _safe_query(
        "SELECT COALESCE(asesor,'Sin asesor') AS label, COUNT(*) AS c FROM propiedades WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' AND asesor IS NOT NULL GROUP BY asesor ORDER BY c DESC LIMIT 10")]
    por_sector    = [dict(r) for r in _safe_query(
        "SELECT COALESCE(sector,'Sin sector') AS label, COUNT(*) AS c FROM propiedades WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' AND sector IS NOT NULL GROUP BY sector ORDER BY c DESC LIMIT 10")]
    por_tipo_op   = [dict(r) for r in _safe_query(
        "SELECT UPPER(COALESCE(tipo_op,'SIN TIPO')) AS label, COUNT(*) AS c FROM propiedades WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' GROUP BY 1 ORDER BY c DESC")]
    por_tipo_prop = [dict(r) for r in _safe_query(
        "SELECT UPPER(COALESCE(tipo_prop,'SIN TIPO')) AS label, COUNT(*) AS c FROM propiedades WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' GROUP BY 1 ORDER BY c DESC LIMIT 10")]
    altas_bajas   = [dict(r) for r in _safe_query("""
        SELECT mes, SUM(altas) AS altas, SUM(bajas) AS bajas FROM (
            SELECT TO_CHAR(fecha,      'YYYY-MM') AS mes, COUNT(*) AS altas, 0 AS bajas
            FROM propiedades WHERE fecha      >= NOW() - INTERVAL '12 months' GROUP BY 1
            UNION ALL
            SELECT TO_CHAR(fecha_baja, 'YYYY-MM') AS mes, 0 AS altas, COUNT(*) AS bajas
            FROM propiedades WHERE fecha_baja >= NOW() - INTERVAL '12 months' GROUP BY 1
        ) t GROUP BY mes ORDER BY mes""")]
    n_props   = min(max(int(request.args.get("n_props", 10)), 1), 100)
    n_pros    = min(max(int(request.args.get("n_pros",  10)), 1), 100)
    recientes = _safe_query(
        """SELECT id, propietario, asesor, tipo_prop, sector, precio, fecha,
                  status, clasificacion, tipo_op, area, m2t, m2c,
                  descripcion, maps, link_sir, link_drive
           FROM propiedades
           WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA'
           ORDER BY fecha DESC NULLS LAST LIMIT %s""",
        [n_props])
    pros_por_sector  = [dict(r) for r in _safe_query(
        "SELECT COALESCE(NULLIF(TRIM(sector),''),'SIN SECTOR') AS label, COUNT(*) AS c FROM prospectos WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' GROUP BY 1 ORDER BY c DESC")]
    pros_por_tipo    = [dict(r) for r in _safe_query(
        "SELECT COALESCE(NULLIF(TRIM(tipo_prop),''),'SIN TIPO') AS label, COUNT(*) AS c FROM prospectos WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' GROUP BY 1 ORDER BY c DESC")]
    pros_por_tipo_op = [dict(r) for r in _safe_query(
        "SELECT COALESCE(NULLIF(TRIM(tipo_op),''),'SIN OPERACIÓN') AS label, COUNT(*) AS c FROM prospectos WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' GROUP BY 1 ORDER BY c DESC")]
    pros_por_asesor  = [dict(r) for r in _safe_query(
        "SELECT COALESCE(NULLIF(TRIM(asesor),''),'SIN ASESOR') AS label, COUNT(*) AS c FROM prospectos WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA' GROUP BY 1 ORDER BY c DESC LIMIT 15")]
    pros_recientes   = _safe_query(
        """SELECT id, propietario, asesor, sector, tipo_prop, tipo_op, precio, fecha,
                  status, clasificacion, area, m2t, m2c, descripcion, etapa, telefono
           FROM prospectos
           WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA'
           ORDER BY id DESC LIMIT %s""",
        [n_pros])

    return render_template(
        "dashboard.html",
        stats=stats,
        recientes=recientes,
        por_asesor=por_asesor,
        por_sector=por_sector,
        por_tipo_op=por_tipo_op,
        por_tipo_prop=por_tipo_prop,
        altas_bajas=altas_bajas,
        pros_por_sector=pros_por_sector,
        pros_por_tipo=pros_por_tipo,
        pros_por_tipo_op=pros_por_tipo_op,
        pros_por_asesor=pros_por_asesor,
        pros_recientes=pros_recientes,
        n_props=n_props,
        n_pros=n_pros,
    )


# ── Búsqueda compartida (misma lógica que el bot) ─
def _get_filtros(args):
    return {
        "q":           args.get("q",           "").strip(),
        "id_busq":     args.get("id_busq",     "").strip(),
        "tipo_op":     args.get("tipo_op",     "").strip(),
        "sector":      args.get("sector",      "").strip(),
        "tipo_prop":   args.get("tipo_prop",   "").strip(),
        "asesor":      args.get("asesor",      "").strip(),
        "area":        args.get("area",        "").strip(),
        "precio":      args.get("precio",      "").strip(),
        "m2t":         args.get("m2t",         "").strip(),
        "m2c":         args.get("m2c",         "").strip(),
        "clasificacion": args.get("clasificacion", "").strip(),
        "status":      args.get("status",      "").strip(),
        "sin_sir":     args.get("sin_sir",     "").strip(),
        "q_ia":        args.get("q_ia",        "").strip(),
    }


def _build_where(f, tabla):
    """Replica la lógica de buscar_en_db / handle_buscar_prospectos del bot."""
    where, params = [], []

    # Status: por defecto excluye BAJA igual que el bot
    if f["status"]:
        where.append("UPPER(COALESCE(status,'ACTIVO')) = %s")
        params.append(f["status"].upper())
    else:
        where.append("UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'")

    # ID exacto
    if f["id_busq"]:
        try:
            where.append("id = %s")
            params.append(int(f["id_busq"]))
        except ValueError:
            pass

    # Clasificación
    if f["clasificacion"] and f["clasificacion"] != "TODAS":
        where.append("clasificacion = %s")
        params.append(f["clasificacion"].upper())

    # asesor — exacto (nombre completo)
    if f.get("asesor"):
        where.append("unaccent(UPPER(COALESCE(asesor,''))) LIKE unaccent(%s)")
        params.append(f"%{f['asesor'].upper()}%")

    # tipo_op — fuzzy con unaccent igual que el bot
    if f["tipo_op"]:
        where.append("unaccent(UPPER(COALESCE(tipo_op,''))) LIKE unaccent(%s)")
        params.append(f"%{f['tipo_op'].upper()}%")

    # sector — fuzzy con unaccent
    if f["sector"]:
        where.append("unaccent(UPPER(COALESCE(sector,''))) LIKE unaccent(%s)")
        params.append(f"%{f['sector'].upper()}%")

    # tipo_prop — fuzzy con unaccent
    if f["tipo_prop"]:
        where.append("unaccent(UPPER(COALESCE(tipo_prop,''))) LIKE unaccent(%s)")
        params.append(f"%{f['tipo_prop'].upper()}%")

    # area — fuzzy con unaccent
    if f["area"]:
        where.append("unaccent(UPPER(COALESCE(area,''))) LIKE unaccent(%s)")
        params.append(f"%{f['area'].upper()}%")

    # precio ±30%
    if f["precio"]:
        try:
            p = float(f["precio"].replace(",", ""))
            where.append("precio BETWEEN %s AND %s")
            params += [p * 0.7, p * 1.3]
        except ValueError:
            pass

    # m2t ±20%
    if f["m2t"]:
        try:
            mt = float(f["m2t"])
            where.append("m2t BETWEEN %s AND %s")
            params += [mt * 0.8, mt * 1.2]
        except ValueError:
            pass

    # m2c ±20%
    if f["m2c"]:
        try:
            mc = float(f["m2c"])
            where.append("m2c BETWEEN %s AND %s")
            params += [mc * 0.8, mc * 1.2]
        except ValueError:
            pass

    # Sin SIR
    if f.get("sin_sir"):
        where.append("(link_sir IS NULL OR TRIM(link_sir) = '')")

    # Búsqueda general: full-text search + fallback LIKE (igual que el bot)
    if f["q"]:
        q_up = f["q"].upper()
        if tabla == "prospectos":
            where.append("""(
                search_vector @@ websearch_to_tsquery('spanish', %s)
                OR unaccent(UPPER(COALESCE(descripcion,''))) LIKE unaccent(%s)
                OR unaccent(UPPER(COALESCE(propietario,''))) LIKE unaccent(%s)
            )""")
            params += [f["q"], f"%{q_up}%", f"%{q_up}%"]
        else:
            where.append("""(
                search_vector @@ websearch_to_tsquery('spanish', %s)
                OR unaccent(UPPER(COALESCE(descripcion,''))) LIKE unaccent(%s)
                OR unaccent(UPPER(COALESCE(area,'')))        LIKE unaccent(%s)
                OR unaccent(UPPER(COALESCE(propietario,''))) LIKE unaccent(%s)
            )""")
            params += [f["q"], f"%{q_up}%", f"%{q_up}%", f"%{q_up}%"]

    return " AND ".join(where) if where else "1=1", params


# ── Búsqueda semántica (Voyage AI + pgvector) ─────────────────────

def _voyage_embed(text):
    """Genera un embedding con Voyage AI voyage-3-lite (512 dims).
    Retorna list[float] o None si falla o no hay API key."""
    api_key = os.environ.get("VOYAGE_API_KEY", "")
    if not api_key or not text:
        return None
    try:
        r = _requests.post(
            "https://api.voyageai.com/v1/embeddings",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type":  "application/json",
            },
            json={"model": "voyage-3-lite", "input": [text[:4000]]},
            timeout=15,
        )
        r.raise_for_status()
        return r.json()["data"][0]["embedding"]
    except Exception as e:
        app.logger.warning(f"voyage_embed error: {e}")
        return None


def _build_prop_text(row):
    """Concatena campos de una propiedad para generar su embedding."""
    parts = [
        row.get("tipo_op",     "") or "",
        row.get("tipo_prop",   "") or "",
        row.get("sector",      "") or "",
        row.get("area",        "") or "",
        row.get("propietario", "") or "",
        row.get("descripcion", "") or "",
    ]
    return " ".join(p.strip() for p in parts if p.strip()).upper()


def _embed_propiedad(prop_id):
    """Genera y guarda el embedding de una propiedad en un hilo background.
    Se llama después de crear o editar una propiedad (no bloquea la respuesta)."""
    def _worker():
        try:
            row = query(
                "SELECT tipo_op, tipo_prop, sector, area, propietario, descripcion "
                "FROM propiedades WHERE id=%s",
                (prop_id,), fetchone=True,
            )
            if not row:
                return
            vec = _voyage_embed(_build_prop_text(row))
            if vec:
                vec_str = "[" + ",".join(str(v) for v in vec) + "]"
                execute("UPDATE propiedades SET embedding=%s::vector WHERE id=%s",
                        (vec_str, prop_id))
        except Exception as e:
            app.logger.warning(f"_embed_propiedad id={prop_id}: {e}")
    threading.Thread(target=_worker, daemon=True).start()


# ── Propiedades ───────────────────────────────────
PROP_COLS ="id,propietario,asesor,area,tipo_op,sector,tipo_prop,status,clasificacion,descripcion,precio,m2t,m2c,maps,link_drive,link_sir,fecha,fecha_baja,motivo_baja,foto_portada"
_PROP_SORT_OK = {'id','fecha','tipo_op','propietario','asesor','tipo_prop','sector','area','precio','status'}

@app.route("/propiedades")
@login_required
def propiedades():
    f    = _get_filtros(request.args)
    page = max(1, int(request.args.get("page", 1)))
    per  = 20
    sc   = request.args.get("sort", "fecha")
    sd   = request.args.get("dir",  "desc").lower()
    if sc not in _PROP_SORT_OK: sc = "fecha"
    if sd not in ("asc", "desc"):  sd = "desc"
    order_sql = f"{sc} {'DESC NULLS LAST' if sd == 'desc' else 'ASC NULLS LAST'}"

    cond, params = _build_where(f, "propiedades")
    # USER solo ve sus propias propiedades (excepto cuando viene de una gráfica)
    if not is_admin() and not request.args.get("show_all"):
        cond += " AND UPPER(COALESCE(asesor,'')) = %s"
        params = list(params) + [session.get("nombre", "").upper()]

    # ── Búsqueda semántica IA ──────────────────────────────────────
    ia_error = None
    q_ia = f.get("q_ia", "").strip()
    if q_ia:
        vec = _voyage_embed(q_ia)
        if vec:
            vec_str = "[" + ",".join(str(v) for v in vec) + "]"
            try:
                ia_rows = query(
                    """SELECT id FROM propiedades
                       WHERE embedding IS NOT NULL
                       ORDER BY embedding <=> %s::vector
                       LIMIT 50""",
                    (vec_str,),
                )
                ia_ids = [r["id"] for r in ia_rows]
                if ia_ids:
                    placeholders = ",".join(str(i) for i in ia_ids)
                    cond += f" AND id IN ({placeholders})"
                else:
                    cond += " AND 1=0"   # sin resultados semánticos
            except Exception as e:
                app.logger.warning(f"pgvector query error: {e}")
                ia_error = "Error en búsqueda semántica. ¿Ya se ejecutó habilitar_pgvector.py?"
        else:
            ia_error = "No se pudo conectar con el servicio de IA (verifica VOYAGE_API_KEY)"

    total = query(f"SELECT COUNT(*) AS c FROM propiedades WHERE {cond}", params, fetchone=True)["c"]
    rows  = query(
        f"SELECT {PROP_COLS} FROM propiedades WHERE {cond} ORDER BY {order_sql} LIMIT %s OFFSET %s",
        params + [per, (page - 1) * per]
    )
    pages = (total + per - 1) // per
    return render_template(
        "propiedades.html", rows=rows, page=page, pages=pages, total=total, f=f,
        sort_col=sc, sort_dir=sd, ia_error=ia_error
    )


@app.route("/propiedades/nueva", methods=["GET", "POST"])
@login_required
def nueva_propiedad():
    if request.method == "POST":
        f = request.form
        tipos_op, sectores, tipos_prop = get_catalogos()
        tipo_op_val   = f.get("tipo_op",   "").upper()
        sector_val    = f.get("sector",    "").upper()
        tipo_prop_val = f.get("tipo_prop", "").upper()
        propietario   = f.get("propietario", "").strip()
        asesor_val    = f.get("asesor", "").upper()
        area_val      = f.get("area",   "").strip().upper()
        precio_raw    = f.get("precio", "").strip()
        descripcion   = f.get("descripcion", "").strip().upper()
        errors = []
        if not propietario:    errors.append("Propietario")
        if not asesor_val:     errors.append("Asesor")
        if not tipo_op_val:    errors.append("Tipo Operación")
        if not sector_val:     errors.append("Sector")
        if not tipo_prop_val:  errors.append("Tipo Propiedad")
        if not area_val:       errors.append("Área / Colonia")
        if not precio_raw:     errors.append("Precio")
        if not descripcion:    errors.append("Descripción")
        if errors:
            flash("Campos obligatorios: " + ", ".join(errors), "error")
            return redirect(url_for("nueva_propiedad"))

        # INSERT con RETURNING para obtener el ID
        conn2 = get_db()
        lat, lng = _resolve_latlng(f.get("maps", ""))
        try:
            with conn2.cursor() as cur:
                cur.execute("""
                    INSERT INTO propiedades
                        (propietario, asesor, area, tipo_op, sector, tipo_prop,
                         clasificacion, descripcion, precio, m2t, m2c,
                         maps, link_drive, link_sir, status, lat, lng)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ACTIVO',%s,%s)
                    RETURNING id
                """, (
                    propietario.upper(), asesor_val, area_val,
                    tipo_op_val, sector_val, tipo_prop_val,
                    f.get("clasificacion", "I"),
                    descripcion,
                    int(precio_raw) if precio_raw else None,
                    float(f["m2t"])    if f.get("m2t")     else None,
                    float(f["m2c"])    if f.get("m2c")     else None,
                    f.get("maps", ""), f.get("link_drive", ""), f.get("link_sir", ""),
                    lat, lng,
                ))
                new_id = cur.fetchone()["id"]
            conn2.commit()
        except Exception:
            try:
                conn2.rollback()
            except Exception:
                pass
            raise
        finally:
            release_db(conn2)

        # ── Procesar fotos si se subieron ──────────────
        fotos = request.files.getlist("fotos")
        fotos_validas = [fo for fo in fotos if fo and fo.filename]
        if fotos_validas:
            link_drive = _procesar_y_subir_fotos(
                fotos_validas, propietario.upper(), asesor_val, area_val,
                tipo_op_val, sector_val, tipo_prop_val,
                link_drive_actual=f.get("link_drive", "") or None,
            )
            if link_drive:
                execute("UPDATE propiedades SET link_drive=%s WHERE id=%s",
                        (link_drive, new_id))

        # Generar embedding en background (no bloquea la respuesta)
        _embed_propiedad(new_id)

        flash("Propiedad creada correctamente", "success")
        return redirect(url_for("propiedades"))

    # GET — asesor pre-cargado con el usuario en sesión
    asesor_default = session.get("nombre", "")
    es_admin = session.get("rol", "").upper() == "ADMIN"
    return render_template("nueva_propiedad.html",
                           asesor_default=asesor_default,
                           es_admin=es_admin)


@app.route("/propiedades/<int:id>/editar", methods=["GET", "POST"])
@login_required
def editar_propiedad(id):
    _, err = require_owner("propiedades", id)
    if err: return err
    if request.method == "POST":
        f = request.form
        tipos_op, sectores, tipos_prop = get_catalogos()
        valores_tipo_op = [t["etiqueta"].upper() for t in tipos_op]
        valores_sector  = [s["etiqueta"].upper() for s in sectores]
        tipo_op_val   = f.get("tipo_op",   "").upper()
        sector_val    = f.get("sector",    "").upper()
        tipo_prop_val = f.get("tipo_prop", "").upper()
        if tipo_op_val not in valores_tipo_op:
            flash(f"Tipo de operación inválido: {tipo_op_val}", "error")
            return redirect(url_for("editar_propiedad", id=id))
        if sector_val not in valores_sector:
            flash(f"Sector inválido: {sector_val}", "error")
            return redirect(url_for("editar_propiedad", id=id))
        if tipo_prop_val:
            # tipo_prop almacena la etiqueta; validar que exista para el sector dado
            pares_validos = [(t["etiqueta"].upper(), t["sector"].upper()) for t in tipos_prop]
            if (tipo_prop_val, sector_val) not in pares_validos:
                flash(f"Tipo de propiedad '{tipo_prop_val}' no es válido para el sector '{sector_val}'", "error")
                return redirect(url_for("editar_propiedad", id=id))
        propietario_val = f["propietario"].strip().upper()
        asesor_val      = f["asesor"].strip().upper()
        area_val        = f["area"].strip().upper()
        link_drive_val  = f.get("link_drive", "")

        # ── Procesar fotos nuevas si se subieron ───────
        fotos = request.files.getlist("fotos")
        fotos_validas = [fo for fo in fotos if fo and fo.filename]
        if fotos_validas:
            new_drive = _procesar_y_subir_fotos(
                fotos_validas, propietario_val, asesor_val, area_val,
                tipo_op_val, sector_val, tipo_prop_val,
                link_drive_actual=link_drive_val or None,
            )
            link_drive_val = new_drive or link_drive_val

        lat, lng = _resolve_latlng(f.get("maps", ""))
        execute("""
            UPDATE propiedades SET
                propietario=%s, asesor=%s, area=%s, tipo_op=%s, sector=%s,
                tipo_prop=%s, clasificacion=%s, descripcion=%s,
                precio=%s, m2t=%s, m2c=%s, maps=%s, link_drive=%s, link_sir=%s,
                lat=%s, lng=%s
            WHERE id=%s
        """, (
            propietario_val, asesor_val, area_val, tipo_op_val, sector_val,
            tipo_prop_val, f.get("clasificacion","I"),
            f.get("descripcion","").strip().upper(),
            int(f["precio"]) if f.get("precio") else None,
            float(f["m2t"]) if f.get("m2t") else None,
            float(f["m2c"]) if f.get("m2c") else None,
            f.get("maps",""), link_drive_val, f.get("link_sir",""),
            lat, lng, id
        ))
        # Regenerar embedding en background
        _embed_propiedad(id)

        flash("Propiedad actualizada", "success")
        back = f.get("_back", "")
        return redirect(back if back else url_for("propiedades"))
    row   = query(f"SELECT {PROP_COLS} FROM propiedades WHERE id=%s", (id,), fetchone=True)
    if not row:
        flash("Propiedad no encontrada", "error")
        return redirect(url_for("propiedades"))
    notas = query(
        "SELECT id, autor, texto, fecha FROM notas WHERE tabla='propiedades' AND registro_id=%s ORDER BY fecha DESC",
        (id,)
    )
    es_admin = session.get("rol", "").upper() == "ADMIN"
    back = request.args.get("back", "")
    return render_template("editar_propiedad.html", row=row, notas=notas,
                           es_admin=es_admin, back=back)


@app.route("/propiedades/<int:id>/fotos-marca")
@login_required
def fotos_marca(id):
    """
    Devuelve JSON con la lista de fotos en la subcarpeta MARCA de Drive.
    Crea la carpeta y subcarpetas si no existen todavía.
    """
    row = query(
        "SELECT link_drive, propietario, asesor, area, tipo_op, sector, tipo_prop "
        "FROM propiedades WHERE id=%s",
        (id,), fetchone=True
    )
    if not row:
        return jsonify({"error": "no encontrada"}), 404

    svc = _get_drive()
    if not svc:
        return jsonify({"fotos": [], "link_marca": None,
                        "error": "Drive no disponible"}), 503

    link_drive = row.get("link_drive") or ""
    folder_id, link_drive_nuevo = _drive_resolver_o_crear_carpeta(
        link_drive,
        row.get("propietario", ""), row.get("asesor", ""), row.get("area", ""),
        row.get("tipo_op", ""), row.get("sector", ""), row.get("tipo_prop", ""),
    )
    if not folder_id:
        return jsonify({"fotos": [], "link_marca": None,
                        "error": "No se pudo crear/acceder a la carpeta Drive"}), 503

    # Persistir link_drive si se acaba de crear
    if link_drive_nuevo and link_drive_nuevo != link_drive:
        try:
            execute("UPDATE propiedades SET link_drive=%s WHERE id=%s",
                    (link_drive_nuevo, id))
        except Exception:
            pass

    # Garantizar subcarpetas
    _, fid_marca = _drive_asegurar_subcarpetas(folder_id)
    link_marca = (f"https://drive.google.com/drive/folders/{fid_marca}"
                  if fid_marca else link_drive_nuevo)

    fotos = _drive_listar_fotos_marca(folder_id)
    return jsonify({"fotos": fotos, "link_marca": link_marca,
                    "link_drive": link_drive_nuevo})


@app.route("/propiedades/<int:id>/set-portada", methods=["POST"])
@login_required
def set_portada(id):
    _, err = require_owner("propiedades", id)
    if err: return err
    """
    Recibe {file_id: "..."} en JSON y actualiza foto_portada en la BD.
    """
    data    = request.get_json(silent=True) or {}
    file_id = data.get("file_id", "").strip()
    if not file_id:
        return jsonify({"error": "file_id requerido"}), 400
    url = _drive_obtener_link_publico(file_id)
    try:
        execute("UPDATE propiedades SET foto_portada=%s WHERE id=%s", (url, id))
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"ok": True, "url": url})


@app.route("/propiedades/<int:id>/notas", methods=["POST"])
@login_required
def agregar_nota_propiedad(id):
    _, err = require_owner("propiedades", id)
    if err: return err
    texto = request.form.get("texto", "").strip()
    if texto:
        execute(
            "INSERT INTO notas (tabla, registro_id, autor, texto) VALUES ('propiedades', %s, %s, %s)",
            (id, session.get("nombre", ""), texto)
        )
        flash("Nota agregada", "success")
    return redirect(url_for("editar_propiedad", id=id))


@app.route("/propiedades/<int:id>/notas/<int:nota_id>/eliminar", methods=["POST"])
@login_required
def eliminar_nota_propiedad(id, nota_id):
    _, err = require_owner("propiedades", id)
    if err: return err
    execute("DELETE FROM notas WHERE id=%s AND tabla='propiedades' AND registro_id=%s", (nota_id, id))
    flash("Nota eliminada", "success")
    return redirect(url_for("editar_propiedad", id=id))


@app.route("/propiedades/<int:id>/cerrar", methods=["GET", "POST"])
@login_required
def cerrar_propiedad(id):
    _, err = require_owner("propiedades", id)
    if err: return err
    row = query(f"SELECT {PROP_COLS} FROM propiedades WHERE id=%s", (id,), fetchone=True)
    if not row:
        flash("Propiedad no encontrada", "error")
        return redirect(url_for("propiedades"))
    if request.method == "POST":
        accion       = request.form.get("accion", "").upper()   # VENDIDA | RENTADA | BAJA
        motivo       = request.form.get("motivo_baja", "").strip().upper()
        fecha_cierre = request.form.get("fecha_baja", "") or None
        nota_txt     = request.form.get("nota", "").strip()
        prospecto_id = request.form.get("prospecto_id", "").strip()
        if accion not in ("VENDIDA", "RENTADA", "BAJA"):
            flash("Acción inválida", "error")
            return redirect(url_for("cerrar_propiedad", id=id))
        if accion == "BAJA" and not motivo:
            flash("Debes seleccionar un motivo de baja", "error")
            return redirect(url_for("cerrar_propiedad", id=id))
        motivo_final = motivo if accion == "BAJA" else accion
        execute("""
            UPDATE propiedades
            SET status=%s, motivo_baja=%s, fecha_baja=%s
            WHERE id=%s
        """, (accion, motivo_final, fecha_cierre, id))
        # Nota automática en propiedad
        autor = session.get("nombre", "")
        msg_prop = f"Operación cerrada: {accion}"
        if accion == "BAJA":
            msg_prop += f" — {motivo_final}"
        if nota_txt:
            msg_prop += f". {nota_txt}"
        execute(
            "INSERT INTO notas (tabla, registro_id, autor, texto) VALUES ('propiedades',%s,%s,%s)",
            (id, autor, msg_prop)
        )
        # Actualizar prospecto si se indicó
        if prospecto_id:
            try:
                pid = int(prospecto_id)
                execute("UPDATE prospectos SET etapa='CIERRE' WHERE id=%s", (pid,))
                pros = query("SELECT propietario FROM prospectos WHERE id=%s", (pid,), fetchone=True)
                nombre_pros = pros["propietario"] if pros else f"#{pid}"
                execute(
                    "INSERT INTO notas (tabla, registro_id, autor, texto) VALUES ('prospectos',%s,%s,%s)",
                    (pid, autor, f"Cierre vinculado a propiedad #{id} ({accion})")
                )
                flash(f"Propiedad marcada como {accion}. Prospecto '{nombre_pros}' movido a CIERRE.", "success")
            except (ValueError, TypeError):
                flash(f"Propiedad marcada como {accion}. (Prospecto no válido)", "success")
        else:
            flash(f"Propiedad marcada como {accion}" + (f" — {motivo_final}" if accion == "BAJA" else ""), "success")
        return redirect(url_for("propiedades"))

    # GET — cargar prospectos activos para el selector
    prospectos_activos = query("""
        SELECT id, propietario, asesor, sector, tipo_op
        FROM prospectos
        WHERE UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
        ORDER BY propietario
    """)
    return render_template("cerrar_propiedad.html", row=row,
                           prospectos_activos=[dict(p) for p in prospectos_activos])


@app.route("/propiedades/<int:id>/eliminar", methods=["POST"])
@admin_required
def eliminar_propiedad(id):
    execute("DELETE FROM propiedades WHERE id=%s", (id,))
    flash("Propiedad eliminada", "success")
    return redirect(url_for("propiedades"))


@app.route("/propiedades/<int:id>/baja", methods=["POST"])
@login_required
def baja_propiedad(id):
    _, err = require_owner("propiedades", id)
    if err: return err
    execute("UPDATE propiedades SET status='BAJA', fecha_baja=CURRENT_TIMESTAMP WHERE id=%s", (id,))
    flash("Propiedad marcada como BAJA", "success")
    return redirect(url_for("propiedades"))


# ── Prospectos ────────────────────────────────────
PROS_COLS = "id,propietario,asesor,area,tipo_op,sector,tipo_prop,status,clasificacion,descripcion,precio,m2t,m2c,fecha,etapa,motivo_baja,fecha_baja,telefono"


@app.route("/prospectos/nuevo", methods=["GET", "POST"])
@login_required
def nueva_prospecto():
    if request.method == "POST":
        f = request.form
        tipos_op, sectores, tipos_prop = get_catalogos()
        tipo_op_val   = f.get("tipo_op",   "").upper()
        sector_val    = f.get("sector",    "").upper()
        tipo_prop_val = f.get("tipo_prop", "").upper()
        propietario   = f.get("propietario", "").strip().upper()
        asesor_pros   = f.get("asesor", "").upper()
        area_pros     = f.get("area", "").strip().upper()
        telefono_pros = f.get("telefono", "").strip() or None
        precio_pros   = f.get("precio", "").strip()
        descripcion_p = f.get("descripcion", "").strip().upper()
        errors = []
        if not propietario:    errors.append("Nombre del prospecto")
        if not telefono_pros:  errors.append("Teléfono")
        if not asesor_pros:    errors.append("Asesor")
        if not tipo_op_val:    errors.append("Tipo Operación")
        if not sector_val:     errors.append("Sector")
        if not tipo_prop_val:  errors.append("Tipo Propiedad")
        if not area_pros:      errors.append("Área / Colonia")
        if not precio_pros:    errors.append("Precio máximo")
        if not descripcion_p:  errors.append("Descripción")
        if errors:
            flash("Campos obligatorios: " + ", ".join(errors), "error")
            return redirect(url_for("nueva_prospecto"))
        execute("""
            INSERT INTO prospectos
                (propietario, asesor, area, tipo_op, sector, tipo_prop,
                 clasificacion, descripcion, precio, m2t, m2c,
                 status, etapa, telefono, fecha)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ACTIVO','NUEVO',%s,NOW())
        """, (
            propietario,
            asesor_pros, area_pros,
            tipo_op_val, sector_val, tipo_prop_val,
            f.get("clasificacion","I"),
            descripcion_p,
            int(precio_pros) if precio_pros else None,
            float(f["m2t"])  if f.get("m2t") else None,
            float(f["m2c"])  if f.get("m2c") else None,
            telefono_pros,
        ))
        flash("Prospecto creado correctamente", "success")
        return redirect(url_for("prospectos"))

    asesor_default = session.get("nombre", "")
    es_admin = session.get("rol", "").upper() == "ADMIN"
    tipos_op, sectores, tipos_prop = get_catalogos()
    asesores = [r["nombre"] for r in query(
        "SELECT nombre FROM usuarios WHERE autorizado=TRUE ORDER BY nombre")]
    return render_template("nueva_prospecto.html",
                           asesor_default=asesor_default,
                           es_admin=es_admin,
                           asesores=asesores,
                           cat_tipos_op=tipos_op,
                           cat_sectores=sectores,
                           cat_tipos_prop=tipos_prop)


_PROS_SORT_OK = {'id','fecha','tipo_op','propietario','asesor','tipo_prop','sector','area','precio','status','etapa'}

@app.route("/prospectos")
@login_required
def prospectos():
    f    = _get_filtros(request.args)
    page = max(1, int(request.args.get("page", 1)))
    per  = 20
    sc   = request.args.get("sort", "fecha")
    sd   = request.args.get("dir",  "desc").lower()
    if sc not in _PROS_SORT_OK: sc = "fecha"
    if sd not in ("asc", "desc"):  sd = "desc"
    order_sql = f"{sc} {'DESC NULLS LAST' if sd == 'desc' else 'ASC NULLS LAST'}"

    cond, params = _build_where(f, "prospectos")
    # USER solo ve sus propios prospectos (excepto cuando viene de una gráfica)
    if not is_admin() and not request.args.get("show_all"):
        cond += " AND UPPER(COALESCE(asesor,'')) = %s"
        params = list(params) + [session.get("nombre", "").upper()]
    total = query(f"SELECT COUNT(*) AS c FROM prospectos WHERE {cond}", params, fetchone=True)["c"]
    rows  = query(
        f"SELECT {PROS_COLS} FROM prospectos WHERE {cond} ORDER BY {order_sql} LIMIT %s OFFSET %s",
        params + [per, (page - 1) * per]
    )
    pages = (total + per - 1) // per
    return render_template(
        "prospectos.html", rows=rows, page=page, pages=pages, total=total, f=f,
        sort_col=sc, sort_dir=sd
    )


@app.route("/prospectos/<int:id>/editar", methods=["GET", "POST"])
@login_required
def editar_prospecto(id):
    _, err = require_owner("prospectos", id)
    if err: return err
    if request.method == "POST":
        f = request.form
        tipos_op, sectores, tipos_prop = get_catalogos()
        valores_tipo_op = [t["etiqueta"].upper() for t in tipos_op]
        valores_sector  = [s["etiqueta"].upper() for s in sectores]
        tipo_op_val   = f.get("tipo_op",   "").upper()
        sector_val    = f.get("sector",    "").upper()
        tipo_prop_val = f.get("tipo_prop", "").upper()
        if tipo_op_val not in valores_tipo_op:
            flash(f"Tipo de operación inválido: {tipo_op_val}", "error")
            return redirect(url_for("editar_prospecto", id=id))
        if sector_val not in valores_sector:
            flash(f"Sector inválido: {sector_val}", "error")
            return redirect(url_for("editar_prospecto", id=id))
        if tipo_prop_val:
            pares_validos = [(t["etiqueta"].upper(), t["sector"].upper()) for t in tipos_prop]
            if (tipo_prop_val, sector_val) not in pares_validos:
                flash(f"Tipo de propiedad '{tipo_prop_val}' no es válido para el sector '{sector_val}'", "error")
                return redirect(url_for("editar_prospecto", id=id))
        execute("""
            UPDATE prospectos SET
                propietario=%s, asesor=%s, area=%s, tipo_op=%s, sector=%s,
                tipo_prop=%s, status=%s, clasificacion=%s, descripcion=%s,
                precio=%s, m2t=%s, m2c=%s, etapa=%s, telefono=%s
            WHERE id=%s
        """, (
            f["propietario"].strip().upper(), f["asesor"].strip().upper(),
            f["area"].strip().upper(), tipo_op_val, sector_val,
            tipo_prop_val, f["status"].upper(), f.get("clasificacion","I"),
            f.get("descripcion","").strip().upper(),
            int(f["precio"]) if f.get("precio") else None,
            float(f["m2t"]) if f.get("m2t") else None,
            float(f["m2c"]) if f.get("m2c") else None,
            f.get("etapa","NUEVO").upper(),
            f.get("telefono","").strip() or None,
            id
        ))
        flash("Prospecto actualizado", "success")
        back = f.get("_back", "")
        return redirect(back if back else url_for("prospectos"))
    row   = query(f"SELECT {PROS_COLS} FROM prospectos WHERE id=%s", (id,), fetchone=True)
    if not row:
        flash("Prospecto no encontrado", "error")
        return redirect(url_for("prospectos"))
    notas = query(
        "SELECT id, autor, texto, fecha FROM notas WHERE tabla='prospectos' AND registro_id=%s ORDER BY fecha DESC",
        (id,)
    )
    back = request.args.get("back", "")
    return render_template("editar_prospecto.html", row=row, notas=notas, back=back)


@app.route("/prospectos/<int:id>/notas", methods=["POST"])
@login_required
def agregar_nota_prospecto(id):
    _, err = require_owner("prospectos", id)
    if err: return err
    texto = request.form.get("texto", "").strip()
    if texto:
        execute(
            "INSERT INTO notas (tabla, registro_id, autor, texto) VALUES ('prospectos', %s, %s, %s)",
            (id, session.get("nombre", ""), texto)
        )
        flash("Nota agregada", "success")
    return redirect(url_for("editar_prospecto", id=id))


@app.route("/prospectos/<int:id>/notas/<int:nota_id>/eliminar", methods=["POST"])
@login_required
def eliminar_nota_prospecto(id, nota_id):
    _, err = require_owner("prospectos", id)
    if err: return err
    execute("DELETE FROM notas WHERE id=%s AND tabla='prospectos' AND registro_id=%s", (nota_id, id))
    flash("Nota eliminada", "success")
    return redirect(url_for("editar_prospecto", id=id))


@app.route("/prospectos/<int:id>/eliminar", methods=["POST"])
@admin_required
def eliminar_prospecto(id):
    execute("DELETE FROM prospectos WHERE id=%s", (id,))
    flash("Prospecto eliminado", "success")
    return redirect(url_for("prospectos"))


@app.route("/prospectos/<int:id>/baja", methods=["POST"])
@login_required
def baja_prospecto(id):
    _, err = require_owner("prospectos", id)
    if err: return err
    motivo = request.form.get("motivo_baja", "").strip().upper() or None
    execute(
        "UPDATE prospectos SET status='BAJA', fecha_baja=CURRENT_TIMESTAMP, motivo_baja=%s WHERE id=%s",
        (motivo, id)
    )
    flash(f"Prospecto marcado como BAJA{f' — {motivo}' if motivo else ''}", "success")
    return redirect(url_for("editar_prospecto", id=id))


@app.route("/prospectos/<int:id>/reactivar", methods=["POST"])
@login_required
def reactivar_prospecto(id):
    _, err = require_owner("prospectos", id)
    if err: return err
    execute(
        "UPDATE prospectos SET status='ACTIVO', fecha_baja=NULL, motivo_baja=NULL WHERE id=%s",
        (id,)
    )
    flash("Prospecto reactivado", "success")
    return redirect(url_for("editar_prospecto", id=id))


# ── Cierres de operaciones ────────────────────────
@app.route("/prospectos/<int:id>/cerrar", methods=["GET", "POST"])
@login_required
def cerrar_prospecto(id):
    _, err = require_owner("prospectos", id)
    if err: return err
    pros = query(f"SELECT {PROS_COLS} FROM prospectos WHERE id=%s", (id,), fetchone=True)
    if not pros:
        flash("Prospecto no encontrado", "error")
        return redirect(url_for("prospectos"))

    if request.method == "POST":
        f = request.form
        prop_id_raw  = f.get("propiedad_id", "").strip()
        prop_ext     = f.get("propiedad_ext", "").strip().upper() or None
        tipo_op      = f.get("tipo_op", pros.get("tipo_op","VENTA")).strip().upper()
        precio_raw   = f.get("precio_cierre", "").strip()
        fecha_cierre = f.get("fecha_cierre", "").strip()
        asesor       = f.get("asesor", pros.get("asesor","")).strip().upper()
        notas        = f.get("notas", "").strip()

        prop_id = int(prop_id_raw) if prop_id_raw and prop_id_raw != "0" else None
        precio  = int(precio_raw) if precio_raw else None

        if not fecha_cierre:
            flash("La fecha de cierre es obligatoria", "error")
            return redirect(url_for("cerrar_prospecto", id=id))

        # Insertar cierre
        execute("""
            INSERT INTO cierres
                (prospecto_id, propiedad_id, propiedad_ext, tipo_op,
                 precio_cierre, fecha_cierre, asesor, notas)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
        """, (id, prop_id, prop_ext, tipo_op, precio, fecha_cierre, asesor, notas))

        # Actualizar prospecto → CERRADO / CIERRE
        execute("""
            UPDATE prospectos SET status='CERRADO', etapa='CIERRE' WHERE id=%s
        """, (id,))

        # Actualizar propiedad si fue interna
        if prop_id:
            nuevo_status = "RENTADO" if "RENTA" in tipo_op else "VENDIDO"
            execute("UPDATE propiedades SET status=%s WHERE id=%s", (nuevo_status, prop_id))

        # Nota automática en el prospecto
        resumen = f"OPERACIÓN CERRADA — {tipo_op}"
        if precio:
            resumen += f" — ${precio:,}"
        if prop_id:
            resumen += f" — PROPIEDAD ID {prop_id}"
        elif prop_ext:
            resumen += f" — {prop_ext} (EXTERNA)"
        execute("""
            INSERT INTO notas (tabla, registro_id, autor, texto)
            VALUES ('prospectos', %s, %s, %s)
        """, (id, session.get("nombre","Sistema"), resumen))

        flash("✅ Operación cerrada exitosamente", "success")
        return redirect(url_for("editar_prospecto", id=id))

    # GET — cargar propiedades activas para el select
    props_activas = query("""
        SELECT id, propietario, area, tipo_op, tipo_prop, precio
        FROM propiedades
        WHERE UPPER(COALESCE(status,'ACTIVO')) NOT IN ('BAJA','VENDIDO','RENTADO')
        ORDER BY id DESC
    """)
    return render_template("cerrar_prospecto.html",
                           pros=pros, props_activas=props_activas)


@app.route("/cierres")
@admin_required
def cierres():
    asesor_sel = request.args.get("asesor","").strip().upper()
    tipo_sel   = request.args.get("tipo_op","").strip().upper()
    mes_sel    = request.args.get("mes","").strip()

    cond, params = ["1=1"], []
    if asesor_sel:
        cond.append("UPPER(COALESCE(c.asesor,'')) = %s"); params.append(asesor_sel)
    if tipo_sel:
        cond.append("UPPER(c.tipo_op) = %s"); params.append(tipo_sel)
    if mes_sel:
        cond.append("TO_CHAR(c.fecha_cierre,'YYYY-MM') = %s"); params.append(mes_sel)

    where = " AND ".join(cond)
    rows = query(f"""
        SELECT c.id, c.fecha_cierre, c.tipo_op, c.precio_cierre, c.asesor, c.notas,
               c.propiedad_ext,
               p.id   AS prop_id,  p.propietario AS prop_propietario,
               p.area AS prop_area, p.tipo_prop AS prop_tipo,
               pr.id  AS pros_id, pr.propietario AS pros_nombre
        FROM cierres c
        LEFT JOIN propiedades p  ON p.id  = c.propiedad_id
        LEFT JOIN prospectos  pr ON pr.id = c.prospecto_id
        WHERE {where}
        ORDER BY c.fecha_cierre DESC, c.id DESC
    """, params)

    total_monto = sum((r["precio_cierre"] or 0) for r in rows)
    asesores_c  = query("SELECT DISTINCT UPPER(COALESCE(asesor,'')) AS a FROM cierres WHERE asesor IS NOT NULL ORDER BY 1")
    meses_c     = query("SELECT DISTINCT TO_CHAR(fecha_cierre,'YYYY-MM') AS m FROM cierres ORDER BY 1 DESC")

    return render_template("cierres.html",
                           rows=rows, total_monto=total_monto,
                           asesor_sel=asesor_sel, tipo_sel=tipo_sel, mes_sel=mes_sel,
                           asesores_c=[r["a"] for r in asesores_c],
                           meses_c=[r["m"] for r in meses_c])


# ── Usuarios ──────────────────────────────────────
@app.route("/usuarios")
@admin_required
def usuarios():
    rows       = query("SELECT id, nombre, rol, autorizado, web_usuario FROM usuarios ORDER BY nombre")
    pendientes = query("SELECT id, nombre, username FROM pendientes ORDER BY nombre")
    return render_template("usuarios.html", rows=rows, pendientes=pendientes)


@app.route("/usuarios/<user_id>/aprobar", methods=["POST"])
@admin_required
def aprobar_usuario(user_id):
    nombre = query("SELECT nombre FROM pendientes WHERE id=%s", (user_id,), fetchone=True)
    nombre = nombre["nombre"] if nombre else "Desconocido"
    execute("""
        INSERT INTO usuarios (id, nombre, rol, autorizado)
        VALUES (%s,%s,'USER',TRUE)
        ON CONFLICT (id) DO UPDATE SET autorizado=TRUE
    """, (user_id, nombre))
    execute("DELETE FROM pendientes WHERE id=%s", (user_id,))
    flash(f"{nombre} aprobado", "success")
    return redirect(url_for("usuarios"))


@app.route("/usuarios/<user_id>/rechazar", methods=["POST"])
@admin_required
def rechazar_usuario(user_id):
    execute("DELETE FROM pendientes WHERE id=%s", (user_id,))
    flash("Solicitud rechazada", "success")
    return redirect(url_for("usuarios"))


@app.route("/usuarios/<user_id>/rol", methods=["POST"])
@admin_required
def cambiar_rol(user_id):
    rol = request.form.get("rol", "USER").upper()
    if rol not in ("USER", "ADMIN", "ASESOR"):
        flash("Rol inválido", "error")
        return redirect(url_for("usuarios"))
    execute("UPDATE usuarios SET rol=%s WHERE id=%s", (rol, user_id))
    flash("Rol actualizado", "success")
    return redirect(url_for("usuarios"))


@app.route("/usuarios/<user_id>/credenciales", methods=["POST"])
@admin_required
def asignar_credenciales(user_id):
    web_usuario  = request.form.get("web_usuario", "").strip()
    web_password = request.form.get("web_password", "")
    if not web_usuario:
        flash("El nombre de usuario no puede estar vacío", "error")
        return redirect(url_for("usuarios"))
    if len(web_password) < 6:
        flash("La contraseña debe tener al menos 6 caracteres", "error")
        return redirect(url_for("usuarios"))
    execute(
        "UPDATE usuarios SET web_usuario=%s, web_contrasena=%s WHERE id=%s",
        (web_usuario.lower(), generate_password_hash(web_password), user_id)
    )
    flash(f"Credenciales asignadas a {web_usuario}", "success")
    return redirect(url_for("usuarios"))


@app.route("/usuarios/<user_id>/reset-password", methods=["POST"])
@admin_required
def reset_password(user_id):
    nueva = request.form.get("nueva_password", "")
    if len(nueva) < 6:
        flash("La contraseña debe tener al menos 6 caracteres", "error")
        return redirect(url_for("usuarios"))
    execute("UPDATE usuarios SET web_contrasena=%s WHERE id=%s",
            (generate_password_hash(nueva), user_id))
    flash("Contraseña restablecida", "success")
    return redirect(url_for("usuarios"))


@app.route("/usuarios/<user_id>/eliminar", methods=["POST"])
@admin_required
def eliminar_usuario(user_id):
    execute("DELETE FROM usuarios WHERE id=%s", (user_id,))
    flash("Usuario eliminado", "success")
    return redirect(url_for("usuarios"))


# ── API ───────────────────────────────────────────
@app.route("/api/tipos_prop")
@login_required
def api_tipos_prop():
    """Devuelve tipos_prop activos para el sector indicado (JSON)."""
    from flask import jsonify
    sector = request.args.get("sector", "").strip().upper()
    if not sector:
        rows = query("SELECT DISTINCT etiqueta FROM cat_tipo_prop WHERE activo ORDER BY etiqueta")
    else:
        rows = query(
            "SELECT etiqueta FROM cat_tipo_prop WHERE activo AND UPPER(sector)=%s ORDER BY orden",
            (sector,)
        )
    return jsonify([r["etiqueta"] for r in rows])


# ── Catálogos ─────────────────────────────────────
@app.route("/catalogos")
@admin_required
def catalogos():
    tipos_op     = query("SELECT id, valor, etiqueta, orden, activo FROM cat_tipo_op  ORDER BY orden")
    sectores     = query("SELECT id, valor, etiqueta, orden, activo FROM cat_sector   ORDER BY orden")
    tipos_prop   = query("SELECT id, valor, etiqueta, sector, orden, activo FROM cat_tipo_prop ORDER BY sector, orden")
    motivos_baja = query("SELECT id, valor, activo FROM cat_motivo_baja ORDER BY valor")
    return render_template("catalogos.html", tipos_op=tipos_op, sectores=sectores,
                           tipos_prop=tipos_prop, motivos_baja=motivos_baja)


@app.route("/catalogos/<tabla>/agregar", methods=["POST"])
@admin_required
def agregar_catalogo(tabla):
    if tabla not in ("cat_tipo_op", "cat_sector", "cat_tipo_prop", "cat_motivo_baja"):
        flash("Tabla inválida", "error")
        return redirect(url_for("catalogos"))
    valor    = request.form.get("valor", "").strip().upper()
    etiqueta = request.form.get("etiqueta", "").strip().upper()
    if not valor:
        flash("El valor es requerido", "error")
        return redirect(url_for("catalogos"))
    try:
        if tabla == "cat_tipo_prop":
            etiqueta_tp = request.form.get("etiqueta", "").strip().upper()
            sector_tp   = request.form.get("sector", "").strip().upper()
            if not etiqueta_tp or not sector_tp:
                flash("Etiqueta y sector son requeridos", "error")
                return redirect(url_for("catalogos"))
            execute(
                "INSERT INTO cat_tipo_prop (valor, etiqueta, sector) VALUES (%s, %s, %s)",
                (valor, etiqueta_tp, sector_tp)
            )
        elif tabla == "cat_motivo_baja":
            execute("INSERT INTO cat_motivo_baja (valor) VALUES (%s)", (valor,))
        else:
            if not etiqueta:
                flash("La etiqueta es requerida", "error")
                return redirect(url_for("catalogos"))
            execute(f"INSERT INTO {tabla} (valor, etiqueta) VALUES (%s, %s)", (valor, etiqueta))
        flash(f"'{valor}' agregado correctamente", "success")
    except Exception:
        flash(f"El valor '{valor}' ya existe en ese sector", "error")
    return redirect(url_for("catalogos"))


@app.route("/catalogos/<tabla>/<int:id>/toggle", methods=["POST"])
@admin_required
def toggle_catalogo(tabla, id):
    if tabla not in ("cat_tipo_op", "cat_sector", "cat_tipo_prop", "cat_motivo_baja"):
        flash("Tabla inválida", "error")
        return redirect(url_for("catalogos"))
    execute(f"UPDATE {tabla} SET activo = NOT activo WHERE id=%s", (id,))
    flash("Estado actualizado", "success")
    return redirect(url_for("catalogos"))


@app.route("/catalogos/<tabla>/<int:id>/eliminar", methods=["POST"])
@admin_required
def eliminar_catalogo(tabla, id):
    if tabla not in ("cat_tipo_op", "cat_sector", "cat_tipo_prop", "cat_motivo_baja"):
        flash("Tabla inválida", "error")
        return redirect(url_for("catalogos"))
    execute(f"DELETE FROM {tabla} WHERE id=%s", (id,))
    flash("Registro eliminado", "success")
    return redirect(url_for("catalogos"))


# ── Logs ──────────────────────────────────────────
@app.route("/logs")
@admin_required
def logs():
    fecha  = request.args.get("fecha", "").strip()
    nombre = request.args.get("nombre", "").strip()
    page   = max(1, int(request.args.get("page", 1)))
    per    = 50
    offset = (page - 1) * per

    where, params = ["1=1"], []
    if fecha:
        where.append("fecha::date = %s")
        params.append(fecha)
    if nombre:
        where.append("nombre ILIKE %s")
        params.append(f"%{nombre}%")

    cond  = " AND ".join(where)
    total = query(f"SELECT COUNT(*) AS c FROM logs WHERE {cond}", params, fetchone=True)["c"]
    rows  = query(
        f"SELECT fecha, hora, user_id, nombre, accion FROM logs WHERE {cond} ORDER BY fecha DESC, hora DESC LIMIT %s OFFSET %s",
        params + [per, offset]
    )
    pages = (total + per - 1) // per
    return render_template("logs.html", rows=rows, page=page, pages=pages, total=total,
                           fecha=fecha, nombre=nombre)


# ── Kanban pipeline ───────────────────────────────
ETAPAS = ['NUEVO', 'CONTACTADO', 'VISITA', 'CONTRATANDO', 'CIERRE']

@app.route("/kanban")
@login_required
def kanban():
    # USER solo ve sus propios prospectos; ADMIN puede filtrar por cualquier asesor
    if is_admin():
        asesor_sel = request.args.get("asesor", "").strip().upper()
    else:
        asesor_sel = session.get("nombre", "").upper()
    columnas = {}
    for etapa in ETAPAS:
        if asesor_sel:
            columnas[etapa] = query("""
                SELECT id, propietario, asesor, sector, tipo_prop, tipo_op, precio
                FROM prospectos
                WHERE UPPER(COALESCE(etapa,'NUEVO')) = %s
                  AND UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
                  AND UPPER(COALESCE(asesor,'')) = %s
                ORDER BY id DESC
            """, (etapa, asesor_sel))
        else:
            columnas[etapa] = query("""
                SELECT id, propietario, asesor, sector, tipo_prop, tipo_op, precio
                FROM prospectos
                WHERE UPPER(COALESCE(etapa,'NUEVO')) = %s
                  AND UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
                ORDER BY id DESC
            """, (etapa,))
    return render_template("kanban.html", columnas=columnas, etapas=ETAPAS,
                           asesor_sel=asesor_sel, es_admin=is_admin())


@app.route("/api/prospectos/<int:id>/etapa", methods=["POST"])
@admin_required
def api_set_etapa(id):
    etapa = request.json.get("etapa", "").upper()
    if etapa not in ETAPAS:
        return jsonify({"error": "etapa inválida"}), 400
    execute("UPDATE prospectos SET etapa=%s WHERE id=%s", (etapa, id))
    return jsonify({"ok": True})


# ── Bot Stats ──────────────────────────────────────
@app.route("/bot")
@admin_required
def bot_hub():
    return render_template("bot_hub.html")

@app.route("/bot-stats")
@admin_required
def bot_stats():
    # Comandos más usados
    top_acciones = query("""
        SELECT accion AS label, COUNT(*) AS c
        FROM logs
        WHERE accion IS NOT NULL AND accion <> ''
        GROUP BY accion ORDER BY c DESC LIMIT 15
    """)
    # Búsquedas por día — últimos 30 días
    por_dia = query("""
        SELECT fecha::text AS dia, COUNT(*) AS c
        FROM logs
        WHERE fecha >= CURRENT_DATE - INTERVAL '30 days'
        GROUP BY fecha ORDER BY fecha
    """)
    # Usuarios más activos
    top_usuarios = query("""
        SELECT COALESCE(nombre,'Desconocido') AS label, COUNT(*) AS c
        FROM logs
        WHERE nombre IS NOT NULL
        GROUP BY nombre ORDER BY c DESC LIMIT 10
    """)
    # Total de interacciones hoy
    hoy = query("""
        SELECT COUNT(*) AS c FROM logs WHERE fecha = CURRENT_DATE
    """, fetchone=True)
    return render_template(
        "bot_stats.html",
        top_acciones=[dict(r) for r in top_acciones],
        por_dia=[dict(r) for r in por_dia],
        top_usuarios=[dict(r) for r in top_usuarios],
        total_hoy=hoy["c"] if hoy else 0,
    )


# ── Reportes ──────────────────────────────────────
@app.route("/reportes")
@admin_required
def reportes():
    return render_template("reportes_hub.html")


@app.route("/reportes/asesores")
@admin_required
def reporte_asesores():
    # Resumen por asesor: propiedades activas, captaciones últimos 30 días,
    # prospectos activos, cierres
    rows = query("""
        SELECT
            COALESCE(a.nombre, 'SIN ASESOR') AS asesor,
            COALESCE(pa.activas,   0) AS props_activas,
            COALESCE(pc.mes30,     0) AS caps_mes,
            COALESCE(pr.total,     0) AS pros_activos,
            COALESCE(ci.cierres,   0) AS cierres,
            COALESCE(op.ops_cerradas, 0) AS ops_cerradas
        FROM (
            SELECT DISTINCT nombre FROM usuarios WHERE autorizado=TRUE
        ) a
        LEFT JOIN (
            SELECT asesor, COUNT(*) AS activas
            FROM propiedades WHERE UPPER(COALESCE(status,'ACTIVO')) NOT IN ('BAJA','VENDIDA','RENTADA')
            GROUP BY asesor
        ) pa ON UPPER(pa.asesor)=UPPER(a.nombre)
        LEFT JOIN (
            SELECT asesor, COUNT(*) AS mes30
            FROM propiedades
            WHERE UPPER(COALESCE(status,'ACTIVO')) NOT IN ('BAJA','VENDIDA','RENTADA')
              AND fecha >= CURRENT_DATE - INTERVAL '30 days'
            GROUP BY asesor
        ) pc ON UPPER(pc.asesor)=UPPER(a.nombre)
        LEFT JOIN (
            SELECT asesor, COUNT(*) AS total
            FROM prospectos WHERE UPPER(COALESCE(status,'ACTIVO'))<>'BAJA'
            GROUP BY asesor
        ) pr ON UPPER(pr.asesor)=UPPER(a.nombre)
        LEFT JOIN (
            SELECT asesor, COUNT(*) AS cierres
            FROM prospectos WHERE UPPER(COALESCE(etapa,'NUEVO'))='CIERRE'
            GROUP BY asesor
        ) ci ON UPPER(ci.asesor)=UPPER(a.nombre)
        LEFT JOIN (
            SELECT asesor, COUNT(*) AS ops_cerradas
            FROM propiedades
            WHERE UPPER(COALESCE(status,'')) IN ('VENDIDA','RENTADA')
            GROUP BY asesor
        ) op ON UPPER(op.asesor)=UPPER(a.nombre)
        ORDER BY ops_cerradas DESC, props_activas DESC
    """)
    # Captaciones por asesor por mes (últimos 6 meses)
    por_mes = query("""
        SELECT COALESCE(asesor,'SIN ASESOR') AS asesor,
               TO_CHAR(fecha,'YYYY-MM') AS mes,
               COUNT(*) AS c
        FROM propiedades
        WHERE fecha >= CURRENT_DATE - INTERVAL '6 months'
        GROUP BY 1,2 ORDER BY 2,3 DESC
    """)
    return render_template("reporte_asesores.html",
                           rows=[dict(r) for r in rows],
                           por_mes=[dict(r) for r in por_mes])


@app.route("/reportes/sin-actividad")
@admin_required
def reporte_sin_actividad():
    from datetime import date, timedelta
    dias   = int(request.args.get("dias", 30))
    corte  = date.today() - timedelta(days=dias)
    rows = query("""
        SELECT p.id, p.propietario, p.asesor, p.tipo_prop, p.sector,
               p.precio, p.fecha,
               MAX(n.fecha) AS ultima_nota,
               COUNT(n.id)  AS total_notas,
               CASE WHEN MAX(n.fecha) IS NOT NULL
                    THEN (CURRENT_DATE - MAX(n.fecha))
                    ELSE NULL END AS dias_sin_nota
        FROM propiedades p
        LEFT JOIN notas n ON n.tabla='propiedades' AND n.registro_id=p.id
        WHERE UPPER(COALESCE(p.status,'ACTIVO')) NOT IN ('BAJA','VENDIDA','RENTADA')
        GROUP BY p.id, p.propietario, p.asesor, p.tipo_prop, p.sector, p.precio, p.fecha
        HAVING MAX(n.fecha) < %s OR MAX(n.fecha) IS NULL
        ORDER BY ultima_nota ASC NULLS FIRST, p.fecha ASC
    """, (corte,))
    return render_template("reporte_sin_actividad.html",
                           rows=[dict(r) for r in rows], dias=dias)


@app.route("/reportes/embudo")
@admin_required
def reporte_embudo():
    # Conteo por etapa
    por_etapa = {e: 0 for e in ETAPAS}
    rows = query("""
        SELECT UPPER(COALESCE(etapa,'NUEVO')) AS etapa, COUNT(*) AS c
        FROM prospectos
        WHERE UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
        GROUP BY 1
    """)
    for r in rows:
        if r["etapa"] in por_etapa:
            por_etapa[r["etapa"]] = r["c"]

    # Embudo por asesor
    por_asesor = query("""
        SELECT COALESCE(asesor,'SIN ASESOR') AS asesor,
               UPPER(COALESCE(etapa,'NUEVO')) AS etapa,
               COUNT(*) AS c
        FROM prospectos
        WHERE UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
        GROUP BY 1,2 ORDER BY 1,2
    """)
    # Agrupar por asesor
    asesor_etapas = {}
    for r in por_asesor:
        a = r["asesor"]
        if a not in asesor_etapas:
            asesor_etapas[a] = {e: 0 for e in ETAPAS}
        if r["etapa"] in ETAPAS:
            asesor_etapas[a][r["etapa"]] = r["c"]

    return render_template("reporte_embudo.html",
                           por_etapa=por_etapa,
                           asesor_etapas=asesor_etapas,
                           etapas=ETAPAS)


# ── Historial Bot ──────────────────────────────────
@app.route("/bot/historial")
@admin_required
def bot_historial():
    usuarios_bot = query("""
        SELECT user_id, nombre,
               COUNT(*) AS interacciones,
               MAX(fecha || ' ' || hora::text) AS ultima
        FROM logs
        GROUP BY user_id, nombre
        ORDER BY MAX(fecha) DESC, MAX(hora) DESC
    """)
    return render_template("bot_historial.html",
                           usuarios=[dict(r) for r in usuarios_bot])


@app.route("/bot/historial/<user_id>")
@admin_required
def bot_historial_usuario(user_id):
    nombre = query(
        "SELECT nombre FROM logs WHERE user_id=%s LIMIT 1", (user_id,), fetchone=True
    )
    conversacion = query("""
        SELECT id, fecha, hora, accion
        FROM logs WHERE user_id=%s
        ORDER BY fecha DESC, hora DESC
        LIMIT 200
    """, (user_id,))
    return render_template("bot_historial_usuario.html",
                           user_id=user_id,
                           nombre=nombre["nombre"] if nombre else user_id,
                           conversacion=[dict(r) for r in conversacion])


# ── Mapa de propiedades ────────────────────────────
import re as _re
import urllib.request as _urlreq

def _parse_latlng_direct(url):
    """Intenta extraer lat/lng directamente de la URL (funciona con URLs largas de Google Maps)."""
    if not url:
        return None, None
    for pattern in [
        r'@(-?\d+\.?\d+),(-?\d+\.?\d+)',
        r'[?&]q=(-?\d+\.?\d+),(-?\d+\.?\d+)',
        r'll=(-?\d+\.?\d+),(-?\d+\.?\d+)',
        r'(-?\d{1,2}\.\d{5,}),(-?\d{2,3}\.\d{5,})',
    ]:
        m = _re.search(pattern, url)
        if m:
            try:
                return float(m.group(1)), float(m.group(2))
            except ValueError:
                pass
    return None, None

def _resolve_latlng(url):
    """Resuelve URL corta (goo.gl) siguiendo redirect y extrae lat/lng."""
    if not url:
        return None, None
    # Primero intenta parseo directo
    lat, lng = _parse_latlng_direct(url)
    if lat and lng:
        return lat, lng
    # Sigue el redirect para URLs cortas
    try:
        req = _urlreq.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with _urlreq.urlopen(req, timeout=8) as r:
            final = r.geturl()
        lat, lng = _parse_latlng_direct(final)
        if lat and lng:
            return lat, lng
    except Exception:
        pass
    return None, None

@app.route("/mapa")
@login_required
def mapa():
    f = _get_filtros(request.args)
    cond, params = _build_where(f, "propiedades")

    # Solo propiedades con coords ya cacheadas en BD (no hacer requests HTTP aquí)
    rows = query(
        f"SELECT id,propietario,asesor,tipo_op,sector,tipo_prop,precio,maps,link_sir,area,status,lat,lng "
        f"FROM propiedades WHERE {cond} AND lat IS NOT NULL AND lng IS NOT NULL ORDER BY id DESC",
        params
    )
    # Cuántas tienen maps pero sin coords aún
    sin_rows = query(
        f"SELECT COUNT(*) AS c FROM propiedades WHERE {cond} "
        f"AND maps IS NOT NULL AND TRIM(maps)<>'' AND (lat IS NULL OR lng IS NULL)",
        params
    )
    sin_geo = sin_rows[0]['c'] if sin_rows else 0

    geo = []
    for r in rows:
        geo.append({
            'id': r['id'], 'propietario': r['propietario'] or '',
            'asesor': r['asesor'] or '', 'tipo_op': r['tipo_op'] or '',
            'sector': r['sector'] or '', 'tipo_prop': r['tipo_prop'] or '',
            'precio': float(r['precio']) if r['precio'] else None,
            'area': r['area'] or '', 'maps': r['maps'] or '',
            'link_sir': r['link_sir'] or '',
            'status': r['status'] or '', 'lat': r['lat'], 'lng': r['lng'],
        })

    sin_geo = len(rows) - len(geo)
    return render_template("mapa.html", f=f, propiedades=geo,
                           total=len(geo), sin_geo=sin_geo, es_admin=is_admin())


# ── API rápida para autocompletar ─────────────────
@app.route("/mapa/geocodificar", methods=["POST"])
def geocodificar_batch():
    token = request.args.get("token") or request.form.get("token")
    if not session.get("logged_in") and token != os.environ.get("SECRET_KEY", ""):
        return jsonify({"error": "no autorizado"}), 403
    if session.get("logged_in") and not is_admin():
        return jsonify({"error": "no autorizado"}), 403
    rows = query(
        "SELECT id, maps FROM propiedades "
        "WHERE maps IS NOT NULL AND TRIM(maps)<>'' AND (lat IS NULL OR lng IS NULL)"
    )
    ok = err = 0
    for r in rows:
        lat, lng = _resolve_latlng(r['maps'])
        if lat and lng:
            execute("UPDATE propiedades SET lat=%s, lng=%s WHERE id=%s", (lat, lng, r['id']))
            ok += 1
        else:
            err += 1
    return jsonify({"geocodificadas": ok, "sin_coords": err})


@app.route("/api/asesores")
@login_required
def api_asesores():
    rows = query("SELECT DISTINCT asesor FROM propiedades WHERE asesor IS NOT NULL ORDER BY asesor")
    return jsonify([r["asesor"] for r in rows])


@app.route("/health")
def health():
    return "ok", 200


# ══════════════════════════════════════════════════════════════════════
# WEBAPP — Alta de propiedad desde Telegram (sin login, con token)
# ══════════════════════════════════════════════════════════════════════
import hmac as _hmac
import hashlib as _hashlib
import json as _json
import base64 as _base64
import time as _time

# Secreto compartido entre bot y admin — debe estar en las env vars de ambos servicios
_WEBAPP_SECRET = os.getenv("WEBAPP_SECRET", "webapp-secret-cambiar-en-produccion")
_WEBAPP_TOKEN_TTL = 3600  # 1 hora


def webapp_validar_token(tok: str) -> dict | None:
    """Valida un token HMAC generado por el bot. Devuelve payload o None."""
    try:
        payload_b64, sig = tok.rsplit(".", 1)
        expected = _hmac.new(
            _WEBAPP_SECRET.encode(),
            payload_b64.encode(),
            _hashlib.sha256
        ).hexdigest()
        if not _hmac.compare_digest(sig, expected):
            return None
        payload = _json.loads(_base64.urlsafe_b64decode(payload_b64 + "==").decode())
        if _time.time() > payload["exp"]:
            return None
        return {"user_id": payload["uid"], "nombre_asesor": payload["asesor"]}
    except Exception:
        return None


@app.route("/webapp/nueva-propiedad")
def webapp_nueva_propiedad():
    tok = request.args.get("token", "")
    info = webapp_validar_token(tok)
    if not info:
        return "<h2 style='font-family:sans-serif;padding:2rem'>⛔ Enlace expirado o inválido.<br>Genera uno nuevo desde el bot.</h2>", 403

    # Catálogos necesarios para el formulario
    try:
        sectores   = query("SELECT DISTINCT etiqueta FROM cat_sector    WHERE activo ORDER BY etiqueta")
        tipos_prop = query("SELECT etiqueta, sector FROM cat_tipo_prop WHERE activo ORDER BY sector, orden")
        tipos_op   = query("SELECT DISTINCT etiqueta FROM cat_tipo_op   WHERE activo ORDER BY etiqueta")
    except Exception:
        retry_url = request.url
        return (
            "<!doctype html><html><head><meta charset='utf-8'>"
            f"<meta http-equiv='refresh' content='4;url={retry_url}'>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            "<style>body{{font-family:sans-serif;display:flex;flex-direction:column;"
            "align-items:center;justify-content:center;min-height:100vh;margin:0;"
            "background:var(--tg-theme-bg-color,#f9fafb);color:var(--tg-theme-text-color,#111)}}"
            "p{{color:#888;font-size:14px;text-align:center}}</style></head>"
            "<body><p style='font-size:48px'>⏳</p>"
            "<p><strong>Conectando con la base de datos…</strong></p>"
            "<p>Recargando en 4 segundos</p>"
            "<script>if(window.Telegram?.WebApp)Telegram.WebApp.ready();</script>"
            "</body></html>"
        ), 503

    return render_template(
        "webapp_nueva_propiedad.html",
        token=tok,
        nombre_asesor=info["nombre_asesor"],
        cat_sectores=sectores,
        cat_tipos_prop=tipos_prop,
        cat_tipos_op=tipos_op,
    )


def _aplicar_marca_agua(datos: bytes, mime: str) -> bytes:
    """Aplica marca de agua con logo.png centrado a la imagen (igual que el bot)."""
    try:
        from PIL import Image
        import io as _io
        _BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        logo_path = os.path.join(_BASE, "logo.png")

        img = Image.open(_io.BytesIO(datos)).convert("RGBA")
        img.thumbnail((1600, 1600))

        if os.path.exists(logo_path):
            logo = Image.open(logo_path).convert("RGBA")
            ancho_logo = int(img.width * 1.25)
            ratio      = ancho_logo / logo.width
            logo       = logo.resize((ancho_logo, int(logo.height * ratio)))
            alpha      = logo.split()[3].point(lambda p: p * 0.25)
            logo.putalpha(alpha)
            x = (img.width  - logo.width)  // 2
            y = (img.height - logo.height) // 2
            img.paste(logo, (x, y), logo)

        buf = _io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=90)
        return buf.getvalue()
    except Exception as e:
        print(f"⚠️  Marca de agua error: {e}")
        return datos  # devuelve original si falla


@app.route("/webapp/nueva-propiedad/submit", methods=["POST"])
def webapp_nueva_propiedad_submit():
    tok = request.form.get("token", "")
    info = webapp_validar_token(tok)
    if not info:
        return jsonify({"ok": False, "error": "Token expirado"}), 403

    def up(v): return v.strip().upper() if v else ""

    clasificacion = up(request.form.get("clasificacion")) or "I"
    propietario   = up(request.form.get("propietario"))
    area          = up(request.form.get("area"))
    tipo_op       = up(request.form.get("tipo_op"))
    sector        = up(request.form.get("sector"))
    tipo_prop     = up(request.form.get("tipo_prop"))
    precio_raw    = request.form.get("precio", "").strip()
    m2t_raw       = request.form.get("m2t", "").strip()
    m2c_raw       = request.form.get("m2c", "").strip()
    descripcion   = up(request.form.get("descripcion", "")) or None
    maps          = request.form.get("maps", "").strip() or None
    link_sir      = request.form.get("link_sir", "").strip() or None
    portada_idx   = request.form.get("portada_idx", "0")
    fotos         = request.files.getlist("fotos")

    if not propietario or not tipo_op or not sector or not tipo_prop \
            or not area or not precio_raw or not descripcion:
        return jsonify({"ok": False, "error": "Faltan campos obligatorios"}), 400

    try:
        precio = int(float(precio_raw)) if precio_raw else None
    except ValueError:
        precio = None
    try:
        m2t = float(m2t_raw) if m2t_raw else None
    except ValueError:
        m2t = None
    try:
        m2c = float(m2c_raw) if m2c_raw else None
    except ValueError:
        m2c = None
    try:
        portada_idx = int(portada_idx)
    except Exception:
        portada_idx = 0

    # ── 1. INSERT primero (sin link_drive) — garantiza que la propiedad quede en BD ──
    prop_id = None
    try:
        rows = query_write("""
            INSERT INTO propiedades
                (clasificacion, propietario, area, tipo_op, sector,
                 tipo_prop, precio, m2t, m2c, descripcion, maps,
                 link_sir, asesor, status, fecha)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ACTIVO',CURRENT_TIMESTAMP)
            RETURNING id
        """, (clasificacion, propietario, area or None,
              tipo_op, sector, tipo_prop, precio, m2t, m2c,
              descripcion or None, maps, link_sir,
              info["nombre_asesor"].strip().upper()))
        prop_id = rows[0]["id"] if rows else None
        print(f"✅ INSERT propiedades id={prop_id} asesor={info.get('nombre_asesor')}")
    except Exception as e:
        import traceback
        print(f"❌ INSERT propiedades error: {e}\n{traceback.format_exc()}")
        return jsonify({"ok": False, "error": str(e)}), 500

    # ── 2. Leer bytes de fotos ANTES de soltar la request ────────────
    fotos_validas = [f for f in fotos if f and f.filename and f.filename.strip()]
    n_fotos = len(fotos_validas)

    # Reordenar: portada primero y leer bytes en memoria (el objeto FileStorage
    # deja de ser válido una vez que la request termina)
    fotos_bytes = []  # lista de (bytes, mimetype)
    if fotos_validas:
        if 0 <= portada_idx < n_fotos:
            fotos_validas.insert(0, fotos_validas.pop(portada_idx))
        for f in fotos_validas:
            fotos_bytes.append((f.read(), f.mimetype or "image/jpeg"))

    # ── 3. Drive + Telegram en hilo background (evita WORKER TIMEOUT) ─
    if prop_id:
        nombre_carpeta = f"{propietario} {tipo_prop} {sector}".strip()
        maps_val   = maps
        link_sir_v = link_sir

        def _bg_drive_telegram(pid, carpeta, fb, maps_v, sir_v):
            import traceback as _tb
            link_drive = None
            try:
                if fb:
                    folder_id = _drive_crear_carpeta(carpeta)
                    if folder_id:
                        _drive_hacer_publico(folder_id)
                        sub_orig  = _drive_crear_subcarpeta("ORIGINAL", folder_id)
                        sub_marca = _drive_crear_subcarpeta("MARCA",    folder_id)
                        for i, (datos_orig, mime) in enumerate(fb):
                            nombre = "portada.jpeg" if i == 0 else f"foto_{i:02d}.jpeg"
                            if sub_orig:
                                _drive_subir_bytes(nombre, datos_orig, "image/jpeg", sub_orig)
                            if sub_marca:
                                datos_marca = _aplicar_marca_agua(datos_orig, mime)
                                _drive_subir_bytes(nombre, datos_marca, "image/jpeg", sub_marca)
                        link_drive = f"https://drive.google.com/drive/folders/{folder_id}"
                        execute("UPDATE propiedades SET link_drive=%s WHERE id=%s",
                                (link_drive, pid))
                        print(f"✅ Drive OK id={pid}: {link_drive}")
            except Exception as e:
                print(f"⚠️  Error Drive id={pid}: {e}\n{_tb.format_exc()}")

            # Notificar grupo Telegram (con link_drive ya actualizado en BD)
            try:
                prop_full = query("SELECT * FROM propiedades WHERE id=%s",
                                  (pid,), fetchone=True)
                if prop_full:
                    d = dict(prop_full)
                    texto = "<b>🏡 NUEVA PROPIEDAD 🏡</b>\n\n" + _tarjeta_propiedad(d)
                    if fb:
                        texto += f"\n\n📤 {len(fb)} foto(s) subida(s) a Drive"
                    botones = []
                    if maps_v:
                        botones.append({"text": "📍 Ubicación", "url": maps_v})
                    if d.get("link_drive"):
                        botones.append({"text": "📁 Drive", "url": d["link_drive"]})
                    if sir_v:
                        botones.append({"text": "🔗 SIR", "url": sir_v})
                    _tg_enviar_grupo(texto, botones or None)
            except Exception as e:
                print(f"⚠️  Error notificando Telegram id={pid}: {e}")

        import threading as _t
        _t.Thread(
            target=_bg_drive_telegram,
            args=(prop_id, nombre_carpeta, fotos_bytes, maps_val, link_sir_v),
            daemon=True,
        ).start()

    return jsonify({"ok": True, "id": prop_id, "fotos": n_fotos})


# ── WebApp: Nuevo Prospecto ───────────────────────────────────────
@app.route("/webapp/nuevo-prospecto")
def webapp_nuevo_prospecto():
    tok  = request.args.get("token", "")
    info = webapp_validar_token(tok)
    if not info:
        return "Token expirado o inválido", 403
    tipos_op, sectores, tipos_prop = get_catalogos()
    return render_template(
        "webapp_nuevo_prospecto.html",
        token=tok,
        nombre_asesor=info["nombre_asesor"],
        cat_tipos_op=tipos_op,
        cat_sectores=sectores,
        cat_tipos_prop=tipos_prop,
    )


@app.route("/webapp/nuevo-prospecto/submit", methods=["POST"])
def webapp_nuevo_prospecto_submit():
    tok  = request.form.get("token", "")
    info = webapp_validar_token(tok)
    if not info:
        return jsonify({"ok": False, "error": "Token expirado"}), 403

    def up(v): return v.strip().upper() if v else ""

    clasificacion = up(request.form.get("clasificacion")) or "I"
    propietario   = up(request.form.get("propietario"))
    telefono      = request.form.get("telefono", "").strip() or None
    tipo_op       = up(request.form.get("tipo_op"))
    sector        = up(request.form.get("sector"))
    tipo_prop     = up(request.form.get("tipo_prop"))
    area          = up(request.form.get("area"))
    descripcion   = up(request.form.get("descripcion", "")) or None
    precio_raw    = request.form.get("precio", "").strip()
    m2t_raw       = request.form.get("m2t", "").strip()
    m2c_raw       = request.form.get("m2c", "").strip()

    if not propietario or not tipo_op or not sector or not tipo_prop \
            or not area or not precio_raw or not telefono or not descripcion:
        return jsonify({"ok": False, "error": "Faltan campos obligatorios"}), 400

    try: precio = int(float(precio_raw)) if precio_raw else None
    except ValueError: precio = None
    try: m2t = float(m2t_raw) if m2t_raw else None
    except ValueError: m2t = None
    try: m2c = float(m2c_raw) if m2c_raw else None
    except ValueError: m2c = None

    try:
        rows = query_write("""
            INSERT INTO prospectos
                (clasificacion, propietario, telefono, area, tipo_op, sector,
                 tipo_prop, precio, m2t, m2c, descripcion, asesor,
                 status, etapa, fecha)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ACTIVO','NUEVO',NOW())
            RETURNING id
        """, (clasificacion, propietario, telefono, area or None,
              tipo_op, sector, tipo_prop, precio, m2t, m2c,
              descripcion or None, info["nombre_asesor"].strip().upper()))
        pros_id = rows[0]["id"] if rows else None
        print(f"✅ INSERT prospectos id={pros_id} asesor={info.get('nombre_asesor')}")
    except Exception as e:
        import traceback
        print(f"❌ INSERT prospectos error: {e}\n{traceback.format_exc()}")
        return jsonify({"ok": False, "error": str(e)}), 500

    # Notificar grupo Telegram
    if pros_id:
        def _notify():
            try:
                d = query("SELECT * FROM prospectos WHERE id=%s", (pros_id,), fetchone=True)
                if d:
                    d = dict(d)
                    fecha_str = d["fecha"].strftime("%d-%b-%y").lower() if d.get("fecha") else "—"
                    m2t_ = d.get("m2t") or "—"; m2c_ = d.get("m2c") or "—"
                    tel  = d.get("telefono") or "—"
                    texto = (
                        "<b>🧲 NUEVO PROSPECTO 🧲</b>\n\n"
                        f"🧲 <b>{str(d.get('tipo_prop','')).upper()}</b>  "
                        f"{d.get('tipo_op','')}  {d.get('sector','')}\n"
                        f"💰 <b>{_formatear_precio(d.get('precio'))}</b>\n"
                        f"📐 MT: {m2t_}  |  MC: {m2c_}\n"
                        f"👤 {d.get('propietario','—')}\n"
                        f"🤝 {d.get('asesor','—')}  |  ID: {d.get('id','')}  |  🗓 {fecha_str}"
                    )
                    if d.get("descripcion"):
                        texto += f"\n\n{d['descripcion']}"
                    _tg_enviar_grupo(texto)
            except Exception as e:
                print(f"⚠️  Telegram prospecto error: {e}")
        import threading as _t2
        _t2.Thread(target=_notify, daemon=True).start()

    return jsonify({"ok": True, "id": pros_id})


# init_db corre en hilo daemon para no bloquear el arranque de gunicorn.
# ThreadedConnectionPool garantiza acceso concurrente seguro al pool.
def _run_init_db():
    """
    Solo ejecuta init_db si falta alguna tabla crítica.
    Evita ALTER TABLE locks en cada arranque que bloquean al worker.
    Aplica migraciones ligeras (nuevas columnas) de forma incremental.
    """
    import time as _t
    _t.sleep(2)
    try:
        # Verificación rápida: si 'cierres' existe, el schema ya está completo
        row = query(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_name='cierres' LIMIT 1"
        )
        if row:
            print("✅ Schema OK — init_db omitido")
        else:
            init_db()
            print("✅ init_db completado")

        # Migraciones incrementales (columnas nuevas) — rápidas, no bloquean
        conn = get_db()
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE prospectos ADD COLUMN IF NOT EXISTS telefono TEXT")
        finally:
            conn.autocommit = False
            release_db(conn)
        print("✅ Migraciones incrementales OK")
    except Exception as e:
        print(f"⚠️  init_db falló: {e}")

import threading as _threading
_threading.Thread(target=_run_init_db, daemon=True).start()


if __name__ == "__main__":
    port = int(os.environ.get("PORT") or os.environ.get("ADMIN_PORT", "5050"))
    debug = not bool(os.environ.get("RAILWAY_ENVIRONMENT"))
    app.run(host="0.0.0.0", port=port, debug=debug)
