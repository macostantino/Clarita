"""Botón de pánico: corta el acceso y el servicio de facturación lo más rápido posible.

Cada paso es independiente: si uno falla, los demás igual se hacen. El bloqueo local va primero
porque no puede fallar. Desbloquear NO se puede hacer desde la página: hace falta tocar la base y
reactivar la clave en Google a mano (así, alguien que entre a la app no puede deshacer el pánico).
"""
from __future__ import annotations

from datetime import datetime

from clarita import conector, mailer, reloj

PASOS_ARCA = [
    "Entrá a https://www.arca.gob.ar con tu clave fiscal.",
    "Administrador de Relaciones de Clave Fiscal → Adherente → buscá la relación del servicio "
    "«Facturación Electrónica» (wsfe) con tu computador fiscal «clarita» y dala de baja (Eliminar).",
    "Si usabas «Administración de Certificados Digitales», revocá el certificado del alias «clarita».",
    "Cambiá tu clave fiscal si sospechás que la conocen.",
]


def activar(cfg, db, kms=None, motivo: str = "botón de pánico", enviar=None) -> list[tuple[str, bool, str]]:
    """Ejecuta el pánico. Devuelve [(paso, ok, detalle)]."""
    resultados: list[tuple[str, bool, str]] = []

    def paso(nombre, fn):
        try:
            resultados.append((nombre, True, fn() or "hecho"))
        except Exception as exc:
            resultados.append((nombre, False, f"{type(exc).__name__}: {exc}"))

    paso("Bloquear la app (no se emite ni se pide nada)", lambda: db.bloquear(f"{motivo}, {reloj.ahora():%d/%m/%Y %H:%M}"))

    if kms is not None:
        paso("Apagar la clave en Google KMS", lambda: kms.deshabilitar())
    else:
        resultados.append(("Apagar la clave en Google KMS", False, "no hay clave de KMS configurada (modo archivo): hacé el paso de ARCA"))

    def borrar_tickets():
        n = 0
        for f in cfg.carpeta_datos.glob("ta_*.json"):
            f.unlink()
            n += 1
        n += db.borrar_sistema("ta:")  # versión publicada: los tickets viven en la base
        return f"{n} ticket(s) de ARCA borrados"

    paso("Borrar los tickets de acceso a ARCA guardados", borrar_tickets)

    def cortar_conector():
        return f"{conector.revocar(db)} permiso(s) borrados"

    if db.sistema_get("conector:ventana") or conector.estado(db)["conectado"]:
        paso("Cortar el conector con Claude", cortar_conector)

    def avisar():
        if not (cfg.email.habilitado and cfg.email.enviar_a):
            return "mail no configurado"
        (enviar or mailer.enviar)(
            cfg.email,
            [cfg.email.enviar_a],
            "Clarita: PÁNICO activado",
            f"Se activó el botón de pánico ({motivo}).\n\nQuedó bloqueada la app"
            + (" y apagada la clave de KMS" if kms is not None else "")
            + ".\n\nFalta lo que solo podés hacer vos en ARCA:\n- " + "\n- ".join(PASOS_ARCA),
        )
        return "mail enviado"

    paso("Avisarte por mail", avisar)
    try:
        db.auditar("panico", "; ".join(f"{n}: {'ok' if ok else 'FALLÓ'}" for n, ok, _ in resultados))
    except Exception:
        pass
    return resultados
