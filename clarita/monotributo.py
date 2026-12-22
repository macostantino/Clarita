"""Control de los topes del Monotributo: cuánto facturaste, contra el tope de tu categoría.

OJO: los topes de abajo salen de sitios secundarios, NO de ARCA (desde donde se desarrolló esto no se
pudo leer el sitio oficial). Son editables desde la página («Límites») y hay que confirmarlos en ARCA.
ARCA los actualiza dos veces por año.

Qué mide: tus facturas de los últimos 12 meses (los 11 meses anteriores más el actual) contra el tope
anual de tu categoría. No cubre los otros límites del régimen (alquileres, energía, precio unitario).
Las notas de crédito todavía no se restan porque Clarita no las emite.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

# Servicios: categorías A a H (I, J y K son solo para venta de cosas muebles).
VIGENTE_DESDE_DEFECTO = "2026-08-01"
TOPES_DEFECTO = {
    "A": "12009410.45",
    "B": "17595182.74",
    "C": "24670494.31",
    "D": "30628651.43",
    "E": "36028231.33",
    "F": "45151659.41",
    "G": "53995798.87",
    "H": "81924660.37",
}
VERDE_HASTA = 0.70
AMARILLO_HASTA = 0.90
CLAVE = "monotributo_escala"
MESES_ES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def color(p: float) -> str:
    return "verde" if p < VERDE_HASTA else ("amarillo" if p < AMARILLO_HASTA else "rojo")


def cargar_escala(db) -> dict:
    crudo = db.sistema_get(CLAVE)
    if crudo:
        d = json.loads(crudo)
        return {"vigente_desde": d["vigente_desde"], "topes": d["topes"], "editada": True}
    return {"vigente_desde": VIGENTE_DESDE_DEFECTO, "topes": dict(TOPES_DEFECTO), "editada": False}


def guardar_escala(db, vigente_desde: str, topes: dict) -> None:
    limpios = {}
    for cat, valor in topes.items():
        if cat not in TOPES_DEFECTO:
            raise ValueError(f"Categoría desconocida: {cat} (servicios: A a H).")
        v = Decimal(str(valor).replace(",", "."))
        if v <= 0:
            raise ValueError(f"El tope de la categoría {cat} tiene que ser mayor a cero.")
        limpios[cat] = str(v.quantize(Decimal("0.01")))
    letras = sorted(limpios)
    if letras != sorted(TOPES_DEFECTO):
        raise ValueError("Cargá los topes de las categorías A a H.")
    ordenados = [Decimal(limpios[c]) for c in letras]
    if ordenados != sorted(ordenados):
        raise ValueError("Los topes tienen que ir creciendo de la A a la H.")
    date.fromisoformat(vigente_desde)
    db.sistema_set(CLAVE, json.dumps({"vigente_desde": vigente_desde, "topes": limpios}))


def _meses(hoy: date, n: int = 12) -> list[tuple[int, int]]:
    out, a, m = [], hoy.year, hoy.month
    for _ in range(n):
        out.append((a, m))
        m -= 1
        if m == 0:
            a, m = a - 1, 12
    return out[::-1]


def situacion(escala: dict, categoria: str, facturas, hoy: date) -> dict:
    """`facturas`: iterable de (fecha ISO, importe) ya filtradas por ambiente y por los últimos 12 meses."""
    topes = {c: Decimal(v) for c, v in escala["topes"].items()}
    meses = _meses(hoy)
    totales = {mes: Decimal("0") for mes in meses}
    for fecha, importe in facturas:
        f = date.fromisoformat(str(fecha)[:10])
        if (f.year, f.month) in totales:
            totales[(f.year, f.month)] += Decimal(str(importe))
    total = sum(totales.values(), Decimal("0")).quantize(Decimal("0.01"))
    tope = topes.get(categoria)
    letras = sorted(topes)
    r: dict = {
        "categoria": categoria or "",
        "tope": str(tope) if tope else None,
        "vigente_desde": escala["vigente_desde"],
        "total_12m": str(total),
        "avisos": [],
    }
    pace = (tope / 12) if tope else None
    r["meses"] = [
        {
            "mes": f"{a}-{m:02d}",
            "etiqueta": f"{MESES_ES[m - 1]} {str(a)[2:]}",
            "total": str(totales[(a, m)].quantize(Decimal("0.01"))),
            "porcentaje": round(float(totales[(a, m)] / pace), 4) if pace else None,
            "color": color(float(totales[(a, m)] / pace)) if pace else "gris",
        }
        for a, m in meses
    ]
    if not tope:
        r.update(porcentaje=None, color="gris", sugerida=None)
        r["avisos"].append({"nivel": "amarillo", "texto": "Elegí tu categoría en «Mi ficha» para ver cuánto te queda."})
        return r
    p = float(total / tope)
    r["porcentaje"], r["color"] = round(p, 4), color(p)
    r["restante"] = str((tope - total).quantize(Decimal("0.01")))
    sugerida = next((c for c in letras if topes[c] >= total), None)
    r["sugerida"] = sugerida
    maximo = topes[letras[-1]]
    if total > maximo:
        r["avisos"].append({"nivel": "rojo", "texto": (
            f"Superaste el tope máximo de servicios (categoría {letras[-1]}). Podrías quedar excluido del "
            "Monotributo: consultalo ya con tu contador.")})
    elif total > tope:
        r["avisos"].append({"nivel": "rojo", "texto": (
            f"Superaste el tope de tu categoría {categoria}. Te corresponde recategorizarte a la {sugerida} "
            "en la próxima recategorización (enero o julio) o antes si ARCA lo exige.")})
    elif p >= AMARILLO_HASTA:
        r["avisos"].append({"nivel": "rojo", "texto": f"Estás al {p:.0%} del tope de tu categoría {categoria}: te quedan ${tope - total:,.2f}."})
    elif p >= VERDE_HASTA:
        r["avisos"].append({"nivel": "amarillo", "texto": f"Vas al {p:.0%} del tope de tu categoría {categoria}."})
    if tope != maximo and total <= tope and float(total / maximo) >= AMARILLO_HASTA:
        r["avisos"].append({"nivel": "rojo", "texto": f"Estás cerca del tope máximo de servicios ({letras[-1]})."})
    return r


def aviso_por_factura(sit: dict, importe) -> dict | None:
    """Qué pasaría con el tope si se emite esta factura. None si no hay nada que avisar."""
    if not sit.get("tope"):
        return None
    tope, total = Decimal(sit["tope"]), Decimal(sit["total_12m"]) + Decimal(str(importe))
    p = float(total / tope)
    if p > 1:
        return {"nivel": "rojo", "texto": f"Con esta factura superás el tope de tu categoría {sit['categoria']} ({p:.0%})."}
    if p >= AMARILLO_HASTA:
        return {"nivel": "rojo", "texto": f"Con esta factura llegás al {p:.0%} del tope de tu categoría {sit['categoria']}."}
    if p >= VERDE_HASTA:
        return {"nivel": "amarillo", "texto": f"Con esta factura vas al {p:.0%} del tope de tu categoría {sit['categoria']}."}
    return None
