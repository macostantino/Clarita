"""Entiende frases como "facturale 50.000 a pedro" o "cuánto facturé en noviembre a acme".

Es determinístico (reglas), sin IA externa: no manda tus frases a ningún servicio, no cuesta nada y
no se lo puede engañar con texto malicioso. Es el intérprete de respaldo: Clarita lo usa cuando no hay IA
configurada (clarita.ia) o cuando la IA falla. Nunca emite nada: solo devuelve una Accion que después
pasa por pedidos.pedir() (código por mail) o por db.resumen() (solo lectura).
"""
from __future__ import annotations

from clarita import reloj

import re
import unicodedata
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
MULT = {"mil": 1_000, "k": 1_000, "lucas": 1_000, "luca": 1_000, "palo": 1_000_000, "palos": 1_000_000,
        "millon": 1_000_000, "millones": 1_000_000}
# El monto con todo lo que lo acompaña («por $ 50 mil pesos»), así la moneda no se confunde con el nombre del cliente.
_MONTO = re.compile(
    r"(?:\b(?:por|de)\s+)?"
    r"(?P<antes>(?:\$|\bars\b|\bu\$s|\bus\$|\busd\b)\s*\$?\s*)?"
    r"(?P<numero>\d[\d.,]*)"
    r"(?:\s*(?P<mult>mil|k|lucas?|palos?|millon(?:es)?)\b)?"
    r"(?:\s*(?:de\s+)?(?P<moneda>pesos?(?:\s+argentinos)?|mangos|ars|dolar(?:es)?|usd|u\$s)\b)?"
)
_DOLARES = ("u$s", "us$", "usd", "dolar")


@dataclass
class Accion:
    tipo: str  # "facturar" | "resumen"
    cliente: str | None = None
    monto: Decimal | None = None
    detalle: str | None = None
    desde: date | None = None
    hasta: date | None = None


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c)).strip()


def _alineado(texto: str) -> str:
    """Como _norm pero carácter por carácter: cada posición corresponde a la misma del texto original."""
    return "".join(unicodedata.normalize("NFKD", c.lower())[:1] or c for c in texto)


def _numero(texto: str, mult: str | None) -> Decimal:
    from clarita.facturador import parsear_monto

    s = texto.rstrip(".,")
    if mult:
        # "1,5 millones" / "50 mil": la coma o el punto son decimales
        valor = Decimal(s.replace(",", "."))
        return (valor * MULT[mult.rstrip("s") if mult.endswith("s") and mult not in MULT else mult]).quantize(Decimal("0.01"))
    return parsear_monto(s)


def _fecha(txt: str, hoy: date) -> date:
    p = re.split(r"[/-]", txt)
    d, m = int(p[0]), int(p[1])
    a = int(p[2]) if len(p) > 2 else hoy.year
    a += 2000 if a < 100 else 0
    return date(a, m, d)


def _periodo(t: str, hoy: date) -> tuple[date, date]:
    m = re.search(r"del?\s+(\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\s+al?\s+(\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)", t)
    if m:
        return _fecha(m.group(1), hoy), _fecha(m.group(2), hoy)
    if "hoy" in t.split():
        return hoy, hoy
    if "mes pasado" in t or "mes anterior" in t:
        fin = hoy.replace(day=1) - timedelta(days=1)
        return fin.replace(day=1), fin
    if "este ano" in t or "en el ano" in t:
        return date(hoy.year, 1, 1), hoy
    for nombre, n in MESES.items():
        if re.search(rf"\b{nombre}\b", t):
            a = hoy.year if n <= hoy.month else hoy.year - 1
            ya = re.search(rf"{nombre}\s+(?:de\s+)?(20\d\d)", t)
            a = int(ya.group(1)) if ya else a
            return date(a, n, 1), date(a, n, monthrange(a, n)[1])
    return hoy.replace(day=1), hoy  # por defecto: este mes


def interpretar(frase: str, hoy: date | None = None) -> Accion:
    hoy = hoy or reloj.hoy()
    t = _norm(frase)
    if not t:
        raise ValueError("Escribí qué querés hacer, por ejemplo: facturale 50.000 a pedro.")

    if re.search(r"\b(cuanto|resumen|total|facturado|factur(e|amos))\b", t) and not re.match(r"\s*(factur\w*le|facturame|emiti)", t):
        desde, hasta = _periodo(t, hoy)
        sin_fechas = re.sub(r"del?\s+\d{1,2}[/-]\d{1,2}\S*\s+al?\s+\d{1,2}[/-]\d{1,2}\S*", " ", t)
        c = re.search(r"\b(?:a|al|de|para|con)\s+(?!(?:el|la|los|las|este|esta|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre|hoy|\d)\b)([a-z][a-z .&'-]*?)(?=\s+(?:en|del?|este|esta|el|hoy|\d)\b|$)", sin_fechas)
        return Accion("resumen", cliente=c.group(1).strip() if c else None, desde=desde, hasta=hasta)

    if re.search(r"\b(factur\w*|emit\w*|hac\w* una factura)\b", t):
        orig = unicodedata.normalize("NFC", frase).strip()
        t = _alineado(orig)
        montos = list(_MONTO.finditer(t))
        if not montos:
            raise ValueError("No encontré el monto. Ejemplo: facturale 50.000 a pedro.")
        # si hay varios números («por 2 visitas 50.000 pesos»), manda el que dice la moneda o «mil», «lucas»…
        m = next((x for x in montos if x["antes"] or x["moneda"] or x["mult"]), montos[0])
        moneda = f"{m['antes'] or ''} {m['moneda'] or ''}"
        if any(d in moneda for d in _DOLARES):
            raise ValueError("Por ahora solo facturo en pesos. Decime el monto en pesos.")
        monto = _numero(m["numero"], m["mult"])
        if monto <= 0:
            raise ValueError("El monto tiene que ser mayor a cero.")
        # se saca el monto de la frase normalizada y de la original, para que no quede en el nombre ni en el detalle
        resto, orig = (re.sub(r"\s+por favor\b", "", x[: m.start()] + " " + x[m.end():], flags=re.IGNORECASE).strip()
                       for x in (t, orig))
        c = re.search(r"\b(?:a|al|para)\s+(.+?)(?:\s+(?:por|en concepto de|detalle:?)\s+(.+))?$", resto)   # «al flaco» = a + el
        if not c or not c.group(1).strip():
            raise ValueError("No encontré a quién facturarle. Ejemplo: facturale 50.000 a pedro.")
        detalle = None
        if c.group(2):
            # el detalle se toma de la frase original para conservar mayúsculas y acentos
            d = re.search(r"(?:\bpor|\ben concepto de|\bdetalle:?)\s+(.+)$", orig, re.IGNORECASE)
            detalle = " ".join((d.group(1) if d else c.group(2)).split())
        cliente = re.sub(r"(\s+(?:de|del|por|con|el|la|un|una))+$", "", " ".join(c.group(1).split()).strip(" ,.;:"))
        cliente = re.sub(r"^(?:el|la|los|las)\s+", "", cliente)   # «a la bruja» busca «bruja»
        return Accion("facturar", cliente=cliente, monto=monto, detalle=detalle)

    raise ValueError("No entendí. Probá: «facturale 50.000 a pedro» o «cuánto facturé en noviembre».")
