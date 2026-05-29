"""
Bot de Telegram para gestión de propiedades inmobiliarias.
Integra Google Drive, Google Sheets y generación de PDF.
"""
import os
import json
import hmac
import hashlib
import base64
import psycopg2
import traceback

import re
import time
import shutil
import unicodedata
from datetime import datetime

from PIL import Image
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload

from telegram import (
    Update, ReplyKeyboardMarkup,
    InlineKeyboardButton, InlineKeyboardMarkup,
    InputMediaPhoto, WebAppInfo,
)
from telegram.ext import (
    ApplicationBuilder, MessageHandler,
    filters, ContextTypes, CallbackQueryHandler,
)

from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer,
    Image as RLImage, PageBreak, Table, TableStyle,
    HRFlowable, KeepTogether,
)
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# ── Colores corporativos ──────────────────────────
_REMAX_ROJO  = colors.HexColor("#C8102E")
_REMAX_AZUL  = colors.HexColor("#003DA5")
_GRIS_CLARO  = colors.HexColor("#F2F2F2")
_GRIS_BORDE  = colors.HexColor("#CCCCCC")

# ── Márgenes PDF ─────────────────────────────────
_PDF_TOP    = 78
_PDF_BOTTOM = 46
_PDF_LEFT   = 42
_PDF_RIGHT  = 42

# ─────────────────────────────────────────────
# CONFIGURACIÓN
# ─────────────────────────────────────────────


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# =====================================
# CARPETA TEMP
# =====================================
TEMP_DIR = os.path.join(
    BASE_DIR,
    "temp"
)

os.makedirs(
    TEMP_DIR,
    exist_ok=True
)


pdfmetrics.registerFont(TTFont("ArialNarrow",      os.path.join(BASE_DIR, "font/ARIALN.TTF")))
pdfmetrics.registerFont(TTFont("ArialNarrow-Bold", os.path.join(BASE_DIR, "font/ARIALNB.TTF")))


