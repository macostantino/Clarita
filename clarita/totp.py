"""Códigos de un solo uso por tiempo (TOTP, RFC 6238): los que muestra Google Authenticator.

Sin dependencias nuevas: HMAC-SHA1, pasos de 30 segundos, 6 dígitos (lo que entienden todas las apps).
El secreto se guarda CIFRADO con una clave derivada de CLARITA_SECRETO: con la base sola no alcanza para generar códigos.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import secrets
import struct
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PASO = 30
DIGITOS = 6
VENTANA = 1  # tolera ±30 segundos de diferencia de reloj


def nuevo_secreto() -> str:
    """160 bits al azar, en base32 sin relleno (el formato que pide la app)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _clave(secreto_b32: str) -> bytes:
    s = secreto_b32.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def codigo(secreto_b32: str, paso: int) -> str:
    h = hmac.new(_clave(secreto_b32), struct.pack(">Q", paso), hashlib.sha1).digest()
    i = h[-1] & 0x0F
    n = (struct.unpack(">I", h[i:i + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITOS)
    return str(n).zfill(DIGITOS)


def paso_de(segundos: float) -> int:
    return int(segundos // PASO)


def verificar(secreto_b32: str, ingresado: str, segundos: float, ultimo_paso: int = -1) -> int | None:
    """Devuelve el paso que coincide, o None. Un paso ya usado no se acepta de nuevo (un código sirve una sola vez)."""
    ingresado = "".join(ch for ch in str(ingresado) if ch.isdigit())
    if len(ingresado) != DIGITOS:
        return None
    ahora = paso_de(segundos)
    hallado = None
    for p in range(ahora - VENTANA, ahora + VENTANA + 1):   # siempre recorre todos: tiempo parejo
        if hmac.compare_digest(codigo(secreto_b32, p), ingresado) and p > ultimo_paso:
            hallado = p
    return hallado


def ya_usado(secreto_b32: str, ingresado: str, segundos: float, ultimo_paso: int) -> bool:
    """El código es correcto pero ya se usó: no es un intento de adivinar, no corresponde contarlo como fallo."""
    ingresado = "".join(ch for ch in str(ingresado) if ch.isdigit())
    if len(ingresado) != DIGITOS:
        return False
    ahora = paso_de(segundos)
    return any(hmac.compare_digest(codigo(secreto_b32, p), ingresado) and p <= ultimo_paso
               for p in range(ahora - VENTANA, ahora + VENTANA + 1))


def uri(secreto_b32: str, cuenta: str, emisor: str = "Clarita") -> str:
    return (f"otpauth://totp/{quote(emisor)}:{quote(cuenta)}?secret={secreto_b32}"
            f"&issuer={quote(emisor)}&algorithm=SHA1&digits={DIGITOS}&period={PASO}")


def qr_data_url(texto: str) -> str:
    import qrcode

    img = qrcode.make(texto, box_size=6, border=2)
    b = io.BytesIO()
    img.save(b, format="PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


def _fernet(secreto_app: str) -> Fernet:
    if len(secreto_app) < 16:
        raise ValueError("Falta el secreto de la aplicación para cifrar.")
    k = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"clarita-totp-v1").derive(secreto_app.encode())
    return Fernet(base64.urlsafe_b64encode(k))


def cifrar(secreto_b32: str, secreto_app: str) -> str:
    return _fernet(secreto_app).encrypt(secreto_b32.encode()).decode()


def descifrar(cifrado: str, secreto_app: str) -> str | None:
    try:
        return _fernet(secreto_app).decrypt(cifrado.encode()).decode()
    except (InvalidToken, ValueError):
        return None
