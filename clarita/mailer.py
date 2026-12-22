"""Envío de mails por la API de Resend (https://resend.com).

No se guarda ninguna contraseña de mail: se usa una clave de API que vive en la variable de entorno
RESEND_API_KEY (nunca en config.ini ni en el repo). Se revoca en un clic desde el panel de Resend.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

import requests

from clarita.config import Email

URL = "https://api.resend.com/emails"


class MailError(Exception):
    pass


def enviar(
    cfg: Email,
    destinatarios: list[str],
    asunto: str,
    cuerpo: str,
    adjunto: Path | None = None,
    sesion=None,
) -> None:
    destinatarios = [d for d in dict.fromkeys(destinatarios) if d]
    if not destinatarios:
        return
    clave = os.environ.get("RESEND_API_KEY", "").strip()
    if not clave:
        raise MailError("Falta la variable de entorno RESEND_API_KEY (la clave de API de Resend).")
    datos = {"from": cfg.remitente, "to": destinatarios, "subject": asunto, "text": cuerpo}
    if adjunto is not None:
        datos["attachments"] = [
            {"filename": adjunto.name, "content": base64.b64encode(adjunto.read_bytes()).decode("ascii")}
        ]
    resp = (sesion or requests).post(
        URL, json=datos, headers={"Authorization": f"Bearer {clave}"}, timeout=60
    )
    if resp.status_code >= 300:
        # El texto de Resend explica el motivo (dominio sin verificar, destinatario no permitido, etc.)
        raise MailError(f"Resend rechazó el mail ({resp.status_code}): {resp.text[:300]}")