def require_env(name: str, *, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None or str(value).strip() == "":
        raise RuntimeError(f"Falta la variable de entorno requerida: {name}")
    return value


def build_temp_path(prefix: str, suffix: str) -> str:
    return os.path.join(TEMP_DIR, f"{prefix}_{time.time_ns()}{suffix}")


def safe_remove(path: str | None) -> None:
    if path and os.path.exists(path):
        os.remove(path)


def to_int(value, default: int = 0) -> int:
    limpio = re.sub(r"[^\d-]", "", str(value or ""))
    if not limpio or limpio == "-":
        return default
    try:
        return int(limpio)
    except (TypeError, ValueError):
        return default


def to_float(value, default: float = 0.0) -> float:
    texto = str(value or "").strip()
    if not texto:
        return default
    try:
        return float(texto)
    except (TypeError, ValueError):
        return default


TOKEN        = require_env("TELEGRAM_BOT_TOKEN")
FOLDER_ID    = require_env("GOOGLE_DRIVE_FOLDER_ID")
SHEET_ID     = require_env("GOOGLE_SHEET_ID")
GROUP_ID     = int(require_env("TELEGRAM_GROUP_ID"))
DATABASE_URL = (
    os.getenv("DATABASE_URL") or
    os.getenv("DATABASE_PUBLIC_URL")
)
ADMIN_URL      = os.getenv("ADMIN_URL", "").rstrip("/")   # ej. https://mi-admin.onrender.com
WEBAPP_SECRET  = os.getenv("WEBAPP_SECRET", "webapp-secret-cambiar-en-produccion")



TIPOS = {
    "BOD":   ("BODEGA",                 "COMERCIAL"),
    "BODI":  ("BODEGA",                 "INDUSTRIAL"),
    "CASA":  ("CASA",                   "RESIDENCIAL"),
    "CASAC": ("CASA COMERCIAL",         "RESIDENCIAL"),
    "COND":  ("CASA EN CONDOMINIO",     "RESIDENCIAL"),
    "CEN":   ("CENTRO COMERCIAL",       "COMERCIAL"),
    "CONDC": ("CONDOMINIO COMERCIAL",   "COMERCIAL"),
    "CONS":  ("CONSULTORIO COMERCIAL",  "COMERCIAL"),
    "DEP":   ("DEPARTAMENTO",           "RESIDENCIAL"),
    "DES":   ("DESARROLLO",             "RESIDENCIAL"),
    "EDI":   ("EDIFICIO",               "RESIDENCIAL"),
    "EDIC":  ("EDIFICIO COMERCIAL",     "COMERCIAL"),
    "FAB":   ("FABRICA INDUSTRIAL",     "INDUSTRIAL"),
    "FIN":   ("FINCA/RANCHO",           "AGROPECUARIO"),
    "FINC":  ("FINCA/RANCHO COMERCIAL", "COMERCIAL"),
    "HOS":   ("HOSPITAL COMERCIAL",     "COMERCIAL"),
    "HOT":   ("HOTEL COMERCIAL",        "COMERCIAL"),
    "LOC":   ("LOCAL COMERCIAL",        "COMERCIAL"),
    "NAV":   ("NAVE INDUSTRIAL",        "INDUSTRIAL"),
    "OFI":   ("OFICINA COMERCIAL",      "COMERCIAL"),
    "PAR":   ("PARQUE INDUSTRIAL",      "INDUSTRIAL"),
    "PLA":   ("PLAZA COMERCIAL",        "COMERCIAL"),
    "TER":   ("TERRENO",                "COMERCIAL"),
    "TERC":  ("TERRENO COMERCIAL",      "COMERCIAL"),
    "TERI":  ("TERRENO INDUSTRIAL",     "INDUSTRIAL"),
    "TERR":  ("TERRENO RESIDENCIAL",    "RESIDENCIAL"),
}

MAPA_SECTOR = {
    "RES": ("RES", "RESIDENCIAL"),
    "COM": ("COM", "COMERCIAL"),
    "IND": ("IND", "INDUSTRIAL"),
    "AGR": ("AGR", "AGRICOLA"),
}

PALABRAS_FILTRO_CLAS = {"E", "EXTERNA", "EXTERNAS", "TODAS", "ALL", "*"}

TIPOS_PROP_DB: set = set()
AREAS_DB:      set = set()

# ─────────────────────────────────────────────
# SERVICIOS GOOGLE
# ─────────────────────────────────────────────
_token_json_str = os.getenv("GOOGLE_TOKEN_JSON")
if _token_json_str:
    # Render: credenciales en variable de entorno
    _creds = Credentials.from_authorized_user_info(json.loads(_token_json_str))
else:
    # Local / Railway: leer desde archivo token.json
    _creds = Credentials.from_authorized_user_file(os.path.join(BASE_DIR, "token.json"))
drive_service   = build("drive",  "v3", credentials=_creds)
sheets_service  = build("sheets", "v4", credentials=_creds)

print("🌐 DB URL USADA:", DATABASE_URL)

def _new_conn():
    return psycopg2.connect(
        DATABASE_URL,
        sslmode="require",
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
    )

conn = _new_conn()

def ensure_conn():
    global conn
    try:
        with conn.cursor() as _c:
            _c.execute("SELECT 1")
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        conn = _new_conn()
    return conn

print("✅ Conectado a PostgreSQL")
with conn.cursor() as cur:
    cur.execute("""
    CREATE TABLE IF NOT EXISTS prospectos (
        id SERIAL PRIMARY KEY,
        propietario TEXT,
        asesor TEXT,
        area TEXT,
        tipo_op TEXT,
        sector TEXT,
        tipo_prop TEXT,
        status TEXT,
        clasificacion TEXT,
        descripcion TEXT,
        precio BIGINT,
        m2t REAL,
        m2c REAL,
        fecha TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cur.execute("ALTER TABLE propiedades ADD COLUMN IF NOT EXISTS fecha_baja TIMESTAMP")
    cur.execute("ALTER TABLE prospectos ADD COLUMN IF NOT EXISTS fecha_baja TIMESTAMP")

conn.commit()

def validar_numero(valor: str, permitir_decimal=False):
    valor = valor.strip()

    if "," in valor:
        return False, "❌ No uses comas"

    try:
        if permitir_decimal:
            float(valor)
        else:
            if "." in valor:
                return False, "❌ No se permiten decimales aquí"
            int(valor)

        return True, valor

    except:
        return False, "❌ Debe ser un número válido"
    
# ═══════════════════════════════════════
# NOTIFICAR NUEVO PROSPECTO
# ═══════════════════════════════════════
async def notificar_nuevo_prospecto(
    context,
    data: dict
) -> None:

    try:
        texto = "<b>🧲 NUEVO PROSPECTO 🧲</b>\n\n" + _construir_texto_prospecto(data)

        keyboard = [[
            InlineKeyboardButton("🏠 Buscar propiedad", callback_data=f"buscarprop_0"),
        ]]
        markup = InlineKeyboardMarkup(keyboard)

        await context.bot.send_message(
            chat_id=int(GROUP_ID),
            text=texto,
            reply_markup=markup,
            parse_mode="HTML"
        )

        print("✅ PROSPECTO ENVIADO AL GRUPO")

    except Exception as e:

        print("❌ ERROR PROSPECTO GRUPO")
        print(e)






# =========================================
# BUSCAR MATCHES PARA PROSPECTO
# =========================================
def buscar_propiedades_para_prospecto(data):

    query = """
    SELECT
        id,
        propietario,
        asesor,
        area,
        tipo_op,
        sector,
        tipo_prop,
        status,
        clasificacion,
        descripcion,
        precio,
        m2t,
        m2c,
        maps,
        link_drive,
        link_sir,
        fecha
    FROM propiedades
    WHERE 1=1
    AND UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
    """

    params = []

    # =====================================
    # TIPO OPERACION
    # =====================================
    if data.get("tipo_op"):

        query += """
        AND UPPER(tipo_op) = UPPER(%s)
        """

        params.append(data["tipo_op"])

    # =====================================
    # SECTOR
    # =====================================
    if data.get("sector"):

        query += """
        AND UPPER(sector) = UPPER(%s)
        """

        params.append(data["sector"])

    # =====================================
    # TIPO PROPIEDAD
    # =====================================
    if data.get("tipo_prop"):

        query += """
        AND UPPER(tipo_prop) = UPPER(%s)
        """

        params.append(data["tipo_prop"])

    # =====================================
    # AREA
    # SI VIENE VACIO -> IGNORAR
    # =====================================
    area = normalizar(
        data.get("area", "")
    )

    if area:

        query += """
        AND unaccent(UPPER(COALESCE(area,'')))
        LIKE unaccent(%s)
        """

        params.append(
            f"%{area}%"
        )



    # =====================================
    # PRECIO
    # SI ES 0 -> IGNORAR
    # =====================================
    precio = to_int(data.get("precio"))

    if precio > 0:

        query += """
        AND precio BETWEEN %s AND %s
        """

        params.extend([
            precio * 0.7,
            precio * 1.3
        ])

    # =====================================
    # MT
    # SI ES 0 -> IGNORAR
    # =====================================
    mt = to_float(data.get("m2t"))

    if mt > 0:

        query += """
        AND m2t BETWEEN %s AND %s
        """

        params.extend([
            mt * 0.8,
            mt * 1.2
        ])

    # =====================================
    # MC
    # SI ES 0 -> IGNORAR
    # =====================================
    mc = to_float(data.get("m2c"))

    if mc > 0:

        query += """
        AND m2c BETWEEN %s AND %s
        """

        params.extend([
            mc * 0.8,
            mc * 1.2
        ])

    # =====================================
    # LIMITE
    # =====================================
    query += """
    ORDER BY id DESC
    LIMIT 20
    """

    print("\n🔎 MATCH PROSPECTO")
    print(query)
    print(params)

    with conn.cursor() as cur:

        cur.execute(query, params)

        rows = cur.fetchall()

    resultados = []

    for r in rows:

        resultados.append({
            "id": r[0],
            "propietario": r[1],
            "asesor": r[2],
            "area": r[3],
            "tipo_op": r[4],
            "sector": r[5],
            "tipo_prop": r[6],
            "status": r[7],
            "clasificacion": r[8],
            "descripcion": r[9],
            "precio": r[10],
            "m2t": r[11],
            "m2c": r[12],
            "maps": r[13],
            "link_drive": r[14],
            "link_sir": r[15],
            "fecha": r[16],
        })

    return resultados

# ═══════════════════════════════════════════════
# UTILIDADES GENERALES
# ═══════════════════════════════════════════════
def guardar_en_db(data):
    with conn.cursor() as cur:

        def up(v): return v.upper() if isinstance(v, str) else v
        cur.execute("""
        INSERT INTO propiedades (
            propietario, asesor, area, tipo_op, sector,
            tipo_prop, status, clasificacion, descripcion,
            precio, m2t, m2c, maps, link_drive, fecha
        )
        VALUES (%s,%s,%s,%s,%s,%s,'ACTIVO',%s,%s,%s,%s,%s,%s,%s,CURRENT_TIMESTAMP)
        """, (
            up(data.get('propietario')),
            up(data.get('asesor')),
            up(data.get('area')),
            up(data.get('tipo_op')),
            up(data.get('sector')),
            up(data.get('tipo_prop')),
            up(data.get('clasificacion')),
            up(data.get('descripcion')),
            to_int(data.get('precio')),
            to_float(data.get('m2t')),
            to_float(data.get('m2c')),
            data.get('maps'),
            data.get('link_drive'),
        ))

        conn.commit()


def guardar_prospecto_en_db(data):
    with conn.cursor() as cur:

        def up(v): return v.upper() if isinstance(v, str) else v
        status = up(data.get('status', 'ACTIVO'))
        cur.execute("""
        INSERT INTO prospectos (
            propietario, asesor, area, tipo_op, sector,
            tipo_prop, status, clasificacion, descripcion,
            precio, m2t, m2c, fecha, fecha_baja
        )
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,CURRENT_TIMESTAMP,
                CASE WHEN %s='BAJA' THEN CURRENT_TIMESTAMP ELSE NULL END)
        """, (
            up(data.get('propietario')),
            up(data.get('asesor')),
            up(data.get('area')),
            up(data.get('tipo_op')),
            up(data.get('sector')),
            up(data.get('tipo_prop')),
            status,
            up(data.get('clasificacion', 'I')),
            up(data.get('descripcion')),
            to_int(data.get('precio')),
            to_float(data.get('m2t')),
            to_float(data.get('m2c')),
            status,
        ))

        conn.commit()
# =========================================
# CALLBACK PAGINACION
# =========================================

async def callback_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    query = update.callback_query

    try:
        await query.answer()
    except Exception:
        pass  # puede expirar si el usuario presionó tarde; no interrumpir el flujo

    data = query.data

    print("\n🧠 CALLBACK:", data)

    # ═══════════════════════════════════════
    # PAGINACION PROPIEDADES
    # ═══════════════════════════════════════
    if data.startswith("pag_"):

        pagina = int(
            data.split("_")[1]
        )

        resultados = context.user_data.get(
            "propiedades_cache",
            []
        )

        await render_propiedades_db(
            query.message,
            context,
            resultados,
            pagina
        )

        return

    # ═══════════════════════════════════════
    # PAGINACION BUSQUEDA
    # ═══════════════════════════════════════
    if data.startswith("search_"):

        pagina = int(
            data.split("_")[1]
        )

        resultados = context.user_data.get(
            "search_results",
            []
        )

        await render_resultados_db(
            query.message,
            context,
            resultados,
            pagina
        )

        return

    # ═══════════════════════════════════════
    # PAGINACION PROSPECTOS
    # ═══════════════════════════════════════
    if data.startswith("prospect_pag_"):

        pagina = int(
            data.split("_")[2]
        )

        resultados = context.user_data.get(
            "prospectos_cache",
            []
        )

        await render_prospectos_db(
            query.message,
            context,
            resultados,
            pagina
        )

        return

    # ═══════════════════════════════════════
    # VER FOTOS
    # ═══════════════════════════════════════
    if data.startswith("fotos_"):

        idx = int(
            data.split("_")[1]
        )

        resultados = context.user_data.get(
            "propiedades_cache",
            []
        )

        if idx >= len(resultados):

            await query.message.reply_text(
                "❌ Propiedad no encontrada"
            )

            return

        datos = resultados[idx]

        await enviar_galeria(
            query.message,
            datos.get("link_drive")
        )

        return

    # ═══════════════════════════════════════
    # VER PDF
    # ═══════════════════════════════════════
    if data.startswith("pdf_"):

        idx = int(
            data.split("_")[1]
        )

        resultados = context.user_data.get(
            "propiedades_cache",
            []
        )

        if idx >= len(resultados):

            await query.message.reply_text(
                "❌ Propiedad no encontrada"
            )

            return

        datos = resultados[idx]

        await enviar_pdf_propiedad(
            query.message,
            context,
            datos.get("link_drive"),
            datos
        )

        return

    # ═══════════════════════════════════════
    # BUSCAR PROPIEDADES PARA PROSPECTO
    # ═══════════════════════════════════════
    if data.startswith("buscarprop_"):

        idx = int(
            data.split("_")[1]
        )

        prospectos = context.user_data.get(
            "prospectos_cache",
            []
        )

        if idx >= len(prospectos):

            await query.message.reply_text(
                "❌ Prospecto no encontrado"
            )

            return

        prospecto = prospectos[idx]

        resultados = buscar_propiedades_para_prospecto(
            prospecto
        )

        if not resultados:

            await query.message.reply_text(
                "❌ No encontré propiedades compatibles"
            )

            return

        context.user_data[
            "search_results"
        ] = resultados

        await query.message.reply_text(
            f"🏠 Encontré {len(resultados)} propiedades"
        )

        await render_resultados_db(
            query.message,
            context,
            resultados,
            pagina=0
        )

        return

    # ═══════════════════════════════════════
    # EDITAR PROSPECTO
    # ═══════════════════════════════════════
    if data.startswith("editarpros_"):

        idx = int(
            data.split("_")[1]
        )

        prospectos = context.user_data.get(
            "prospectos_cache",
            []
        )

        if idx >= len(prospectos):

            await query.message.reply_text(
                "❌ Prospecto no encontrado"
            )

            return

        prospecto = prospectos[idx]

        # =====================================
        # MODO EDICION
        # =====================================
        context.user_data[
            "editando_prospecto"
        ] = True

        context.user_data[
            "prospecto_id"
        ] = prospecto["id"]

        # =====================================
        # CARGAR DATOS
        # =====================================
        for k, v in prospecto.items():

            context.user_data[k] = v

        # =====================================
        # INICIAR FLUJO
        # =====================================
        context.user_data[
            "estado"
        ] = "prospecto_propietario"

        await query.message.reply_text(
            "✏️ EDITANDO PROSPECTO\n\n"
            f"ACTUAL:\n"
            f"{prospecto.get('propietario','')}\n\n"
            "🧲 NUEVO NOMBRE"
        )

        return

    # ═══════════════════════════════════════
    # CONFIRMAR BAJA
    # ═══════════════════════════════════════
    if data.startswith("confirmarbaja_"):

        prop_id = int(
            data.split("_")[1]
        )

        keyboard = [[

            InlineKeyboardButton(
                "✅ SI",
                callback_data=f"baja_{prop_id}"
            ),

            InlineKeyboardButton(
                "❌ NO",
                callback_data="cancelarbaja"
            )

        ]]

        await query.message.reply_text(
            "⚠️ ¿DAR DE BAJA PROPIEDAD?",
            reply_markup=InlineKeyboardMarkup(
                keyboard
            )
        )

        return

    # ═══════════════════════════════════════
    # SOLICITAR BAJA (usuario confirmó, avisa a admins)
    # ═══════════════════════════════════════
    if data.startswith("baja_"):

        prop_id     = int(data.split("_")[1])
        solicitante = query.from_user.id

        # Obtener info de la propiedad
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, asesor, tipo_prop, tipo_op, sector, precio FROM propiedades WHERE id = %s",
                (prop_id,)
            )
            prop = cur.fetchone()

        if not prop:
            await query.message.reply_text("❌ Propiedad no encontrada")
            return

        texto = (
            "🔔 SOLICITUD DE BAJA\n\n"
            f"🏠 ID: {prop[0]}\n"
            f"👤 Asesor: {prop[1]}\n"
            f"🏷️ Tipo: {prop[2]} | {prop[3]}\n"
            f"📍 Sector: {prop[4]}\n"
            f"💰 Precio: ${prop[5]:,.0f}\n\n"
            f"Solicitado por: {query.from_user.full_name}"
        )

        keyboard = [[
            InlineKeyboardButton("✅ APROBAR BAJA",  callback_data=f"aprobarbaja_{prop_id}_{solicitante}"),
            InlineKeyboardButton("❌ RECHAZAR",       callback_data=f"rechazarbaja_{prop_id}_{solicitante}"),
        ]]

        admins = [u for u in cargar_usuarios() if u["rol"] == "ADMIN"]
        for admin in admins:
            try:
                await context.bot.send_message(
                    chat_id=int(admin["id"]),
                    text=texto,
                    reply_markup=InlineKeyboardMarkup(keyboard)
                )
            except Exception as e:
                print("❌ ERROR NOTIFICANDO ADMIN BAJA:", e)

        await query.message.reply_text(
            "📨 SOLICITUD ENVIADA AL ADMINISTRADOR\n"
            "Te avisaremos cuando sea procesada."
        )

        return

    # ═══════════════════════════════════════
    # APROBAR BAJA (admin)
    # ═══════════════════════════════════════
    if data.startswith("aprobarbaja_"):

        partes       = data.split("_")
        prop_id      = int(partes[1])
        solicitante  = int(partes[2])
        admin_nombre = query.from_user.full_name

        dar_de_baja(prop_id)

        await query.message.reply_text(f"✅ BAJA APROBADA — propiedad {prop_id}")

        # Notificar al solicitante
        try:
            await context.bot.send_message(
                chat_id=solicitante,
                text=f"✅ TU SOLICITUD DE BAJA FUE APROBADA\nPropiedad ID: {prop_id}"
            )
        except Exception as e:
            print("❌ ERROR NOTIFICANDO SOLICITANTE:", e)

        # Notificar a los demás admins
        admins = [u for u in cargar_usuarios() if u["rol"] == "ADMIN" and int(u["id"]) != query.from_user.id]
        for admin in admins:
            try:
                await context.bot.send_message(
                    chat_id=int(admin["id"]),
                    text=(
                        f"✅ BAJA APROBADA\n\n"
                        f"🏠 Propiedad ID: {prop_id}\n"
                        f"👤 Aprobada por: {admin_nombre}"
                    )
                )
            except Exception as e:
                print("❌ ERROR NOTIFICANDO OTROS ADMINS:", e)

        return

    # ═══════════════════════════════════════
    # RECHAZAR BAJA (admin)
    # ═══════════════════════════════════════
    if data.startswith("rechazarbaja_"):

        partes       = data.split("_")
        prop_id      = int(partes[1])
        solicitante  = int(partes[2])
        admin_nombre = query.from_user.full_name

        await query.message.reply_text(f"❌ BAJA RECHAZADA — propiedad {prop_id}")

        # Notificar al solicitante
        try:
            await context.bot.send_message(
                chat_id=solicitante,
                text=f"❌ TU SOLICITUD DE BAJA FUE RECHAZADA\nPropiedad ID: {prop_id}"
            )
        except Exception as e:
            print("❌ ERROR NOTIFICANDO SOLICITANTE:", e)

        # Notificar a los demás admins
        admins = [u for u in cargar_usuarios() if u["rol"] == "ADMIN" and int(u["id"]) != query.from_user.id]
        for admin in admins:
            try:
                await context.bot.send_message(
                    chat_id=int(admin["id"]),
                    text=(
                        f"❌ BAJA RECHAZADA\n\n"
                        f"🏠 Propiedad ID: {prop_id}\n"
                        f"👤 Rechazada por: {admin_nombre}"
                    )
                )
            except Exception as e:
                print("❌ ERROR NOTIFICANDO OTROS ADMINS:", e)

        return

    # ═══════════════════════════════════════
    # CANCELAR BAJA
    # ═══════════════════════════════════════
    if data == "cancelarbaja":

        await query.message.reply_text("❌ CANCELADO")

        return

    # ═══════════════════════════════════════
    # APROBAR USUARIO
    # ═══════════════════════════════════════
    if data.startswith("aprobar_"):

        user_id = data.split("_")[1]

        nombre = buscar_nombre_pendiente(
            user_id
        )

        aprobar_usuario(
            user_id,
            nombre
        )

        await query.message.reply_text(
            f"✅ Usuario aprobado:\n{nombre}"
        )

        return

    # ═══════════════════════════════════════
    # RECHAZAR USUARIO
    # ═══════════════════════════════════════
    if data.startswith("rechazar_"):

        user_id = data.split("_")[1]

        eliminar_pendiente(
            user_id
        )

        await query.message.reply_text(
            "❌ Usuario rechazado"
        )

        return


def normalizar(texto: str) -> str:
    """Convierte a mayúsculas sin acentos."""
    if not texto:
        return ""
    texto = texto.strip().upper()
    return "".join(
        c for c in unicodedata.normalize("NFD", texto)
        if unicodedata.category(c) != "Mn"
    )


def formatear_precio(valor) -> str:
    try:
        valor = int(str(valor).replace(",", "").replace("$", ""))
        return f"${valor:,.0f}"
    except Exception:
        return str(valor)


def limpiar_nombre(texto: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "", texto.strip().replace(" ", "_"))[:30]


def es_link_maps_valido(texto: str) -> bool:
    if not texto:
        return False
    texto = texto.strip()
    return any(p in texto for p in ("google.com/maps", "maps.google.com", "goo.gl/maps"))


def extraer_folder_id(link: str) -> str | None:
    if not isinstance(link, str) or "folders/" not in link:
        return None
    try:
        return link.split("folders/")[1].split("?")[0]
    except Exception:
        return None
def buscar_subcarpeta(parent_id, nombre):

    results = drive_service.files().list(
        q=(
            f"'{parent_id}' in parents "
            f"and mimeType='application/vnd.google-apps.folder' "
            f"and name='{nombre}'"
        ),
        fields="files(id,name)"
    ).execute()

    files = results.get("files", [])

    if not files:
        return None

    return files[0]["id"]

def codigos_por_sector(sector: str) -> list:
    return [k for k, v in TIPOS.items() if v[1] == sector]

def _construir_texto_propiedad(datos: dict) -> str:
    clas      = datos.get("clasificacion", "")
    fecha     = datos.get("fecha")
    fecha_str = fecha.strftime("%d-%b-%y").lower() if fecha else "—"
    m2t       = datos.get("m2t", "") or "—"
    m2c       = datos.get("m2c", "") or "—"
    status    = datos.get("status", "") or "—"

    lineas = []
    if clas == "E":
        lineas.append(f"<b>🏢 EXTERNO — {datos.get('propietario','')}</b>")
    lineas += [
        f"🏠 <b>{str(datos.get('tipo_prop','')).upper()}</b>  {datos.get('tipo_op','')}  {datos.get('sector','')}",
        f"📍 {datos.get('area', '—')}",
        f"💰 <b>{formatear_precio(datos.get('precio',''))}</b>",
        f"📐 MT: {m2t}  |  MC: {m2c}  |  {status}",
        f"👤 {datos.get('asesor','—')}  |  ID: {datos.get('id','')}  |  🗓 {fecha_str}",
    ]
    if datos.get("descripcion"):
        lineas.append(f"\n{datos['descripcion']}")
    # maps y link_sir ya aparecen como botones en el inline keyboard, no en el texto
    return "\n".join(lineas)


def _construir_texto_prospecto(datos: dict) -> str:
    fecha     = datos.get("fecha")
    fecha_str = fecha.strftime("%d-%b-%y").lower() if fecha else "—"
    m2t       = datos.get("m2t", "") or "—"
    m2c       = datos.get("m2c", "") or "—"
    status    = datos.get("status", "ACTIVO") or "ACTIVO"
    lineas = [
        f"🧲 <b>{str(datos.get('tipo_prop','')).upper()}</b>  {datos.get('tipo_op','')}  {datos.get('sector','')}",
        f"💰 <b>{formatear_precio(datos.get('precio',''))}</b>",
        f"📐 MT: {m2t}  |  MC: {m2c}  |  {status}",
        f"👤 {datos.get('propietario','—')}",
        f"ID: {datos.get('id','')}  |  {datos.get('asesor','—')}  |  🗓 {fecha_str}",
    ]
    if datos.get("descripcion"):
        lineas.append(f"\n{datos['descripcion']}")
    return "\n".join(lineas)

def es_admin(user_id):
    print(user_id)
    with conn.cursor() as cur:

        cur.execute("""
            SELECT rol
            FROM usuarios
            WHERE usuario = %s
            LIMIT 1
        """, (str(user_id),))

        row = cur.fetchone()

    if not row:
        print("no admin")
        return False

    print("ADMIN")
    return row[0].upper() == "ADMIN"


# ═══════════════════════════════════════════════
# MENÚ
# ═══════════════════════════════════════════════

def webapp_generar_token(user_id: int, nombre_asesor: str) -> str:
    """Genera un token HMAC firmado para el formulario WebApp (válido 1 hora)."""
    payload = json.dumps({
        "uid":    user_id,
        "asesor": nombre_asesor,
        "exp":    int(time.time()) + 3600,
    }, separators=(",", ":"))
    payload_b64 = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    sig = hmac.new(WEBAPP_SECRET.encode(), payload_b64.encode(), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def menu(user) -> ReplyKeyboardMarkup:
    filas = [
        ["🔍 Buscar prospecto"],
    ]
    if ADMIN_URL:
        filas.append(["🌐 Alta propiedad", "🌐 Alta prospecto"])
    if es_admin(user):
        filas.append(["👥 Autorizar usuarios"])
    filas.append(["❌ Cancelar"])
    return ReplyKeyboardMarkup(filas, resize_keyboard=True)


# ═══════════════════════════════════════════════
# GOOGLE DRIVE
# ═══════════════════════════════════════════════

def crear_carpeta(nombre: str) -> str:
    meta = {"name": nombre, "mimeType": "application/vnd.google-apps.folder", "parents": [FOLDER_ID]}
    return drive_service.files().create(body=meta, fields="id").execute().get("id")


def crear_subcarpeta(nombre: str, parent_id: str) -> str:
    meta = {"name": nombre, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]}
    return drive_service.files().create(body=meta, fields="id").execute().get("id")


def subir_archivo(ruta: str, folder_id: str) -> None:
    meta  = {"name": os.path.basename(ruta), "parents": [folder_id]}
    media = MediaFileUpload(ruta, resumable=True)
    drive_service.files().create(body=meta, media_body=media).execute()


def subir_pdf_drive(path: str, folder_id: str) -> str | None:
    if not folder_id:
        print("❌ NO SE PUEDE SUBIR: folder_id None")
        return None
    try:
        meta  = {"name": os.path.basename(path), "parents": [folder_id]}
        media = MediaFileUpload(path, mimetype="application/pdf")
        return drive_service.files().create(body=meta, media_body=media, fields="id").execute().get("id")
    except Exception as e:
        print("❌ ERROR SUBIENDO PDF:", e)
        return None


def _descargar_archivo_drive(file_id: str, dest_path: str) -> None:
    """Descarga un archivo de Drive a disco."""
    request = drive_service.files().get_media(fileId=file_id)
    with open(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()


def buscar_pdf_en_drive(folder_id: str) -> str | None:
    if not folder_id:
        return None
    try:
        results = drive_service.files().list(
            q=f"'{folder_id}' in parents and name contains 'ficha_propiedad.pdf'",
            fields="files(id)",
        ).execute()
        files = results.get("files", [])
        return files[0]["id"] if files else None
    except Exception as e:
        print("❌ ERROR DRIVE:", e)
        return None


def descargar_fotos_drive(folder_id: str) -> list[str]:
    """Descarga fotos desde la subcarpeta MARCA del folder dado."""
    if not folder_id:
        return []
    try:
        # Las fotos con marca de agua están en MARCA, no en la raíz
        carpeta_fotos = buscar_subcarpeta(folder_id, "MARCA") or folder_id

        results = drive_service.files().list(
            q=f"'{carpeta_fotos}' in parents and mimeType contains 'image/'",
            fields="files(id, name)",
            orderBy="name",
        ).execute()

        rutas = []
        for i, f in enumerate(results.get("files", [])):
            path = build_temp_path(f"pdf_img_{i}", ".jpg")
            _descargar_archivo_drive(f["id"], path)
            if os.path.exists(path):
                rutas.append(path)
            else:
                print("❌ NO SE DESCARGÓ:", path)
        return rutas
    except Exception as e:
        print("❌ ERROR DESCARGANDO FOTOS:", e)
        return []


# ═══════════════════════════════════════════════
# GOOGLE SHEETS
# ═══════════════════════════════════════════════

def cargar_usuarios():
    with conn.cursor() as cur:

        cur.execute("SELECT id, nombre, rol, autorizado FROM usuarios")
        rows = cur.fetchall()

    return [
        {
            "id": r[0],
            "nombre": r[1],
            "rol": r[2],
            "autorizado": r[3]
        }
        for r in rows
    ]





def usuario_autorizado(user):
    with conn.cursor() as cur:
        cur.execute("SELECT autorizado FROM usuarios WHERE id=%s", (str(user.id),))
        r = cur.fetchone()
    return r and r[0] == True


def get_nombre_asesor(user_id):
    """Devuelve el nombre registrado en la tabla usuarios, o None si no existe."""
    with conn.cursor() as cur:
        cur.execute("SELECT nombre FROM usuarios WHERE id=%s", (str(user_id),))
        r = cur.fetchone()
    return r[0] if r else None


def aprobar_usuario(user_id, nombre):
    with conn.cursor() as cur:

        cur.execute("""
            INSERT INTO usuarios (id, nombre, rol, autorizado)
            VALUES (%s,%s,'USER',TRUE)
            ON CONFLICT (id)
            DO UPDATE SET autorizado = TRUE
        """, (user_id, nombre))

        cur.execute("DELETE FROM pendientes WHERE id=%s", (user_id,))
        conn.commit()

def obtener_pendientes():
    with conn.cursor() as cur:
        cur.execute("SELECT id, nombre, username FROM pendientes")
        return cur.fetchall()

def guardar_pendiente(user):
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO pendientes (id, nombre, username)
            VALUES (%s,%s,%s)
            ON CONFLICT (id) DO NOTHING
        """, (str(user.id), user.full_name, user.username or ""))
        conn.commit()

