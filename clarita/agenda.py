"""Agenda de facturación: facturas que se repiten (alquileres, honorarios fijos…) con su fecha de vencimiento.

Cuando llega la fecha, Clarita PROPONE la factura; nunca la emite sola. Al aceptar, pasa por el mismo
camino de siempre (topes, aviso del Monotributo y, en producción, el código por mail).
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal

FRECUENCIAS = {
    "unica": ("Una sola vez", 0),
    "mensual": ("Todos los meses", 1),
    "bimestral": ("Cada 2 meses", 2),
    "trimestral": ("Cada 3 meses", 3),
    "semestral": ("Cada 6 meses", 6),
    "anual": ("Todos los años", 12),
}
AVISO_PROXIMAS_DIAS = 7
MAX_POSPONER_DIAS = 30


class AgendaError(ValueError):
    pass


def sumar_meses(base: date, meses: int, dia: int) -> date:
    """Mismo «día de vencimiento» unos meses después; si el mes no lo tiene (31 de febrero), el último día."""
    n = base.year * 12 + (base.month - 1) + meses
    a, m = divmod(n, 12)
    return date(a, m + 1, min(dia, calendar.monthrange(a, m + 1)[1]))


def siguiente(proxima: date, frecuencia: str, dia: int) -> date | None:
    meses = FRECUENCIAS[frecuencia][1]
    return sumar_meses(proxima, meses, dia) if meses else None


def vence_el(item) -> date:
    """Desde cuándo hay que avisar: la fecha de vencimiento, o más tarde si la pospusiste."""
    base = date.fromisoformat(item["proxima"])
    if item["posponida_hasta"]:
        return max(base, date.fromisoformat(item["posponida_hasta"]))
    return base


def validar(db, cliente_id, importe, frecuencia, proxima, detalle=None) -> dict:
    db.cliente(int(cliente_id))  # LookupError si no existe
    try:
        monto = Decimal(str(importe))
    except Exception as exc:
        raise AgendaError("El importe no es un número.") from exc
    if monto <= 0:
        raise AgendaError("El importe tiene que ser mayor a cero.")
    if frecuencia not in FRECUENCIAS:
        raise AgendaError("Elegí cada cuánto se repite.")
    try:
        fecha = date.fromisoformat(str(proxima))
    except ValueError as exc:
        raise AgendaError("Elegí la fecha del primer vencimiento.") from exc
    return {"cliente_id": int(cliente_id), "importe": monto, "frecuencia": frecuencia, "proxima": fecha,
            "detalle": (str(detalle).strip()[:200] or None) if detalle else None}


def avanzar(db, agenda_id: int, hoy: date, emitida: bool) -> None:
    """Pasa al siguiente período (al emitir o al omitir). Un solo período por vez: si estabas atrasado,
    el siguiente sigue vencido y te lo vuelve a proponer, así no se saltea nada en silencio."""
    item = db.agenda_item(agenda_id)
    dia = date.fromisoformat(item["proxima"]).day
    sig = siguiente(date.fromisoformat(item["proxima"]), item["frecuencia"], dia)
    campos = {"posponida_hasta": None}
    if emitida:
        campos["ultima"] = hoy.isoformat()
    if sig is None:
        campos["activa"] = 0  # «una sola vez»: ya cumplió
    else:
        campos["proxima"] = sig.isoformat()
    db.actualizar_agenda(agenda_id, **campos)


def posponer(db, agenda_id: int, hoy: date, dias: int) -> None:
    if not 1 <= dias <= MAX_POSPONER_DIAS:
        raise AgendaError(f"Se puede posponer entre 1 y {MAX_POSPONER_DIAS} días.")
    db.actualizar_agenda(agenda_id, posponida_hasta=(hoy + timedelta(days=dias)).isoformat())


def estado(item, hoy: date) -> str:
    if not item["activa"]:
        return "terminada"
    v = vence_el(item)
    if v <= hoy:
        return "vencida"
    return "proxima" if (v - hoy).days <= AVISO_PROXIMAS_DIAS else "futura"


def como_json(db, item, hoy: date) -> dict:
    cliente = db.cliente(item["cliente_id"])
    v = vence_el(item)
    return {
        "id": item["id"],
        "cliente_id": item["cliente_id"],
        "cliente": cliente.nombre,
        "importe": str(item["importe"]),
        "detalle": item["detalle"] or "",
        "punto_venta": item["punto_venta"],
        "frecuencia": item["frecuencia"],
        "frecuencia_texto": FRECUENCIAS[item["frecuencia"]][0],
        "proxima": item["proxima"],
        "avisar_desde": v.isoformat(),
        "dias": (v - hoy).days,  # negativo = ya venció
        "ultima": item["ultima"] or "",
        "estado": estado(item, hoy),
        "cliente_bloqueado": cliente.bloqueado,
    }


def listar(db, hoy: date) -> list[dict]:
    out = [como_json(db, i, hoy) for i in db.agenda()]
    return sorted(out, key=lambda x: (x["estado"] == "terminada", x["avisar_desde"]))


def texto_aviso(vencidas: list[dict]) -> str:
    lineas = ["Hoy te toca facturar:", ""]
    for v in vencidas:
        lineas.append(f"- {v['cliente']}: ${float(v['importe']):,.2f}" + (f" ({v['detalle']})" if v["detalle"] else ""))
    lineas += ["", "Abrí Clarita y tocá «Preparar factura». No se emite nada hasta que confirmes."]
    return "\n".join(lineas)
