"""
Script de bootstrap: asigna credenciales web a un usuario existente.
Ejecutar UNA VEZ localmente: python admin/setup_admin.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
import psycopg2.extras
from werkzeug.security import generate_password_hash

DATABASE_URL = os.getenv("DATABASE_PUBLIC_URL") or os.getenv("DATABASE_URL")
if not DATABASE_URL:
    sys.exit("❌  Falta DATABASE_PUBLIC_URL en las variables de entorno")

conn = psycopg2.connect(DATABASE_URL, sslmode="require",
                        cursor_factory=psycopg2.extras.RealDictCursor)

with conn.cursor() as cur:
    cur.execute("SELECT id, nombre, rol, web_usuario FROM usuarios ORDER BY nombre")
    usuarios = cur.fetchall()

print("\nUsuarios en la base de datos:")
for u in usuarios:
    print(f"  [{u['id']}]  {u['nombre']:<30}  rol={u['rol']:<8}  web={u['web_usuario'] or '—'}")

print()
user_id  = input("ID del usuario a asignar como ADMIN (copia y pega de arriba): ").strip()
web_user = input("Nombre de usuario web (ej: rtf): ").strip().lower()
password = input("Contraseña (mínimo 6 caracteres): ").strip()

if len(password) < 6:
    sys.exit("❌  Contraseña muy corta")

with conn.cursor() as cur:
    cur.execute("""
        UPDATE usuarios
        SET web_usuario=%s, web_contrasena=%s, rol='ADMIN', autorizado=TRUE
        WHERE id=%s
    """, (web_user, generate_password_hash(password), user_id))
    if cur.rowcount == 0:
        sys.exit("❌  No se encontró el usuario con ese ID")

conn.commit()
conn.close()
print(f"\n✅  Credenciales asignadas: usuario='{web_user}' con rol ADMIN")