def eliminar_pendiente(user_id):
    with conn.cursor() as cur:
        cur.execute("DELETE FROM pendientes WHERE id=%s", (user_id,))
        conn.commit()

def buscar_nombre_pendiente(user_id: str) -> str:
    for row in obtener_pendientes():
        if row[0] == user_id:
            return row[1]
    return "Usuario"


def inicializar_admin(user):
    with conn.cursor() as cur:
    
        cur.execute("SELECT COUNT(*) FROM usuarios")
        count = cur.fetchone()[0]

    if count > 0:
        return False
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO usuarios (id, nombre, rol, autorizado)
            VALUES (%s,%s,'ADMIN',TRUE)
        """, (str(user.id), user.full_name))
        conn.commit()
    print("👑 ADMIN CREADO:", user.full_name)
    return True

def log_evento(context, user, accion: str) -> None:
    now = datetime.now()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO logs (fecha, hora, user_id, nombre, accion)
                VALUES (%s, %s, %s, %s, %s)
            """, (
                now.date(),
                now.time(),
                str(user.id),
                user.full_name,
                accion,
            ))
            conn.commit()

    except Exception as e:
        print("❌ Error log:", e)

# ═══════════════════════════════════════════════
# PROCESAMIENTO DE IMÁGENES
# ═══════════════════════════════════════════════

def procesar_imagen(path: str) -> None:
    """Añade marca de agua con logo a la imagen."""
    img = Image.open(path).convert("RGBA")
    img.thumbnail((1600, 1600))

    try:
        logo = Image.open(os.path.join(BASE_DIR, "logo.png")).convert("RGBA")
        ancho_logo = int(img.width * 1.25 * 1)
        ratio      = ancho_logo / logo.width
        logo       = logo.resize((ancho_logo, int(logo.height * ratio)))

        alpha = logo.split()[3].point(lambda p: p * 0.25)
        logo.putalpha(alpha)

        x = (img.width  - logo.width) // 2
        y = (img.height - logo.height) // 2
        img.paste(logo, (x, y), logo)
    except Exception as e:
        print("Error logo:", e)

    img.convert("RGB").save(path, quality=100, subsampling=0)


# ═══════════════════════════════════════════════
# GENERACIÓN DE PDF
# ═══════════════════════════════════════════════

def _dibujar_encabezado(canvas, doc) -> None:
    """Logo en el área de margen superior + línea roja separadora + pie de página."""
    from reportlab.lib.utils import ImageReader

    canvas.saveState()

    page_h = doc.topMargin + doc.height + doc.bottomMargin
    page_w = doc.leftMargin + doc.width + doc.rightMargin

    # ── Logo centrado verticalmente en el margen superior ──
    logo_path = os.path.join(BASE_DIR, "logocompleto.png")
    if os.path.exists(logo_path):
        try:
            logo        = ImageReader(logo_path)
            img_w, img_h = logo.getSize()
            max_w       = 170
            logo_h      = img_h * (max_w / img_w)
            logo_y      = (doc.bottomMargin + doc.height) + (doc.topMargin - logo_h) / 2
            canvas.drawImage(
                logo, doc.leftMargin, logo_y,
                width=max_w, height=logo_h,
                preserveAspectRatio=True, mask="auto",
            )
        except Exception as e:
            print("❌ ERROR LOGO PDF:", e)

    # ── Línea roja en el límite entre margen y contenido ──
    sep_y = doc.bottomMargin + doc.height + 3
    canvas.setStrokeColor(_REMAX_ROJO)
    canvas.setLineWidth(2)
    canvas.line(doc.leftMargin, sep_y, page_w - doc.rightMargin, sep_y)

    # ── Número de página centrado en el pie ──
    canvas.setFont("ArialNarrow", 8)
    canvas.setFillColor(colors.grey)
    canvas.drawCentredString(page_w / 2, doc.bottomMargin / 2,
                             f"Página {doc.page}")

    canvas.restoreState()


def _escalar_imagen(path: str, max_w: int, max_h: int):
    with Image.open(path) as img:
        w, h = img.size
    ratio = min(max_w / w, max_h / h)
    return w * ratio, h * ratio


def _filtrar_fotos_pdf(fotos: list[str]) -> list[str]:
    fotos_validas = []
    for path in fotos or []:
        if not path:
            continue
        path_abs = os.path.abspath(path)
        if not os.path.exists(path_abs):
            print("❌ FOTO NO EXISTE PARA PDF:", path_abs)
            continue
        try:
            with Image.open(path_abs) as img:
                img.verify()
            fotos_validas.append(path_abs)
        except Exception as e:
            print("❌ FOTO INVALIDA PARA PDF:", path_abs)
            print(e)
    return fotos_validas


def _crear_imagen_pdf(path: str, max_w: int, max_h: int) -> RLImage:
    nw, nh = _escalar_imagen(path, max_w, max_h)
    img = RLImage(path, width=nw, height=nh)
    img.hAlign = "CENTER"
    return img


