"""Envío del PDF por mail (SMTP, por ejemplo Gmail con contraseña de aplicación)."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from clarita.config import Email


def enviar(cfg: Email, destinatarios: list[str], asunto: str, cuerpo: str, adjunto: Path | None = None) -> None:
    destinatarios = [d for d in dict.fromkeys(destinatarios) if d]
    if not destinatarios:
        return
    msg = EmailMessage()
    msg["From"] = cfg.remitente
    msg["To"] = ", ".join(destinatarios)
    msg["Subject"] = asunto
    msg.set_content(cuerpo)
    if adjunto is not None:
        msg.add_attachment(adjunto.read_bytes(), maintype="application", subtype="pdf", filename=adjunto.name)
    contexto = ssl.create_default_context()
    if cfg.smtp_puerto == 465:
        with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_puerto, context=contexto, timeout=60) as s:
            s.login(cfg.usuario, cfg.contrasena)
            s.send_message(msg)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_puerto, timeout=60) as s:
            s.starttls(context=contexto)
            s.login(cfg.usuario, cfg.contrasena)
            s.send_message(msg)
