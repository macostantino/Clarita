"""Código de emergencia: apretar el pánico sin tener el teléfono.

Se genera una vez, desde Mi ficha, y se muestra una sola vez. Clarita guarda solo una huella (SHA-256 con sal), así que
ni con acceso a la base se puede leer el código. Con ese código, la página /emergencia ejecuta el mismo pánico del botón.

Solo sirve para CORTAR: no emite, no desbloquea ni deja entrar a la app. Si alguien lo encontrara, lo peor que puede hacer
es cortarte el servicio. Tiene 120 bits de azar, así que no se adivina; igual los intentos fallidos se limitan.
"""
from __future__ import annotations

import hashlib
import json
import secrets

from clarita import reloj

ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # sin 0, O, 1 ni I, para que no se confundan al copiarlo a mano
LARGO = 24                                       # 24 letras x 5 bits = 120 bits
CLAVE = "emergencia"


def _huella(sal: str, codigo: str) -> str:
    return hashlib.sha256((sal + codigo).encode()).hexdigest()


def formatear(codigo: str) -> str:
    return "-".join(codigo[i:i + 4] for i in range(0, len(codigo), 4))


def normalizar(texto: str) -> str:
    """Tolera minúsculas, espacios y guiones al escribirlo o pegarlo."""
    return "".join(c for c in str(texto).upper() if c in ALFABETO)


def generar(db) -> str:
    """Crea un código nuevo (el anterior deja de servir) y lo devuelve: es la única vez que se ve."""
    codigo = "".join(secrets.choice(ALFABETO) for _ in range(LARGO))
    sal = secrets.token_hex(16)
    db.sistema_set(CLAVE, json.dumps({"sal": sal, "h": _huella(sal, codigo), "creado": reloj.ahora().isoformat(timespec="seconds")}))
    db.auditar("emergencia_codigo", "código de emergencia generado")
    return formatear(codigo)


def estado(db) -> dict:
    crudo = db.sistema_get(CLAVE)
    if not crudo:
        return {"hay": False, "creado": None}
    return {"hay": True, "creado": json.loads(crudo).get("creado")}


def verificar(db, codigo: str) -> bool:
    crudo = db.sistema_get(CLAVE)
    if not crudo:
        return False
    d = json.loads(crudo)
    return secrets.compare_digest(_huella(d["sal"], normalizar(codigo)), d["h"])