def _estilo_tabla_datos(n_filas: int) -> TableStyle:
    cmds = [
        ("FONTNAME",      (0, 0), (-1, -1), "ArialNarrow"),
        ("FONTSIZE",      (0, 0), (-1, -1), 9),
        ("BACKGROUND",    (0, 0), (0, -1),  _REMAX_AZUL),
        ("TEXTCOLOR",     (0, 0), (0, -1),  colors.white),
        ("FONTNAME",      (0, 0), (0, -1),  "ArialNarrow-Bold"),
        ("GRID",          (0, 0), (-1, -1), 0.3, _GRIS_BORDE),
        ("LEFTPADDING",   (0, 0), (-1, -1), 8),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
        ("TOPPADDING",    (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
    ]
    for i in range(n_filas):
        bg = colors.white if i % 2 == 0 else _GRIS_CLARO
        cmds.append(("BACKGROUND", (1, i), (1, i), bg))
    return TableStyle(cmds)


def generar_pdf(data: dict, folder_id: str | None) -> str:
    archivo = build_temp_path("ficha", ".pdf")
    fotos   = _filtrar_fotos_pdf(data.get("fotos_locales", []))

    # ── Estilos de texto ─────────────────────────────
    s_titulo = ParagraphStyle(
        "PDFTitulo",
        fontName="ArialNarrow-Bold", fontSize=17,
        textColor=_REMAX_AZUL, leading=21, spaceAfter=2,
    )
    s_precio = ParagraphStyle(
        "PDFPrecio",
        fontName="ArialNarrow-Bold", fontSize=20,
        textColor=_REMAX_ROJO, leading=24, alignment=TA_RIGHT,
    )
    s_seccion = ParagraphStyle(
        "PDFSeccion",
        fontName="ArialNarrow-Bold", fontSize=10,
        textColor=_REMAX_AZUL, spaceBefore=10, spaceAfter=4,
    )
    s_desc = ParagraphStyle(
        "PDFDesc",
        fontName="ArialNarrow", fontSize=10,
        leading=14, textColor=colors.black,
    )
    s_galeria = ParagraphStyle(
        "PDFGaleria",
        fontName="ArialNarrow-Bold", fontSize=11,
        textColor=_REMAX_AZUL, spaceAfter=6,
    )

    titulo = f"{data.get('tipo_prop', '')} EN {data.get('tipo_op', '')}"
    precio = formatear_precio(data.get("precio", ""))

    # ── Fila título + precio ─────────────────────────
    fila_titulo = Table(
        [[Paragraph(f"<b>{titulo}</b>", s_titulo),
          Paragraph(f"<b>{precio}</b>",  s_precio)]],
        colWidths=["65%", "35%"],
    )
    fila_titulo.setStyle(TableStyle([
        ("VALIGN",        (0, 0), (-1, -1), "BOTTOM"),
        ("LEFTPADDING",   (0, 0), (-1, -1), 0),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 0),
        ("TOPPADDING",    (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    contenido = [
        fila_titulo,
        HRFlowable(width="100%", thickness=0.5, color=_REMAX_AZUL,
                   spaceBefore=4, spaceAfter=10),
    ]

    # ── Foto de portada ──────────────────────────────
    if fotos:
        try:
            contenido += [
                _crear_imagen_pdf(fotos[0], 480, 290),
                Spacer(1, 12),
            ]
        except Exception as e:
            print("❌ ERROR FOTO PORTADA PDF:", e)

    # ── Tabla de características ─────────────────────
    def _p_label(txt):
        return Paragraph(txt, ParagraphStyle(
            "lbl", fontName="ArialNarrow-Bold", fontSize=9,
            textColor=colors.white))

    def _p_val(txt):
        return Paragraph(str(txt) if txt else "—", ParagraphStyle(
            "val", fontName="ArialNarrow", fontSize=9,
            textColor=colors.black))

    filas = [
        [_p_label("ÁREA / ZONA"),       _p_val(data.get("area",      ""))],
        [_p_label("SECTOR"),            _p_val(data.get("sector",    ""))],
        [_p_label("TIPO DE PROPIEDAD"), _p_val(data.get("tipo_prop", ""))],
        [_p_label("OPERACIÓN"),         _p_val(data.get("tipo_op",   ""))],
        [_p_label("M² TERRENO"),        _p_val(data.get("m2t",       ""))],
        [_p_label("M² CONSTRUCCIÓN"),   _p_val(data.get("m2c",       ""))],
        [_p_label("ASESOR"),            _p_val(data.get("asesor",    ""))],
    ]
    if data.get("maps"):
        filas.append([_p_label("UBICACIÓN GPS"), _p_val(data["maps"])])

    tabla = Table(filas, colWidths=[148, 360])
    tabla.setStyle(_estilo_tabla_datos(len(filas)))

    contenido += [
        Paragraph("CARACTERÍSTICAS", s_seccion),
        KeepTogether(tabla),
        Spacer(1, 10),
    ]

    # ── Descripción ──────────────────────────────────
    if data.get("descripcion"):
        contenido += [
            Paragraph("DESCRIPCIÓN", s_seccion),
            HRFlowable(width="100%", thickness=0.5, color=_REMAX_AZUL,
                       spaceAfter=6),
            Paragraph(data.get("descripcion", ""), s_desc),
            Spacer(1, 8),
        ]

    # ── Galería (nueva página, 2 fotos por fila) ─────
    if len(fotos) > 1:
        contenido += [
            PageBreak(),
            Paragraph("GALERÍA DE FOTOS", s_galeria),
            HRFlowable(width="100%", thickness=1.5, color=_REMAX_ROJO,
                       spaceAfter=10),
        ]
        fila_imgs: list = []
        for f in fotos[1:]:
            try:
                fila_imgs.append(_crear_imagen_pdf(f, 235, 175))
            except Exception as e:
                print("❌ ERROR FOTO GALERIA PDF:", e)
                continue

            if len(fila_imgs) == 2:
                row = Table([fila_imgs], colWidths=[256, 256])
                row.setStyle(TableStyle([
                    ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING",   (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING",  (0, 0), (-1, -1), 3),
                    ("TOPPADDING",    (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]))
                contenido += [row, Spacer(1, 6)]
                fila_imgs = []

        if fila_imgs:
            fila_imgs.append(Spacer(1, 1))
            row = Table([fila_imgs], colWidths=[256, 256])
            row.setStyle(TableStyle([
                ("ALIGN",  (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING",   (0, 0), (-1, -1), 3),
                ("RIGHTPADDING",  (0, 0), (-1, -1), 3),
                ("TOPPADDING",    (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            contenido += [row, Spacer(1, 6)]

    # ── Construir documento ──────────────────────────
    doc = SimpleDocTemplate(
        archivo,
        pagesize=A4,
        leftMargin=_PDF_LEFT,
        rightMargin=_PDF_RIGHT,
        topMargin=_PDF_TOP,
        bottomMargin=_PDF_BOTTOM,
    )
    doc.build(
        contenido,
        onFirstPage=_dibujar_encabezado,
        onLaterPages=_dibujar_encabezado,
    )
    return archivo


# ═══════════════════════════════════════════════
# DRIVE — HELPERS DE CARPETA
# ═══════════════════════════════════════════════

def construir_nombre_carpeta(data: dict, user) -> str:
    partes = [
        data.get("propietario", ""), user.full_name,
        data.get("area", ""),        data.get("tipo_op", ""),
        data.get("sector", ""),      data.get("tipo_prop", ""),
    ]
    nombre = "_".join(limpiar_nombre(str(p)) for p in partes if p).upper()
    return nombre[:150]
# =========================================
# HELPER — descarga solo la primera foto de MARCA
# =========================================
def _primera_foto_marca(folder_id: str) -> str | None:
    try:
        carpeta = buscar_subcarpeta(folder_id, "MARCA") or folder_id
        results = drive_service.files().list(
            q=f"'{carpeta}' in parents and mimeType contains 'image/'",
            fields="files(id)",
            orderBy="name",
            pageSize=1,
        ).execute()
        files = results.get("files", [])
        if not files:
            return None
        path = build_temp_path("portada", ".jpg")
        _descargar_archivo_drive(files[0]["id"], path)
        if not os.path.exists(path):
            return None
        with Image.open(path) as img:
            img.thumbnail((640, 480))
            img.convert("RGB").save(path, "JPEG", quality=65)
        return path
    except Exception as e:
        print("❌ ERROR PORTADA LISTA:", e)
        return None


# =========================================
# HELPER — envía una tarjeta de propiedad
# =========================================
async def _enviar_tarjeta_propiedad(msg, datos, real_idx, user_id) -> None:
    texto = _construir_texto_propiedad(datos)

    fila_botones = []
    if datos.get("link_drive"):
        fila_botones.append(
            InlineKeyboardButton("📸 Fotos", callback_data=f"fotos_{real_idx}")
        )
    fila_botones.append(
        InlineKeyboardButton("📄 Ficha", callback_data=f"pdf_{real_idx}")
    )

    # Botones de enlace externo (SIR y Ubicación)
    fila_links = []
    if datos.get("link_sir"):
        fila_links.append(
            InlineKeyboardButton("🏠 SIR", url=datos["link_sir"])
        )
    if datos.get("maps"):
        fila_links.append(
            InlineKeyboardButton("📍 Ubicación", url=datos["maps"])
        )

    keyboard = [fila_botones]
    if fila_links:
        keyboard.append(fila_links)
    if es_admin(user_id):
        keyboard.append([
            InlineKeyboardButton("🗑️ Baja", callback_data=f"confirmarbaja_{datos['id']}")
        ])

    markup = InlineKeyboardMarkup(keyboard)

    # Intentar mostrar foto de portada
    foto_path = None
    folder_id = extraer_folder_id(datos.get("link_drive", ""))
    if folder_id:
        foto_path = _primera_foto_marca(folder_id)

    if foto_path:
        try:
            caption = texto[:1020] + ("…" if len(texto) > 1020 else "")
            with open(foto_path, "rb") as f:
                await msg.reply_photo(
                    f,
                    caption=caption,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
        except Exception:
            await msg.reply_text(texto, reply_markup=markup, parse_mode="HTML")
        finally:
            safe_remove(foto_path)
    else:
        await msg.reply_text(texto, reply_markup=markup, parse_mode="HTML")


# =========================================
# RENDER PROPIEDADES  (paginación pag_)
# =========================================
async def render_propiedades_db(msg, context, data, pagina=0):
    POR_PAGINA = 3
    inicio = pagina * POR_PAGINA
    fin    = inicio + POR_PAGINA

    context.user_data["propiedades_cache"] = data

    for pos, datos in enumerate(data[inicio:fin]):
        await _enviar_tarjeta_propiedad(msg, datos, inicio + pos, msg.chat.id)

    botones = []
    if pagina > 0:
        botones.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"pag_{pagina-1}"))
    if fin < len(data):
        botones.append(InlineKeyboardButton("➡️ Siguiente", callback_data=f"pag_{pagina+1}"))
    if botones:
        await msg.reply_text("📄 Navegación", reply_markup=InlineKeyboardMarkup([botones]))


# =========================================
# RENDER RESULTADOS BÚSQUEDA  (paginación search_)
# =========================================
async def render_resultados_db(msg, context, data, pagina=0):
    POR_PAGINA = 3
    inicio = pagina * POR_PAGINA
    fin    = inicio + POR_PAGINA

    context.user_data["propiedades_cache"] = data

    for pos, datos in enumerate(data[inicio:fin]):
        await _enviar_tarjeta_propiedad(msg, datos, inicio + pos, msg.chat.id)

    botones = []
    if pagina > 0:
        botones.append(InlineKeyboardButton("⬅️", callback_data=f"search_{pagina-1}"))
    if fin < len(data):
        botones.append(InlineKeyboardButton("➡️", callback_data=f"search_{pagina+1}"))
    if botones:
        await msg.reply_text("📄 Navegación", reply_markup=InlineKeyboardMarkup([botones]))


# ═══════════════════════════════════════════════
# TELEGRAM — RENDERIZADO
# ═══════════════════════════════════════════════


async def enviar_galeria(
    msg,
    link_drive: str
) -> None:

    try:

        folder_id = extraer_folder_id(
            link_drive
        )

        if not folder_id:

            await msg.reply_text(
                "❌ SIN FOTOS"
            )

            return

        # =====================================
        # CARPETA MARCA
        # =====================================
        folder_marca = buscar_subcarpeta(
            folder_id,
            "MARCA"
        )

        if not folder_marca:

            await msg.reply_text(
                "❌ No encontré carpeta MARCA"
            )

            return

        # =====================================
        # BUSCAR ARCHIVOS
        # =====================================
        results = drive_service.files().list(

            q=(
                f"'{folder_marca}' in parents "
                f"and mimeType contains 'image/'"
            ),

            fields="files(id,name)",

        ).execute()

        files = results.get(
            "files",
            []
        )

        if not files:

            await msg.reply_text(
                "📸 SIN FOTOS"
            )

            return

        rutas = []

        # =====================================
        # DESCARGAR
        # =====================================
        for i, f in enumerate(files):

            path = os.path.join(

                TEMP_DIR,

                f"temp_img_{i}_"
                f"{int(time.time()*1000)}.jpg"
            )

            try:

                _descargar_archivo_drive(
                    f["id"],
                    path
                )

                # =============================
                # VALIDAR EXISTE
                # =============================
                if os.path.exists(path):

                    rutas.append(path)

                else:

                    print(
                        "❌ NO EXISTE:"
                    )

                    print(path)

            except Exception as e:

                print(
                    "❌ ERROR DESCARGANDO:"
                )

                print(e)

        # =====================================
        # VALIDAR
        # =====================================
        if not rutas:

            await msg.reply_text(
                "❌ No se pudieron descargar fotos"
            )

            return

        # =====================================
        # CREAR MEDIA
        # =====================================
        media = []

        archivos = []

        for p in rutas:

            try:

                f = open(p, "rb")

                archivos.append(f)

                media.append(
                    InputMediaPhoto(f)
                )

            except Exception as e:

                print(
                    "❌ ERROR OPEN:"
                )

                print(p)

                print(e)

        if not media:

            await msg.reply_text(
                "❌ Error preparando fotos"
            )

            return

        

        # =====================================
        # ENVIAR EN BLOQUES DE 10
        # =====================================
        for i in range(0, len(media), 10):

            bloque = media[i:i + 10]

            await msg.reply_media_group(
                bloque,
                write_timeout=300,
                read_timeout=120,
            )



        # =====================================
        # CERRAR
        # =====================================
        for f in archivos:

            try:
                f.close()
            except:
                pass

        # =====================================
        # BORRAR TEMP
        # =====================================
        for p in rutas:

            try:

                if os.path.exists(p):

                    os.remove(p)

            except:
                pass

    except Exception as e:

        print(
            "❌ ERROR GALERIA:"
        )

        traceback.print_exc()

        await msg.reply_text(
            "❌ ERROR"
        )



async def enviar_pdf_propiedad(msg, context, link_drive: str, data: dict) -> None:
    folder_id = extraer_folder_id(link_drive)

    # Sin carpeta Drive → PDF sin fotos
    if not folder_id:
        data = {**data, "fotos_locales": []}
        pdf_path = generar_pdf(data, None)
        if not pdf_path or not os.path.exists(pdf_path):
            await msg.reply_text("❌ ERROR GENERANDO PDF")
            return
        with open(pdf_path, "rb") as f:
            await msg.reply_document(f, write_timeout=300, read_timeout=120)
        safe_remove(pdf_path)
        return

    # Siempre regenerar desde las fotos en Drive (evita PDF cacheado sin fotos)
    fotos_locales = descargar_fotos_drive(folder_id)
    data = {**data, "fotos_locales": fotos_locales}
    pdf_path = generar_pdf(data, folder_id)

    # Reemplazar PDF en Drive
    file_id_viejo = buscar_pdf_en_drive(folder_id)
    if file_id_viejo:
        try:
            drive_service.files().delete(fileId=file_id_viejo).execute()
        except Exception:
            pass
    subir_pdf_drive(pdf_path, folder_id)

    with open(pdf_path, "rb") as f:
        await msg.reply_document(f, write_timeout=300, read_timeout=120)

    for p in fotos_locales:
        safe_remove(p)
    safe_remove(pdf_path)


# ═══════════════════════════════════════════════
# TELEGRAM — NOTIFICACIONES
# ═══════════════════════════════════════════════

async def notificar_nueva_propiedad(
    context,
    data: dict,
    msg=None
) -> None:

    try:
        texto = "<b>🏡 NUEVA PROPIEDAD 🏡</b>\n\n" + _construir_texto_propiedad(data)

        fila_botones = []
        if data.get("link_drive"):
            fila_botones.append(InlineKeyboardButton("📸 Fotos", url=data["link_drive"]))
        fila_links = []
        if data.get("link_sir"):
            fila_links.append(InlineKeyboardButton("🏠 SIR", url=data["link_sir"]))
        if data.get("maps"):
            fila_links.append(InlineKeyboardButton("📍 Ubicación", url=data["maps"]))

        keyboard = []
        if fila_botones:
            keyboard.append(fila_botones)
        if fila_links:
            keyboard.append(fila_links)
        markup = InlineKeyboardMarkup(keyboard) if keyboard else None

        # Intentar enviar con foto de portada
        foto_path = None
        folder_id = extraer_folder_id(data.get("link_drive", ""))
        if folder_id:
            foto_path = _primera_foto_marca(folder_id)

        if foto_path:
            try:
                caption = texto[:1020] + ("…" if len(texto) > 1020 else "")
                with open(foto_path, "rb") as f:
                    await context.bot.send_photo(
                        chat_id=int(GROUP_ID),
                        photo=f,
                        caption=caption,
                        reply_markup=markup,
                        parse_mode="HTML",
                    )
            except Exception:
                await context.bot.send_message(
                    chat_id=int(GROUP_ID), text=texto,
                    reply_markup=markup, parse_mode="HTML"
                )
            finally:
                safe_remove(foto_path)
        else:
            await context.bot.send_message(
                chat_id=int(GROUP_ID), text=texto,
                reply_markup=markup, parse_mode="HTML"
            )

        print("✅ NOTIFICACION ENVIADA")

    except Exception as e:

        print("❌ ERROR NOTIFICANDO GRUPO:", e)
        traceback.print_exc()

        if msg:
            await msg.reply_text(
                f"⚠️ Propiedad guardada pero falló la notificación al grupo:\n{e}"
            )

async def notificar_admin_nuevo_usuario(context, user) -> None:
    texto = (
        "🚨 NUEVO USUARIO SOLICITA ACCESO\n\n"
        f"👤 {user.full_name}\n"
        f"🆔 {user.id}\n"
        f"📛 @{user.username or 'sin username'}"
    )
    admins = [u for u in cargar_usuarios() if u["rol"] == "ADMIN"]
    for admin in admins:
        try:
            await context.bot.send_message(chat_id=int(admin["id"]), text=texto)
        except Exception as e:
            print("❌ ERROR NOTIFICANDO ADMIN:", e)


# ═══════════════════════════════════════════════
# TELEGRAM — PROPIEDADES
# ═══════════════════════════════════════════════



async def ver_propiedades(msg, context, pagina: int = 0) -> None:
    with conn.cursor() as cur:
  
        cur.execute("""
            SELECT id,propietario, asesor, area, tipo_op, sector,
                tipo_prop, status, clasificacion, descripcion,
                precio, m2t, m2c, maps, link_drive, link_sir, search_vector
            FROM propiedades
            WHERE UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
            ORDER BY id DESC
        """)

        rows = cur.fetchall()

    if not rows:
        await msg.reply_text("❌ No hay propiedades")
        return

    # convertir a dict (igual que en buscador)
    data = []
    for r in rows:
        data.append({
            "id" : r[0],
            "propietario": r[1],
            "asesor": r[2],
            "area": r[3],
            "tipo_op": r[4],
            "sector": r[5],
            "tipo_prop": r[6],
            "status": r[7],
            "clasificacion": r[8],
            "descripcion": r[9],
            "precio": r[10],
            "m2t": r[11],
            "m2c": r[12],
            "maps": r[13],
            "link_drive": r[14],
            "link_sir": r[15],
        })

    await render_propiedades_db(msg, context, data, pagina)

async def render_prospectos_db(msg, context, data, pagina=0):

    por_pagina = 5
    inicio = pagina * por_pagina
    fin = inicio + por_pagina
    subset = data[inicio:fin]

    context.user_data["prospectos_cache"] = data

    for pos, datos in enumerate(subset):

        real_idx = inicio + pos

        texto = _construir_texto_prospecto(datos)

        keyboard = [[

            InlineKeyboardButton(
                "🏠 Buscar propiedad",
                callback_data=f"buscarprop_{real_idx}"
            ),

            InlineKeyboardButton(
                "✏️ Editar",
                callback_data=f"editarpros_{real_idx}"
            )

        ]]

        await msg.reply_text(
            texto,
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )

    botones = []

    if pagina > 0:
        botones.append(
            InlineKeyboardButton(
                "⬅️",
                callback_data=f"prospect_pag_{pagina-1}"
            )
        )

    if fin < len(data):
        botones.append(
            InlineKeyboardButton(
                "➡️",
                callback_data=f"prospect_pag_{pagina+1}"
            )
        )

    if botones:
        await msg.reply_text(
            "📄 Navegación prospectos:",
            reply_markup=InlineKeyboardMarkup([botones])
        )



async def ver_prospectos(msg, context, pagina: int = 0) -> None:
    with conn.cursor() as cur:

        cur.execute("""
            SELECT id, propietario, asesor, area, tipo_op, sector,
                tipo_prop, status, clasificacion, descripcion,
                precio, m2t, m2c
            FROM prospectos
            WHERE UPPER(COALESCE(status, 'ACTIVO')) <> 'BAJA'
            ORDER BY id DESC
        """)

        rows = cur.fetchall()

    if not rows:
        await msg.reply_text("❌ No hay prospectos")
        return

    data = []
    for r in rows:
        data.append({
            "id": r[0],
            "propietario": r[1],
            "asesor": r[2],
            "area": r[3],
            "tipo_op": r[4],
            "sector": r[5],
            "tipo_prop": r[6],
            "status": r[7],
            "clasificacion": r[8],
            "descripcion": r[9],
            "precio": r[10],
            "m2t": r[11],
            "m2c": r[12],
        })

    await render_prospectos_db(msg, context, data, pagina)



async def mostrar_resultados(msg, context, resultados: list, pagina: int = 0) -> None:
    await render_resultados_db(msg, context, resultados, pagina)


async def ver_pendientes(msg, context, user) -> None:
    if not es_admin(user):
        await msg.reply_text("🚫 Solo admins")
        return

    pendientes = obtener_pendientes()
    if not pendientes:
        await msg.reply_text("✅ No hay pendientes")
        return

    for row in pendientes:
        user_id  = row[0]
        nombre   = row[1]
        username = row[2] if len(row) > 2 else ""
        teclado  = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Aprobar",  callback_data=f"aprobar_{user_id}"),
            InlineKeyboardButton("❌ Rechazar", callback_data=f"rechazar_{user_id}"),
        ]])
        await msg.reply_text(f"👤 {nombre}\n🆔 {user_id}\n📛 @{username}", reply_markup=teclado)


# ═══════════════════════════════════════════════
# BUSCADOR
# ═══════════════════════════════════════════════


def _es_numero_busqueda(texto: str) -> bool:
    texto = texto.strip()
    if not texto:
        return False
    return texto.replace(".", "").replace(",", "").isdigit()


def _extraer_numero_prefijo(token: str, prefijos: tuple[str, ...]) -> str | None:
    token = token.strip().upper()

    for prefijo in prefijos:
        if token.startswith(prefijo):
            resto = token[len(prefijo):].strip()
            return resto or None

def _columnas_directas_para_termino(
    termino: str
) -> list[str]:

    termino_norm = normalizar(
        termino
    )

    columnas = []

    # =====================================
    # OPERACION
    # =====================================
    if termino_norm in {
        "VENTA",
        "V",
        "RENTA",
        "R"
    }:

        columnas.append(
            "tipo_op"
        )

    # =====================================
    # SECTOR
    # DESDE MAPA_SECTOR
    # =====================================
    if any(

        termino_norm ==
        normalizar(k)

        for k in MAPA_SECTOR.keys()

    ):

        columnas.append(
            "sector"
        )

    # =====================================
    # TIPO PROPIEDAD
    # =====================================
    if any(

        termino_norm in
        normalizar(tipo)

        for tipo in TIPOS_PROP_DB

    ):

        columnas.append(
            "tipo_prop"
        )

    # =====================================
    # AREA
    # SOLO SI NO ES TIPO_PROP
    # =====================================
    if (
        "tipo_prop" not in columnas
        and
        any(

            termino_norm in
            normalizar(area)

            for area in AREAS_DB

        )
    ):

        columnas.append(
            "area"
        )

    # =====================================
    # ELIMINAR DUPLICADOS
    # =====================================
    columnas = list(
        dict.fromkeys(columnas)
    )

    return columnas




def _agregar_directo_si_aplica(tokens: list[str], inicio: int) -> tuple[dict | None, int]:
    max_tokens = min(4, len(tokens) - inicio)

    for cantidad in range(max_tokens, 0, -1):
        termino = " ".join(tokens[inicio:inicio + cantidad]).strip()
        columnas = _columnas_directas_para_termino(termino)

        if columnas:
            return {
                "term": termino,
                "columns": columnas,
            }, cantidad

    return None, 0


def _extraer_filtros(query: str):

    global TIPOS_PROP_DB
    global AREAS_DB

    query = normalizar(query)
    palabras_raw = query.split()

    filtro_clas = "I"
    mt = None
    mc = None
    precio = None
    sector = None
    prop_id = None

    palabras = []
    directos = []

    i = 0

    while i < len(palabras_raw):

        p = palabras_raw[i].upper().strip()

        if p in {"E", "EXTERNA"}:
            filtro_clas = "E"
            i += 1
            continue

        if p in {"I", "INTERNA"}:
            filtro_clas = "I"
            i += 1
            continue

        if p.startswith("ID"):
            numero = p.replace("ID", "").strip()

            if not numero and i + 1 < len(palabras_raw):
                siguiente = palabras_raw[i + 1].strip()
                if siguiente.isdigit():
                    numero = siguiente
                    i += 1

            if numero.isdigit():
                prop_id = int(numero)
                i += 1
                continue

        resto_mt = _extraer_numero_prefijo(p, ("M2T", "MT"))
        if p in {"M2T", "MT"} or resto_mt is not None:
            valor_mt = resto_mt

            if valor_mt is None and i + 1 < len(palabras_raw):
                siguiente = palabras_raw[i + 1].strip()
                if _es_numero_busqueda(siguiente):
                    valor_mt = siguiente
                    i += 1

            if valor_mt and _es_numero_busqueda(valor_mt):
                mt = valor_mt.replace(",", "")

            i += 1
            continue

        resto_mc = _extraer_numero_prefijo(p, ("M2C", "MC"))
        if p in {"M2C", "MC"} or resto_mc is not None:
            valor_mc = resto_mc

            if valor_mc is None and i + 1 < len(palabras_raw):
                siguiente = palabras_raw[i + 1].strip()
                if _es_numero_busqueda(siguiente):
                    valor_mc = siguiente
                    i += 1

            if valor_mc and _es_numero_busqueda(valor_mc):
                mc = valor_mc.replace(",", "")

            i += 1
            continue

        if _es_numero_busqueda(p):
            try:
                num = int(float(p.replace(",", "")))

                if num >= 1000:
                    precio = num
                    i += 1
                    continue

                if i + 1 < len(palabras_raw):
                    palabras.append(f"{p} {palabras_raw[i + 1].upper()}")
                    i += 2
                    continue

            except Exception:
                pass

        directo, usados = _agregar_directo_si_aplica(palabras_raw, i)
        if directo:
            directos.append(directo)
            i += usados
            continue

        encontrado = False

        for s in MAPA_SECTOR.keys():
            if p in normalizar(s).split():
                sector = s
                encontrado = True
                break

        if encontrado:
            i += 1
            continue

        palabras.append(p)
        i += 1

    # Búsqueda por ID exacto: ignorar clasificación
    if prop_id is not None:
        filtro_clas = "ALL"

    return {
        "clasificacion": filtro_clas,
        "palabras": palabras,
        "directos": directos,
        "mt": mt,
        "mc": mc,
        "precio": precio,
        "sector": sector,
        "id": prop_id
        }

def cargar_catalogos():

    global TIPOS_PROP_DB
    global AREAS_DB

    # =========================
    # TIPOS PROPIEDAD
    # =========================
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT UPPER(tipo_prop)
            FROM propiedades
            WHERE tipo_prop IS NOT NULL
        """)

        TIPOS_PROP_DB = {
            r[0].strip()
            for r in cur.fetchall()
            if r[0]
        }

    # =========================
    # AREAS
    # =========================
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT UPPER(area)
            FROM propiedades
            WHERE area IS NOT NULL
        """)

        AREAS_DB = {
            r[0].strip()
            for r in cur.fetchall()
            if r[0]
        }





def buscar_en_db(filtros):

    query = """
    SELECT
        id,
        propietario,
        asesor,
        area,
        tipo_op,
        sector,
        tipo_prop,
        status,
        clasificacion,
        descripcion,
        precio,
        m2t,
        m2c,
        maps,
        link_drive,
        link_sir,
        fecha
    FROM propiedades
    WHERE 1=1
    AND UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
    """

    params = []

    # =========================================
    # ID
    # =========================================
    if filtros.get("id"):

        query += """
        AND id = %s
        """

        params.append(
            filtros["id"]
        )

    # =========================================
    # CLASIFICACION
    # =========================================
    if filtros["clasificacion"] != "ALL":

        query += """
        AND UPPER(COALESCE(clasificacion, 'I')) = %s
        """

        params.append(
            filtros["clasificacion"]
        )

    # =========================================
    # TERMINOS DIRECTOS
    # =========================================
    for directo in filtros.get("directos", []):

        condiciones = []

        for columna in directo["columns"]:

            condiciones.append(
                f"unaccent(UPPER(COALESCE({columna}, ''))) LIKE unaccent(%s)"
            )

            params.append(
                f"%{normalizar(directo['term'])}%"
            )

        if condiciones:

            query += "\n        AND (" + " OR ".join(condiciones) + ")\n"

    # =========================================
    # SECTOR
    # =========================================
    if filtros["sector"]:

        query += """
        AND UPPER(sector) LIKE %s
        """

        params.append(
            f"%{normalizar(filtros['sector'])}%"
        )


    # =========================================
    # PRECIO ±30%
    # =========================================
    if filtros["precio"] is not None:

        query += """
        AND precio BETWEEN %s AND %s
        """

        params.extend([
            filtros["precio"] * 0.7,
            filtros["precio"] * 1.3
        ])

    # =========================================
    # MT ±20%
    # =========================================
    if filtros["mt"] is not None:

        query += """
        AND m2t BETWEEN %s AND %s
        """

        mt = float(filtros["mt"])

        params.extend([
            mt * 0.8,
            mt * 1.2
        ])

    # =========================================
    # MC ±20%
    # =========================================
    if filtros["mc"] is not None:

        query += """
        AND m2c BETWEEN %s AND %s
        """

        mc = float(filtros["mc"])

        params.extend([
            mc * 0.8,
            mc * 1.2
        ])

    # PALABRAS
    for p in filtros["palabras"]:

        # SI TIENE NUMEROS
        if any(c.isdigit() for c in p):

            query += """
            AND unaccent(UPPER(COALESCE(descripcion, '')))
            LIKE unaccent(%s)
            """

            params.append(
                f"%{normalizar(p)}%"
            )

        # FULL TEXT SEARCH REAL
        
        # FULL TEXT SEARCH REAL
        else:

            query += """
            AND (

                search_vector @@
                websearch_to_tsquery(
                    'spanish',
                    %s
                )

                OR

                unaccent(
                    UPPER(
                        COALESCE(descripcion,'')
                    )
                ) LIKE unaccent(%s)

                OR

                unaccent(
                    UPPER(
                        COALESCE(area,'')
                    )
                ) LIKE unaccent(%s)

            )
            """

            params.extend([
                p,
                f"%{normalizar(p)}%",
                f"%{normalizar(p)}%"
            ])

    # =========================================
    # DEBUG
    # =========================================
    print("\n🧠 SQL:")
    print(query)

    print("\n📦 PARAMS:")
    print(params)

    # =========================================
    # EXECUTE
    # =========================================
    with conn.cursor() as cur:
        cur.execute(query, params)

        rows = cur.fetchall()

    resultados = []

    for r in rows:

        resultados.append({

            "id": r[0],
            "propietario": r[1],
            "asesor": r[2],
            "area": r[3],
            "tipo_op": r[4],
            "sector": r[5],
            "tipo_prop": r[6],
            "status": r[7],
            "clasificacion": r[8],
            "descripcion": r[9],
            "precio": r[10],
            "m2t": r[11],
            "m2c": r[12],
            "maps": r[13],
            "link_drive": r[14],
            "link_sir": r[15],
            "fecha": r[16],

        })

    return resultados

# =========================================
# BUSCAR PROPIEDADES
# =========================================
async def buscar_propiedades(
    msg,
    context,
    query
):

    try:

        # =====================================
        # EXTRAER FILTROS
        # =====================================
        filtros = _extraer_filtros(query)

        print("\n🔎 FILTROS:")
        print(filtros)

        # =====================================
        # MENSAJES RANGOS
        # =====================================
        mensajes = []

        # PRECIO
        if filtros["precio"] is not None:

            minimo = int(filtros["precio"] * 0.7)
            maximo = int(filtros["precio"] * 1.3)

            mensajes.append(
                f"💰 Precio:\n"
                f"${minimo:,.0f} - ${maximo:,.0f}"
            )

        # MT
        if filtros["mt"] is not None:

            minimo = int(float(filtros["mt"]) * 0.8)
            maximo = int(float(filtros["mt"]) * 1.2)

            mensajes.append(
                f"📐 MT:\n"
                f"{minimo}m² - {maximo}m²"
            )

        # MC
        if filtros["mc"] is not None:

            minimo = int(float(filtros["mc"]) * 0.8)
            maximo = int(float(filtros["mc"]) * 1.2)

            mensajes.append(
                f"🏗️ MC:\n"
                f"{minimo}m² - {maximo}m²"
            )

        for directo in filtros.get("directos", []):

            mensajes.append(
                f"🔎 {directo['term']} -> {', '.join(directo['columns'])}"
            )

        for palabra in filtros["palabras"]:

            mensajes.append(
                f"📚 search_vector: {palabra}"
            )

        if mensajes:

            await msg.reply_text(
                "\n\n".join(mensajes)
            )

        # =====================================
        # BUSCAR
        # =====================================
        resultados = buscar_en_db(filtros)

        print(f"\n📦 RESULTADOS: {len(resultados)}")

        # =====================================
        # SIN RESULTADOS
        # =====================================
        if not resultados:

            await msg.reply_text(
                "❌ No encontré propiedades."
            )

            return

        # =====================================
        # CACHE
        # =====================================
        context.user_data[
            "propiedades_cache"
        ] = resultados
        context.user_data["search_results"] = resultados

        # =====================================
        # PAGINA ACTUAL
        # =====================================
        context.user_data[
            "pagina_actual"
        ] = 0

        # =====================================
        # RENDER
        # =====================================
        await render_propiedades_db(
            msg,
            context,
            resultados,
            pagina=0
        )

    except Exception as e:

        print("\n💥 ERROR buscar_propiedades")
        print(str(e))

        traceback.print_exc()

        await msg.reply_text(
            "❌ Error buscando propiedades."
        )


def dar_de_baja(prop_id):

    with conn.cursor() as cur:

        cur.execute("""
            UPDATE propiedades
            SET status = 'BAJA', fecha_baja = CURRENT_TIMESTAMP
            WHERE id = %s
        """, (prop_id,))

        conn.commit()

# ═══════════════════════════════════════════════
# BÚSQUEDA DE PROSPECTOS (reutilizable)
# ═══════════════════════════════════════════════

async def handle_buscar_prospectos(msg, context, query_busqueda: str) -> None:
    filtros = _extraer_filtros(query_busqueda)

    print("\n🔎 FILTROS PROSPECTOS:")
    print(filtros)

    query_sql = """
    SELECT
        id,
        propietario,
        asesor,
        area,
        tipo_op,
        sector,
        tipo_prop,
        status,
        clasificacion,
        descripcion,
        precio,
        m2t,
        m2c,
        fecha
    FROM prospectos
    WHERE 1=1
    AND UPPER(COALESCE(status,'ACTIVO')) <> 'BAJA'
    """

    params = []

    if filtros.get("id"):
        query_sql += " AND id = %s"
        params.append(filtros["id"])

    if filtros["clasificacion"] != "ALL":
        query_sql += " AND clasificacion = %s"
        params.append(filtros["clasificacion"])

    for directo in filtros.get("directos", []):
        condiciones = []
        for columna in directo["columns"]:
            condiciones.append(
                f"unaccent(UPPER(COALESCE({columna}, ''))) LIKE unaccent(%s)"
            )
            params.append(f"%{normalizar(directo['term'])}%")
        if condiciones:
            query_sql += "\n AND (" + " OR ".join(condiciones) + ")\n"

    if filtros["sector"]:
        query_sql += " AND UPPER(sector) LIKE %s"
        params.append(f"%{normalizar(filtros['sector'])}%")

    if filtros["precio"] is not None:
        query_sql += " AND precio BETWEEN %s AND %s"
        params.extend([filtros["precio"] * 0.7, filtros["precio"] * 1.3])

    if filtros["mt"] is not None:
        mt = float(filtros["mt"])
        query_sql += " AND m2t BETWEEN %s AND %s"
        params.extend([mt * 0.8, mt * 1.2])

    if filtros["mc"] is not None:
        mc = float(filtros["mc"])
        query_sql += " AND m2c BETWEEN %s AND %s"
        params.extend([mc * 0.8, mc * 1.2])

    for p in filtros["palabras"]:
        if any(c.isdigit() for c in p):
            query_sql += """
            AND unaccent(UPPER(COALESCE(descripcion,''))) LIKE unaccent(%s)
            """
            params.append(f"%{normalizar(p)}%")
        else:
            query_sql += """
            AND (
                search_vector @@ websearch_to_tsquery('spanish', %s)
                OR unaccent(UPPER(COALESCE(propietario,''))) LIKE unaccent(%s)
            )
            """
            params.extend([p, f"%{normalizar(p)}%"])

    query_sql += " ORDER BY id ASC"

    print("\n🧠 SQL PROSPECTOS:")
    print(query_sql)
    print("\n📦 PARAMS:")
    print(params)

    resumen = []
    if filtros.get("tipo_op"):
        resumen.append(f"💼 OPERACIÓN: {filtros['tipo_op']}")
    if filtros.get("sector"):
        resumen.append(f"🏭 SECTOR: {filtros['sector']}")
    if filtros.get("tipo_prop"):
        resumen.append(f"🏠 TIPO: {filtros['tipo_prop']}")
    if filtros.get("precio") is not None:
        resumen.append(
            f"💰 PRECIO: ${filtros['precio']*0.7:,.0f} - ${filtros['precio']*1.3:,.0f}"
        )
    if filtros.get("mt") is not None:
        resumen.append(f"📐 M2T: {filtros['mt']*0.8:.1f} - {filtros['mt']*1.2:.1f}")
    if filtros.get("mc") is not None:
        resumen.append(f"🏗️ M2C: {filtros['mc']*0.8:.1f} - {filtros['mc']*1.2:.1f}")
    if filtros["palabras"]:
        resumen.append("🔎 BÚSQUEDA: " + ", ".join(filtros["palabras"]))
    if filtros.get("directos"):
        txt = [f"{d['term']} → {','.join(d['columns'])}" for d in filtros["directos"]]
        resumen.append("🧠 COLUMNAS:\n" + "\n".join(txt))

    if resumen:
        await msg.reply_text("📋 FILTROS PROSPECTOS\n\n" + "\n\n".join(resumen))

    with conn.cursor() as cur:
        cur.execute(query_sql, params)
        rows = cur.fetchall()

    if not rows:
        await msg.reply_text("❌ No encontré prospectos")
        return

    data = [
        {
            "id": r[0], "propietario": r[1], "asesor": r[2],
            "area": r[3], "tipo_op": r[4], "sector": r[5],
            "tipo_prop": r[6], "status": r[7], "clasificacion": r[8],
            "descripcion": r[9], "precio": r[10], "m2t": r[11], "m2c": r[12],
            "fecha": r[13],
        }
        for r in rows
    ]

    await render_prospectos_db(msg, context, data, pagina=0)


# ═══════════════════════════════════════════════
# HANDLER PRINCIPAL
# ═══════════════════════════════════════════════

async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:

    ensure_conn()

    chat_type = update.effective_chat.type

    # ❌ ignorar grupos
    if chat_type in ["group", "supergroup"]:
        return

    msg  = update.message
    user = update.effective_user

    if not msg:
        return

    texto = normalizar(msg.text) if msg.text else ""

    log_evento(context, user, texto)

    estado = context.user_data.get("estado", "—")
    uname  = f"@{user.username}" if user.username else str(user.id)
    print(f"[{uname} | {user.full_name}] estado={estado} → '{texto[:60]}'")


    # ═══════════════════════════════════════
    # AUTO ADMIN
    # ═══════════════════════════════════════
    if inicializar_admin(user):

        context.user_data["auth"] = True

        await msg.reply_text(
            "👑 ERES ADMIN AUTOMÁTICAMENTE"
        )

        return

    # ═══════════════════════════════════════
    # CONTROL ACCESO
    # ═══════════════════════════════════════
    if "auth" not in context.user_data:

        if not usuario_autorizado(user):

            antes = obtener_pendientes()

            guardar_pendiente(user)

            if len(obtener_pendientes()) > len(antes):

                await notificar_admin_nuevo_usuario(
                    context,
                    user
                )

                await msg.reply_text(
                    "🚫 NO TIENES ACCESO AÚN\n"
                    "⏳ Solicitud enviada.\n"
                    "Un administrador te dará acceso pronto."
                )

            return

        context.user_data["auth"] = True

    # ═══════════════════════════════════════
    # CANCELAR
    # ═══════════════════════════════════════
    if texto in ("❌ CANCELAR", "/CANCELAR"):

        context.user_data.clear()

        context.user_data["auth"] = True

        await msg.reply_text(
            "❌ CANCELADO",
            reply_markup=menu(user.id)
        )

        return

    # ═══════════════════════════════════════
    # START
    # ═══════════════════════════════════════
    if texto == "/START":

        context.user_data.clear()

        context.user_data["auth"] = True

        from datetime import datetime as _dt, timezone as _tz
        _archivo    = os.path.basename(__file__)
        _deploy_ts  = _dt.now(_tz.utc).strftime("%Y-%m-%d %H:%M UTC")

        await msg.reply_text(
            f"🌐 BIENVENIDO A REMAX LAS PALMAS\n"
            f"{_archivo}  |  {_deploy_ts}"
        )

        await msg.reply_text(
            "🏠 MENÚ",
            reply_markup=menu(user.id)
        )



        return

    # ═══════════════════════════════════════
    # AUTORIZAR USUARIOS
    # ═══════════════════════════════════════
    if texto == "👥 AUTORIZAR USUARIOS":

        await ver_pendientes(
            msg,
            context,
            user.id
        )

        return

    # ═══════════════════════════════════════
    # BUSCAR PROSPECTO (botón menú)
    # ═══════════════════════════════════════
    if texto == "🔍 BUSCAR PROSPECTO":

        context.user_data["estado"] = "buscar_prospecto"

        await msg.reply_text(
            "🔍 Escribe tu búsqueda de prospecto\n\n"
            "Ejemplos:\n"
            "• VENTA RES CASA\n"
            "• RENTA COM 500000\n"
            "• Carlos"
        )

        return

    # ═══════════════════════════════════════
    # BUSCAR PROSPECTOS  /R <filtros>
    # ═══════════════════════════════════════
    if texto.startswith("/R ") or texto.startswith("/r "):

        await handle_buscar_prospectos(msg, context, msg.text[3:].strip())

        return




    # ═══════════════════════════════════════
    # ALTA RÁPIDA VÍA WEBAPP
    # ═══════════════════════════════════════
    if texto == "🌐 ALTA PROPIEDAD":

        if not ADMIN_URL:
            await msg.reply_text("⚠️ ADMIN_URL no configurada. Contacta al administrador.")
            return

        nombre = get_nombre_asesor(user.id) or user.full_name or "ASESOR"
        token  = webapp_generar_token(user.id, nombre.upper())
        url    = f"{ADMIN_URL}/webapp/nueva-propiedad?token={token}"

        await msg.reply_text(
            "🏠 ALTA DE PROPIEDAD\n\n"
            "Toca el botón para abrir el formulario.\n"
            "El enlace expira en 1 hora.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📋 Abrir formulario", web_app=WebAppInfo(url=url))
            ]])
        )
        return

    if texto == "🌐 ALTA PROSPECTO":

        if not ADMIN_URL:
            await msg.reply_text("⚠️ ADMIN_URL no configurada. Contacta al administrador.")
            return

        nombre = get_nombre_asesor(user.id) or user.full_name or "ASESOR"
        token  = webapp_generar_token(user.id, nombre.upper())
        url    = f"{ADMIN_URL}/webapp/nuevo-prospecto?token={token}"

        await msg.reply_text(
            "🧲 ALTA DE PROSPECTO\n\n"
            "Toca el botón para abrir el formulario.\n"
            "El enlace expira en 1 hora.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📋 Abrir formulario", web_app=WebAppInfo(url=url))
            ]])
        )
        return

    # ═══════════════════════════════════════
    # NUEVA PROPIEDAD
    # ═══════════════════════════════════════
    if texto == "➕ NUEVA PROPIEDAD":

        context.user_data.clear()

        context.user_data["auth"] = True

        context.user_data["estado"] = "clasificacion"

        await msg.reply_text(
            "🏷️ CLASIFICACIÓN\n\n"
            "I = INTERNA\n"
            "E = EXTERNA\n\n"
            "Default: I"
        )

        return

    if texto == "🧲 NUEVO PROSPECTO":

        context.user_data.clear()

        context.user_data["auth"] = True
        context.user_data["modo"] = "prospecto"
        context.user_data["estado"] = "prospecto_clasificacion"
        context.user_data["status"] = "ACTIVO"

        await msg.reply_text(
            "🧲 NUEVO PROSPECTO\n\n"
            "¿Es interno o externo?\n\n"
            "I = INTERNO\n"
            "E = EXTERNO"
        )

        return

    # ═══════════════════════════════════════
    # ESTADO ACTUAL
    # ═══════════════════════════════════════
    estado = context.user_data.get("estado")

    # ═══════════════════════════════════════
    # ESTADO: BUSCAR PROSPECTO
    # ═══════════════════════════════════════
    if estado == "buscar_prospecto":

        if msg.text:
            context.user_data.pop("estado", None)
            await handle_buscar_prospectos(msg, context, msg.text.strip())

        return

    if estado == "prospecto_clasificacion":

        val = normalizar(msg.text)

        mapa_clas = {
            "I": "I", "INTERNO": "I", "INTERNA": "I",
            "E": "E", "EXTERNO": "E", "EXTERNA": "E",
        }

        if val not in mapa_clas:
            await msg.reply_text(
                "❌ OPCIÓN INVÁLIDA\n\n"
                "I = INTERNO\n"
                "E = EXTERNO"
            )
            return

        context.user_data["clasificacion"] = mapa_clas[val]
        context.user_data["estado"] = "prospecto_propietario"

        await msg.reply_text("🧲 NOMBRE DEL PROSPECTO")

        return

    if estado == "prospecto_propietario":

        context.user_data["propietario"] = normalizar(
            msg.text
        )

        context.user_data["estado"] = "prospecto_area"

        await msg.reply_text(
            "📍 ÁREA/COLONIA/ZONA"
        )

        return

    if estado == "prospecto_area":

        area = normalizar(
            msg.text
        )

        # =====================================
        # NO = SIN FILTRO
        # =====================================
        if area in ["NO", "N", "-"]:
            area = ""

        context.user_data["area"] = area

        context.user_data["estado"] = "prospecto_tipo_op"

        actual = context.user_data.get(
            "tipo_op",
            ""
        )

        await msg.reply_text(
            "💼 TIPO OPERACIÓN\n\n"
            "V = VENTA\n"
            "R = RENTA\n\n"
            f"Actual: {actual}"
        )

        return



    if estado == "prospecto_tipo_op":

        val = normalizar(msg.text)

        mapa = {
            "V": "VENTA",
            "VENTA": "VENTA",
            "R": "RENTA",
            "RENTA": "RENTA"
        }

        if val not in mapa:

            await msg.reply_text(
                "❌ TIPO INVÁLIDO\n\n"
                "V = VENTA\n"
                "R = RENTA"
            )

            return

        context.user_data["tipo_op"] = mapa[val]
        context.user_data["estado"] = "prospecto_sector"

        await msg.reply_text(
            "🏙️ SECTOR\n\n"
            "RES = RESIDENCIAL\n"
            "COM = COMERCIAL\n"
            "IND = INDUSTRIAL\n"
            "AGR = AGROPECUARIO"
        )

        return

    if estado == "prospecto_sector":

        val = normalizar(msg.text)

        if val not in MAPA_SECTOR:

            await msg.reply_text(
                "❌ SECTOR INVÁLIDO"
            )

            return

        codigo_sector, descripcion_sector = MAPA_SECTOR[val]

        context.user_data["sector_codigo"] = codigo_sector
        context.user_data["sector"] = descripcion_sector
        context.user_data["estado"] = "prospecto_tipo_prop"

        opciones = "\n".join(
            f"{k} = {v[0]}"
            for k, v in sorted(TIPOS.items())
            if v[1] == descripcion_sector
        )

        await msg.reply_text(
            f"🏠 TIPO PROPIEDAD\n\n{opciones}"
        )

        return

    if estado == "prospecto_tipo_prop":

        codigo = normalizar(msg.text)

        sector_usuario = context.user_data.get("sector", "")

        if codigo not in TIPOS:

            codigos_validos = codigos_por_sector(
                sector_usuario
            )

            lista = "\n".join(
                f"{c} = {TIPOS[c][0]}"
                for c in codigos_validos
            )

            await msg.reply_text(
                f"❌ Código inválido\n\n{lista}"
            )

            return

        tipo, sector_correcto = TIPOS[codigo]

        if sector_usuario != sector_correcto:

            codigos_validos = codigos_por_sector(
                sector_usuario
            )

            lista = "\n".join(
                f"{c} = {TIPOS[c][0]}"
                for c in codigos_validos
            )

            await msg.reply_text(
                f"❌ Ese tipo no pertenece al sector\n\n{lista}"
            )

            return

        context.user_data["tipo_prop"] = tipo
        context.user_data["tipo_prop_codigo"] = codigo
        context.user_data["estado"] = "prospecto_precio"

        await msg.reply_text(
            "💰 PRECIO OBJETIVO"
        )

        return

    if estado == "prospecto_precio":

        ok, resultado = validar_numero(
            msg.text,
            permitir_decimal=False
        )

        if not ok:

            await msg.reply_text(
                f"{resultado}\n\nEjemplo:\n2500000"
            )

            return

        context.user_data["precio"] = resultado
        context.user_data["estado"] = "prospecto_m2t"

        await msg.reply_text(
            "📐 M2 TERRENO REQUERIDO"
        )

        return

    if estado == "prospecto_m2t":

        ok, resultado = validar_numero(
            msg.text,
            permitir_decimal=True
        )

        if not ok:

            await msg.reply_text(
                f"{resultado}\n\nEjemplo:\n300 o 300.5"
            )

            return

        context.user_data["m2t"] = resultado
        context.user_data["estado"] = "prospecto_m2c"

        await msg.reply_text(
            "🏗️ M2 CONSTRUCCIÓN REQUERIDO"
        )

        return

    if estado == "prospecto_m2c":

        ok, resultado = validar_numero(
            msg.text,
            permitir_decimal=True
        )

        if not ok:

            await msg.reply_text(
                f"{resultado}\n\nEjemplo:\n250 o 250.5"
            )

            return

        context.user_data["m2c"] = resultado
        context.user_data["estado"] = "prospecto_comentarios"

        await msg.reply_text(
            "📝 COMENTARIOS DEL PROSPECTO"
        )

        return

    
    # =====================================
    # COMENTARIOS
    # =====================================
    if estado == "prospecto_comentarios":

        context.user_data["comentarios"] = msg.text

        # =====================================
        # EDITAR
        # =====================================
        if context.user_data.get("editando_prospecto"):

            with conn.cursor() as cur:

                cur.execute("""
                    UPDATE prospectos
                    SET
                        propietario=%s,
                        area=%s,
                        tipo_op=%s,
                        sector=%s,
                        tipo_prop=%s,
                        precio=%s,
                        m2t=%s,
                        m2c=%s,
                        descripcion=%s
                    WHERE id=%s
                """, (
                    context.user_data.get("propietario"),
                    context.user_data.get("area"),
                    context.user_data.get("tipo_op"),
                    context.user_data.get("sector"),
                    context.user_data.get("tipo_prop"),
                    to_int(context.user_data.get("precio")),
                    to_float(context.user_data.get("m2t")),
                    to_float(context.user_data.get("m2c")),
                    context.user_data.get("comentarios"),
                    context.user_data.get("prospecto_id"),
                ))

                conn.commit()

            await msg.reply_text(
                "✅ PROSPECTO ACTUALIZADO",
                reply_markup=menu(user.id)
            )

        else:

            context.user_data["asesor"] = (
                get_nombre_asesor(user.id) or user.full_name
            )

            guardar_prospecto_en_db(
                context.user_data
            )

            await msg.reply_text(
            "✅ PROSPECTO GUARDADO",
                reply_markup=menu(user.id)
            )

            await notificar_nuevo_prospecto(
                context,
                context.user_data
)

        # =====================================
        # BUSCAR MATCH AUTOMATICO
        # =====================================
        resultados = buscar_propiedades_para_prospecto(
            context.user_data
        )

        if resultados:

            await msg.reply_text(
                f"🏠 Encontré {len(resultados)} propiedades compatibles"
            )

            context.user_data[
                "search_results"
            ] = resultados

            await render_resultados_db(
                msg,
                context,
                resultados,
                pagina=0
            )

        else:

            await msg.reply_text(
                "❌ No encontré propiedades compatibles"
            )




        context.user_data.clear()

        context.user_data["auth"] = True

        return
   





    # ═══════════════════════════════════════
    # CLASIFICACION
    # ═══════════════════════════════════════
    if estado == "clasificacion":

        val = normalizar(msg.text) if msg.text else ""

        val = val or "I"

        if val not in ("I", "E"):

            await msg.reply_text(
                "❌ USA:\n"
                "I = INTERNA\n"
                "E = EXTERNA"
            )

            return

        context.user_data["clasificacion"] = val

        if val == "E":

            context.user_data["estado"] = "agencia"

            await msg.reply_text(
                "🏢 AGENCIA INMOBILIARIA"
            )

        else:

            context.user_data["estado"] = "propietario"

            await msg.reply_text(
                "👤 PROPIETARIO"
            )

        return

    # ═══════════════════════════════════════
    # PROPIETARIO
    # ═══════════════════════════════════════
    if estado in ("agencia", "propietario"):

        context.user_data["propietario"] = normalizar(
            msg.text
        )

        context.user_data["estado"] = "area"

        await msg.reply_text(
            "📍 ÁREA/COLONIA/ZONA"
        )

        return

    # ═══════════════════════════════════════
    # AREA
    # ═══════════════════════════════════════
    if estado == "area":

        context.user_data["area"] = normalizar(
            msg.text
        )

        context.user_data["estado"] = "tipo_op"

        await msg.reply_text(
            "💼 TIPO OPERACIÓN\n\n"
            "V = VENTA\n"
            "R = RENTA"
        )

        return

    # ═══════════════════════════════════════
    # TIPO OPERACION
    # ═══════════════════════════════════════
    if estado == "tipo_op":

        val = normalizar(msg.text)

        mapa = {
            "V": "VENTA",
            "VENTA": "VENTA",
            "R": "RENTA",
            "RENTA": "RENTA"
        }

        if val not in mapa:

            await msg.reply_text(
                "❌ TIPO INVÁLIDO\n\n"
                "V = VENTA\n"
                "R = RENTA"
            )

            return

        context.user_data["tipo_op"] = mapa[val]

        context.user_data["estado"] = "sector"

        await msg.reply_text(
            "🏙️ SECTOR\n\n"
            "RES = RESIDENCIAL\n"
            "COM = COMERCIAL\n"
            "IND = INDUSTRIAL\n"
            "AGR = AGROPECUARIO"
        )

        return

    # ═══════════════════════════════════════
    # SECTOR
    # ═══════════════════════════════════════
    if estado == "sector":

        val = normalizar(msg.text)

        if val not in MAPA_SECTOR:

            await msg.reply_text(
                "❌ SECTOR INVÁLIDO"
            )

            return

        codigo_sector, descripcion_sector = (
            MAPA_SECTOR[val]
        )

        context.user_data["sector_codigo"] = codigo_sector

        context.user_data["sector"] = descripcion_sector

        context.user_data["estado"] = "tipo_prop"

        opciones = "\n".join(
            f"{k} = {v[0]}"
            for k, v in sorted(TIPOS.items())
            if v[1] == descripcion_sector
        )

        await msg.reply_text(
            f"🏠 TIPO PROPIEDAD\n\n{opciones}"
        )

        return

    # ═══════════════════════════════════════
    # TIPO PROPIEDAD
    # ═══════════════════════════════════════
    if estado == "tipo_prop":

        codigo = normalizar(msg.text)

        sector_usuario = context.user_data.get("sector", "")

        if codigo not in TIPOS:

            codigos_validos = codigos_por_sector(
                sector_usuario
            )

            lista = "\n".join(
                f"{c} = {TIPOS[c][0]}"
                for c in codigos_validos
            )

            await msg.reply_text(
                f"❌ Código inválido\n\n{lista}"
            )

            return

        tipo, sector_correcto = TIPOS[codigo]

        if sector_usuario != sector_correcto:

            codigos_validos = codigos_por_sector(
                sector_usuario
            )

            lista = "\n".join(
                f"{c} = {TIPOS[c][0]}"
                for c in codigos_validos
            )

            await msg.reply_text(
                f"❌ Ese tipo no pertenece al sector\n\n{lista}"
            )

            return

        context.user_data["tipo_prop"] = tipo

        context.user_data["tipo_prop_codigo"] = codigo

        context.user_data["estado"] = "comentarios"

        await msg.reply_text(
            "📝 DESCRIPCIÓN"
        )

        return

    # ═══════════════════════════════════════
    # COMENTARIOS
    # ═══════════════════════════════════════
    if estado == "comentarios":

        context.user_data["comentarios"] = normalizar(
            msg.text
        )
        context.user_data["descripcion"] = context.user_data["comentarios"]

        context.user_data["estado"] = "precio"

        await msg.reply_text(
            "💰 PRECIO"
        )

        return

    # ═══════════════════════════════════════
    # PRECIO
    # ═══════════════════════════════════════
    if estado == "precio":

        ok, resultado = validar_numero(
            msg.text,
            permitir_decimal=False
        )

        if not ok:

            await msg.reply_text(
                f"{resultado}\n\nEjemplo:\n2500000"
            )

            return

        context.user_data["precio"] = resultado

        context.user_data["estado"] = "m2t"

        await msg.reply_text(
            "📐 M2 TERRENO"
        )

        return

    # ═══════════════════════════════════════
    # M2T
    # ═══════════════════════════════════════
    if estado == "m2t":

        ok, resultado = validar_numero(
            msg.text,
            permitir_decimal=True
        )

        if not ok:

            await msg.reply_text(
                f"{resultado}\n\nEjemplo:\n300 o 300.5"
            )

            return

        context.user_data["m2t"] = resultado

        context.user_data["estado"] = "m2c"

        await msg.reply_text(
            "🏗️ M2 CONSTRUCCIÓN"
        )

        return

    # ═══════════════════════════════════════
    # M2C
    # ═══════════════════════════════════════
    if estado == "m2c":

        ok, resultado = validar_numero(
            msg.text,
            permitir_decimal=True
        )

        if not ok:

            await msg.reply_text(
                f"{resultado}\n\nEjemplo:\n250 o 250.5"
            )

            return

        context.user_data["m2c"] = resultado

        context.user_data["estado"] = "ubicacion"

        await msg.reply_text(
            "📍 UBICACIÓN GPS"
        )

        return

    # ═══════════════════════════════════════
    # UBICACION
    # ═══════════════════════════════════════
    if estado == "ubicacion":

        if msg.location:

            lat = msg.location.latitude
            lon = msg.location.longitude

            context.user_data["maps"] = (
                f"https://maps.google.com?q={lat},{lon}"
            )

        else:

            if not es_link_maps_valido(msg.text):

                await msg.reply_text(
                    "❌ UBICACIÓN INVÁLIDA"
                )

                return

            context.user_data["maps"] = msg.text.strip()

        context.user_data["estado"] = "foto_portada"
        context.user_data["fotos"] = []

        await msg.reply_text(
            "📸 ENVÍA FOTO DE PORTADA\n\n"
            "⚠️ Solo una imagen (será la principal del PDF)"
        )

        return




    # ═══════════════════════════════════════
    # FOTO PORTADA (una sola)
    # ═══════════════════════════════════════
    if estado == "foto_portada":

        if not msg.photo:
            await msg.reply_text(
                "⚠️ Envía UNA foto de portada (será la primera del PDF)"
            )
            return

        # Crear carpeta Drive al recibir la primera foto
        if not context.user_data.get("folder_id"):
            nombre = construir_nombre_carpeta(context.user_data, user)
            folder_id = crear_carpeta(nombre)
            context.user_data["folder_id"]       = folder_id
            context.user_data["link_drive"]       = f"https://drive.google.com/drive/folders/{folder_id}"
            context.user_data["folder_original"]  = crear_subcarpeta("ORIGINAL", folder_id)
            context.user_data["folder_marca"]     = crear_subcarpeta("MARCA",    folder_id)

        context.user_data["fotos"] = [msg]
        context.user_data["estado"] = "fotos"

        await msg.reply_text(
            "✅ Foto de portada guardada\n\n"
            "📸 Ahora envía las fotos adicionales\n"
            "Escribe FINALIZAR cuando termines"
        )

        return

    # ═══════════════════════════════════════
    # FOTOS
    # ═══════════════════════════════════════
    if estado == "fotos":

        if msg.photo:

            # =====================================
            # CREAR CARPETA SOLO UNA VEZ
            # =====================================
            if not context.user_data.get("folder_id"):

                nombre = construir_nombre_carpeta(
                    context.user_data,
                    user
                )

                folder_id = crear_carpeta(
                    nombre
                )

                # =====================================
                # GUARDAR LINK DRIVE
                # =====================================
                context.user_data["folder_id"] = folder_id

                context.user_data["link_drive"] = (
                    f"https://drive.google.com/drive/folders/{folder_id}"
                )

                # =====================================
                # SUBCARPETAS
                # =====================================
                context.user_data["folder_original"] = (
                    crear_subcarpeta(
                        "ORIGINAL",
                        folder_id
                    )
                )

                context.user_data["folder_marca"] = (
                    crear_subcarpeta(
                        "MARCA",
                        folder_id
                    )
                )

            context.user_data["fotos"].append(
                msg
            )

            await msg.reply_text(
                "✅ Foto agregada"
            )

            return

        # =====================================
        # FINALIZAR
        # =====================================
        if texto == "FINALIZAR":

            await msg.reply_text(
                "⏳ Grabando propiedad y generando ficha..."
            )

            fotos = context.user_data.get(
                "fotos",
                []
            )

            fotos_locales = []

            for i, mensaje in enumerate(fotos, 1):

                try:

                    photo = mensaje.photo[-1]

                    file = await context.bot.get_file(
                        photo.file_id
                    )

                    path_original = build_temp_path(f"foto_{user.id}_{i}_orig", ".jpg")
                    path_marca    = build_temp_path(f"foto_{user.id}_{i}_marca", ".jpg")

                    await file.download_to_drive(custom_path=path_original)

                    subir_archivo(
                        path_original,
                        context.user_data["folder_original"]
                    )

                    shutil.copy(path_original, path_marca)
                    procesar_imagen(path_marca)

                    subir_archivo(
                        path_marca,
                        context.user_data["folder_marca"]
                    )

                    fotos_locales.append(path_marca)

                except Exception as e:
                    print(f"❌ ERROR PROCESANDO FOTO {i}:", e)
                    traceback.print_exc()

                finally:
                    safe_remove(path_original)

            # =====================================
            # DATOS EXTRA
            # =====================================
            context.user_data["fotos_locales"] = (
                fotos_locales
            )

            context.user_data["asesor"] = (
                get_nombre_asesor(user.id) or user.full_name
            )

            # =====================================
            # GUARDAR DB
            # =====================================
            guardar_en_db(
                context.user_data
            )

            # =====================================
            # RECARGAR CATALOGOS
            # =====================================
            cargar_catalogos()

            folder_id = context.user_data.get(
                "folder_id"
            )

            # =====================================
            # GENERAR PDF
            # =====================================
            pdf_path = generar_pdf(
                context.user_data,
                folder_id
            )

            # =====================================
            # SUBIR PDF
            # =====================================
            subir_pdf_drive(
                pdf_path,
                folder_id
            )

            # =====================================
            # ENVIAR PDF
            # =====================================
            with open(pdf_path, "rb") as f:

                await msg.reply_document(
                    f,
                    filename="ficha_propiedad.pdf",
                    write_timeout=300,
                    read_timeout=120,
                )

            # =====================================
            # LIMPIEZA
            # =====================================
            for path in fotos_locales:
                safe_remove(path)

            safe_remove(pdf_path)

            await msg.reply_text(
                "✅ Propiedad guardada",
                reply_markup=menu(user.id)
            )

            # =====================================
            # NOTIFICAR (copia antes del clear)
            # =====================================
            datos_notif = dict(context.user_data)

            # =====================================
            # RESET
            # =====================================
            context.user_data.clear()

            await notificar_nueva_propiedad(
                context,
                datos_notif,
                msg
            )

            context.user_data["auth"] = True


            return

    # ═══════════════════════════════════════
    # BUSCADOR LIBRE
    # ═══════════════════════════════════════
    if msg.text and not estado:

        # ── Recuperación de flujo: "I"/"E" sin estado activo ──────────────
        # Puede ocurrir si el bot se reinició entre mensajes (Render free-tier)
        # y el usuario está respondiendo la pregunta de clasificación.
        if texto in ("I", "E", "INTERNA", "EXTERNA"):

            val = "I" if texto in ("I", "INTERNA") else "E"

            context.user_data["clasificacion"] = val

            if val == "E":
                context.user_data["estado"] = "agencia"
                await msg.reply_text("🏢 AGENCIA INMOBILIARIA")
            else:
                context.user_data["estado"] = "propietario"
                await msg.reply_text("👤 PROPIETARIO")

            return

        # ── Verificar que haya criterios reales antes de buscar ───────────
        # (evita mostrar TODAS las propiedades por un token de clasificación)
        _f = _extraer_filtros(texto)
        _tiene_criterio = bool(
            _f["palabras"] or
            _f["directos"] or
            _f["sector"] or
            _f["precio"] is not None or
            _f["mt"] is not None or
            _f["mc"] is not None or
            _f["id"] is not None
        )

        if _tiene_criterio:

            await buscar_propiedades(
                msg,
                context,
                texto
            )

        else:

            await msg.reply_text(
                "🏠 MENÚ",
                reply_markup=menu(user.id)
            )

# ═══════════════════════════════════════
# ARRANQUE BOT
# ═══════════════════════════════════════

if __name__ == "__main__":

    print("🚀 INICIANDO BOT...")

    # =====================================
    # CARGAR CATALOGOS
    # =====================================
    cargar_catalogos()

    # =====================================
    # CREAR APP
    # =====================================
    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .read_timeout(60)
        .write_timeout(120)   # subir fotos/documentos pesados a Telegram
        .connect_timeout(30)
        .pool_timeout(30)
        .concurrent_updates(256)    # limita concurrencia; evita "query too old" en callbacks
        .build()
    )

    # =====================================
    # CALLBACKS INLINE BUTTONS
    # =====================================
    app.add_handler(
        CallbackQueryHandler(
            callback_handler
        )
    )

    # =====================================
    # MENSAJES
    # =====================================
    app.add_handler(
        MessageHandler(
            filters.ALL,
            handle
        )
    )

    from datetime import datetime as _dt, timezone as _tz
    _VERSION    = "42"
    _ARCHIVO    = "bot42.py"
    _DEPLOY_TS  = _dt.now(_tz.utc).strftime("%Y-%m-%d %H:%M UTC")
    print("=" * 50)
    print(f"  Archivo  : {_ARCHIVO}")
    print(f"  Versión  : v{_VERSION}")
    print(f"  Deploy   : {_DEPLOY_TS}")
    print("=" * 50)
    print("✅ BOT CORRIENDO")

    # =====================================
    # START POLLING
    # =====================================
    app.run_polling(
        drop_pending_updates=True
    )
