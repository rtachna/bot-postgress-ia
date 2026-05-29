"""
Limpia caracteres raros en la tabla propiedades.
Ejecutar localmente: python admin/clean_chars.py
"""
import os, sys, re
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
import psycopg2.extras

DATABASE_URL = os.getenv("DATABASE_PUBLIC_URL") or os.getenv("DATABASE_URL")
if not DATABASE_URL:
    sys.exit("Falta DATABASE_PUBLIC_URL en las variables de entorno")

REEMPLAZOS = [
    # Doble encoding (Ã + combinaciones)
    ("Ã\x81", "Á"), ("Ã\x89", "É"), ("Ã\x8d", "Í"), ("Ã\x93", "Ó"), ("Ã\x9a", "Ú"),
    ("Ã\x91", "Ñ"), ("Ã\xa1", "á"), ("Ã©",    "é"), ("Ã\xad", "í"), ("Ã³",    "ó"),
    ("Ãº",    "ú"), ("Ã±",    "ñ"), ("Ã\x9c", "Ü"), ("Ã¼",    "ü"),
    # Comillas y guiones tipograficos
    ("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'),
    ("–", "-"), ("—", "-"), ("…", "..."),
    # Caracteres de control y espacios raros
    ("\r\n", " "), ("\r", " "), ("\n", " "), ("\t", " "),
    ("\xa0", " "),
    ("​", ""),
    ("﻿", ""),
]

# Palabras corruptas -> correctas (vocabulario inmobiliario espanol)
PALABRAS = {
    # O -> N (artefacto de codificacion: N=0xD1 vs O=0xD3 en Windows-1252)
    "BAOOS":           "BANOS",
    "DISEOO":          "DISENO",
    "DISEOADO":        "DISENADO",
    "DISEOADA":        "DISENADA",
    "PEOASCO":         "PENASCO",
    "MAOANA":          "MANANA",
    "SEOOR":           "SENOR",
    "SEOORA":          "SENORA",
    "MONTAOA":         "MONTANA",
    "ALBAOL":          "ALBANIL",
    # ? -> vocal acentuada (perdida real; reemplazamos palabras conocidas)
    "CONSTRUCCI?N":    "CONSTRUCCION",
    "DISTRIBUCI?N":    "DISTRIBUCION",
    "HABITACI?N":      "HABITACION",
    "HABITACI?NES":    "HABITACIONES",
    "UBICACI?N":       "UBICACION",
    "CIRCULACI?N":     "CIRCULACION",
    "INSTALACI?N":     "INSTALACION",
    "AMPLIACI?N":      "AMPLIACION",
    "PLANTACI?N":      "PLANTACION",
    "RECEPCI?N":       "RECEPCION",
    "DESCRIPCI?N":     "DESCRIPCION",
    "INFORMACI?N":     "INFORMACION",
    "SOLUCI?N":        "SOLUCION",
    "TRANSACCI?N":     "TRANSACCION",
    "FRACCI?N":        "FRACCION",
    "REGULACI?N":      "REGULACION",
    "OPERACI?N":       "OPERACION",
    "COLOCACI?N":      "COLOCACION",
    "CONDICI?N":       "CONDICION",
    "CONDICI?NES":     "CONDICIONES",
    "OPCI?N":          "OPCION",
    "NEGOCIACI?N":     "NEGOCIACION",
    "COMUNICACI?N":    "COMUNICACION",
    "LAVANDER?A":      "LAVANDERIA",
    "COCINA INT?GRAL": "COCINA INTEGRAL",
    "RECMARAS":        "RECAMARAS",
    "RECAMARA":        "RECAMARA",
    "REC?MARAS":       "RECAMARAS",
    "REC?MARA":        "RECAMARA",
    "BA?O":            "BANO",
    "BA?OS":           "BANOS",
    "JARD?N":          "JARDIN",
    "SAL?N":           "SALON",
    "ESTACI?N":        "ESTACION",
    "M?XICO":          "MEXICO",
    "QUERUB?N":        "QUERUBIN",
}

# Correctas con tilde (sustituye el resultado del paso anterior)
TILDES = {
    "BANOS":        "BAÑOS",
    "DISENO":       "DISEÑO",
    "DISENADO":     "DISEÑADO",
    "DISENADA":     "DISEÑADA",
    "PENASCO":      "PEÑASCO",
    "MANANA":       "MAÑANA",
    "SENOR":        "SEÑOR",
    "SENORA":       "SEÑORA",
    "MONTANA":      "MONTAÑA",
    "ALBANIL":      "ALBAÑIL",
    "CONSTRUCCION": "CONSTRUCCIÓN",
    "DISTRIBUCION": "DISTRIBUCIÓN",
    "HABITACION":   "HABITACIÓN",
    "HABITACIONES": "HABITACIONES",
    "UBICACION":    "UBICACIÓN",
    "CIRCULACION":  "CIRCULACIÓN",
    "INSTALACION":  "INSTALACIÓN",
    "AMPLIACION":   "AMPLIACIÓN",
    "PLANTACION":   "PLANTACIÓN",
    "RECEPCION":    "RECEPCIÓN",
    "DESCRIPCION":  "DESCRIPCIÓN",
    "INFORMACION":  "INFORMACIÓN",
    "SOLUCION":     "SOLUCIÓN",
    "TRANSACCION":  "TRANSACCIÓN",
    "FRACCION":     "FRACCIÓN",
    "REGULACION":   "REGULACIÓN",
    "OPERACION":    "OPERACIÓN",
    "COLOCACION":   "COLOCACIÓN",
    "CONDICION":    "CONDICIÓN",
    "CONDICIONES":  "CONDICIONES",
    "OPCION":       "OPCIÓN",
    "NEGOCIACION":  "NEGOCIACIÓN",
    "COMUNICACION": "COMUNICACIÓN",
    "LAVANDERIA":   "LAVANDERÍA",
    "RECAMARAS":    "RECÁMARAS",
    "RECAMARA":     "RECÁMARA",
    "BANO":         "BAÑO",
    "JARDIN":       "JARDÍN",
    "SALON":        "SALÓN",
    "ESTACION":     "ESTACIÓN",
    "MEXICO":       "MÉXICO",
    "QUERUBIN":     "QUERUBÍN",
}

COLUMNAS = ["propietario", "asesor", "area", "tipo_op", "sector",
            "tipo_prop", "status", "clasificacion", "comentarios"]


def _reemplazar_palabras(texto, diccionario):
    texto_up = texto.upper()
    for corrupta, correcta in diccionario.items():
        idx = texto_up.find(corrupta)
        while idx != -1:
            texto    = texto[:idx] + correcta + texto[idx + len(corrupta):]
            texto_up = texto_up[:idx] + corrupta + texto_up[idx + len(corrupta):]
            idx = texto_up.find(corrupta, idx + len(correcta))
    return texto


def limpiar(texto):
    if not texto:
        return texto
    for original, reemplazo in REEMPLAZOS:
        texto = texto.replace(original, reemplazo)
    texto = _reemplazar_palabras(texto, PALABRAS)
    texto = _reemplazar_palabras(texto, TILDES)
    texto = re.sub(r" {2,}", " ", texto).strip()
    return texto


conn = psycopg2.connect(DATABASE_URL, sslmode="require",
                        cursor_factory=psycopg2.extras.RealDictCursor)

with conn.cursor() as cur:
    cur.execute("SELECT id, " + ", ".join(COLUMNAS) + " FROM propiedades ORDER BY id")
    filas = cur.fetchall()

cambios = []
for fila in filas:
    fila_id = fila["id"]
    updates = {}
    for col in COLUMNAS:
        original = fila[col]
        limpio   = limpiar(original) if isinstance(original, str) else original
        if limpio != original:
            updates[col] = (original, limpio)
    if updates:
        cambios.append((fila_id, updates))

if not cambios:
    print("No se encontraron caracteres raros. Nada que limpiar.")
    conn.close()
    sys.exit(0)

print(f"\nSe encontraron {len(cambios)} propiedades con caracteres raros:\n")
for prop_id, updates in cambios[:20]:
    print(f"  ID {prop_id}:")
    for col, (antes, despues) in updates.items():
        print(f"    {col}: {repr(antes)!s:50s} -> {repr(despues)}")

if len(cambios) > 20:
    print(f"  ... y {len(cambios) - 20} mas.")

print()
resp = input("Aplicar los cambios? (s/n): ").strip().lower()
if resp != "s":
    print("Cancelado.")
    conn.close()
    sys.exit(0)

with conn.cursor() as cur:
    for prop_id, updates in cambios:
        set_clause = ", ".join(f"{col} = %s" for col in updates)
        valores    = [despues for _, despues in updates.values()]
        valores.append(prop_id)
        cur.execute("UPDATE propiedades SET " + set_clause + " WHERE id = %s", valores)

conn.commit()
conn.close()
print(f"\n{len(cambios)} propiedades actualizadas.")
