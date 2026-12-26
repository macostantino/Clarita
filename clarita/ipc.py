"""IPC nacional (INDEC) y actualización de precios de la Agenda.

El índice sale de la serie oficial publicada en datos.gob.ar. Se guarda en la base para no pedirlo en cada visita
y para que un corte del servicio no frene nada.

Cómo se calcula: si el precio rige desde el mes M y se actualiza cada N meses, al llegar el mes M+N se acumula el IPC
de los meses que pasaron (M … M+N−1). El INDEC publica cada mes a mediados del siguiente, así que normalmente el último
todavía no está: en ese caso se corre la ventana y se toman los últimos N meses publicados. El aviso dice cuáles usó.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

import requests

from clarita import reloj

URL = "https://apis.datos.gob.ar/series/api/series/"
SERIE = "148.3_INIVELNAL_DICI_M_26"   # IPC nivel general nacional, base diciembre 2016, mensual
CLAVE = "ipc_indices"
HORAS_ENTRE_PEDIDOS = 12
MAX_ATRASO_MESES = 2                  # más que esto de datos faltantes ya no es la demora normal del INDEC


def mes(f: date | str) -> str:
    return str(f)[:7]


def sumar(m: str, n: int) -> str:
    total = int(m[:4]) * 12 + int(m[5:7]) - 1 + n
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def distancia(desde: str, hasta: str) -> int:
    return (int(hasta[:4]) - int(desde[:4])) * 12 + int(hasta[5:7]) - int(desde[5:7])


def descargar(sesion=requests) -> dict[str, str]:
    r = sesion.get(URL, params={"ids": SERIE, "limit": 120, "sort": "desc", "format": "json"}, timeout=8)
    r.raise_for_status()
    datos = {mes(f): str(v) for f, v in r.json()["data"] if v is not None and float(v) > 0}
    if not datos:
        raise ValueError("La serie del IPC llegó vacía.")
    return datos


def indices(db, ahora: datetime | None = None, bajar=None) -> dict[str, Decimal]:
    """Índice por mes («2026-09»). Refresca como mucho cada 12 horas; si falla, devuelve lo último que tenía."""
    ahora = ahora or reloj.ahora()
    try:
        guardado = json.loads(db.sistema_get(CLAVE) or "{}")
    except ValueError:
        guardado = {}
    pedido = guardado.get("pedido")
    if not pedido or ahora - datetime.fromisoformat(pedido) >= timedelta(hours=HORAS_ENTRE_PEDIDOS):
        try:
            guardado["datos"] = (bajar or descargar)()
        except Exception as exc:
            db.auditar("ipc_error", f"{type(exc).__name__}: {exc}"[:300])
        guardado["pedido"] = ahora.isoformat()
        db.sistema_set(CLAVE, json.dumps(guardado))
    return {m: Decimal(v) for m, v in guardado.get("datos", {}).items()}


def propuesta(importe, precio_desde: str, cada: int, hoy: date, serie: dict[str, Decimal]) -> dict | None:
    """El precio nuevo si ya toca (o falta una semana). None si todavía no toca.

    Devuelve {"error": …} si toca pero no hay IPC suficiente para calcularlo: nunca se inventa un número.
    """
    base = mes(precio_desde)
    toca = sumar(base, cada)
    if mes(hoy + timedelta(days=7)) < toca:
        return None
    objetivo = max(toca, mes(hoy))             # si se pasó la fecha, se acumula todo lo corrido desde el último precio
    n = distancia(base, objetivo)
    publicados = [m for m in serie if m < objetivo]
    fin = max(publicados, default="")
    inicio = sumar(fin, -n) if fin else ""     # índice anterior al primer mes de la ventana
    if not fin or distancia(fin, sumar(objetivo, -1)) > MAX_ATRASO_MESES or inicio not in serie:
        return {"error": "No tengo el IPC publicado para calcularlo.", "toca": toca}
    factor = serie[fin] / serie[inicio]
    actual = Decimal(str(importe))
    return {
        "toca": toca,
        "objetivo": objetivo,
        "desde_mes": sumar(inicio, 1),
        "hasta_mes": fin,
        "porcentaje": str(((factor - 1) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)),
        "actual": str(actual.quantize(Decimal("0.01"))),
        "nuevo": str((actual * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP).quantize(Decimal("0.01"))),
    }
