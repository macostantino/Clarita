"""Control de los topes del Monotributo: cuánto facturaste, contra el tope de tu categoría.

OJO: los topes de abajo salen de sitios secundarios, NO de ARCA (desde donde se desarrolló esto no se
pudo leer el sitio oficial). Son editables desde la página («Límites») y hay que confirmarlos en ARCA.
ARCA los actualiza dos veces por año.

Qué mide: tu facturación del período que ARCA usa para la PRÓXIMA recategorización (la misma ventana que
muestra en su pantalla de Monotributo): de enero a diciembre si estamos entre julio y diciembre (recategoriza
enero), de julio a junio si estamos entre enero y junio (recategoriza julio). Cuenta las facturas de producción
de Clarita más los ajustes que cargues a mano (lo facturado fuera de Clarita y las notas de crédito, que van
en negativo). No cubre los otros límites del régimen (alquileres, energía, precio unitario).
"""
from __future__ import annotations

from clarita import reloj

import json
from datetime import date
from decimal import Decimal

# Servicios: categorías A a H (I, J y K son solo para venta de cosas muebles).
VIGENTE_DESDE_DEFECTO = "2026-08-01"
ACTUALIZADA_DEFECTO = "2026-12-22"  # cuándo se cargó esta tabla de referencia (no es una consulta a ARCA)
# Verificado contra la pantalla de ARCA del usuario (22/12/2026): solo el tope de la categoría E.
VERIFICADAS_DEFECTO = ["E"]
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
        return {"vigente_desde": d["vigente_desde"], "topes": d["topes"], "editada": True,
                "actualizada": d.get("actualizada", "")}
    return {"vigente_desde": VIGENTE_DESDE_DEFECTO, "topes": dict(TOPES_DEFECTO), "editada": False,
            "actualizada": ACTUALIZADA_DEFECTO}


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
    db.sistema_set(CLAVE, json.dumps({"vigente_desde": vigente_desde, "topes": limpios, "actualizada": reloj.hoy().isoformat()}))


def estado_escala(escala: dict, hoy: date) -> dict:
    """Qué tan confiable es la tabla cargada. ARCA actualiza los topes en febrero y en agosto."""
    desde = date.fromisoformat(escala["vigente_desde"])
    prox = date(hoy.year, 2, 1) if hoy < date(hoy.year, 2, 1) else (date(hoy.year, 8, 1) if hoy < date(hoy.year, 8, 1) else date(hoy.year + 1, 2, 1))
    r = {"proxima_actualizacion": prox.isoformat(), "aviso": None,
         "verificadas": [] if escala["editada"] else VERIFICADAS_DEFECTO}
    if (hoy - desde).days > 190:
        r["aviso"] = "Estos topes pueden estar vencidos: ARCA los actualiza cada seis meses. Confirmalos en arca.gob.ar."
    elif not escala["editada"]:
        r["aviso"] = "Tabla de referencia: solo el tope de la categoría E está confirmado con ARCA. Confirmá el resto."
    return r


def ventana(hoy: date) -> tuple[date, date, str]:
    """Período que cuenta ARCA para la próxima recategorización: (desde, hasta, nombre de esa recategorización)."""
    if hoy.month >= 7:
        return date(hoy.year, 1, 1), date(hoy.year, 12, 31), f"enero {hoy.year + 1}"
    return date(hoy.year - 1, 7, 1), date(hoy.year, 6, 30), f"julio {hoy.year}"


def _meses(hoy: date) -> list[tuple[int, int]]:
    d, h, _ = ventana(hoy)
    out, a, m = [], d.year, d.month
    while (a, m) <= (h.year, h.month):
        out.append((a, m))
        m += 1
        if m == 13:
            a, m = a + 1, 1
    return out


def situacion(escala: dict, categoria: str, facturas, hoy: date) -> dict:
    """`facturas`: iterable de (fecha ISO, importe); lo que caiga fuera del período de ARCA se ignora."""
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
    desde, hasta, recat = ventana(hoy)
    r: dict = {
        "periodo_desde": desde.isoformat(),
        "periodo_hasta": hasta.isoformat(),
        "recategorizacion": recat,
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
            "futuro": (a, m) > (hoy.year, hoy.month),
            "porcentaje": round(float(totales[(a, m)] / pace), 4) if pace and (a, m) <= (hoy.year, hoy.month) else None,
            "color": color(float(totales[(a, m)] / pace)) if pace and (a, m) <= (hoy.year, hoy.month) else "gris",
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
            f"en la recategorización de {recat}.")})
    elif p >= AMARILLO_HASTA:
        r["avisos"].append({"nivel": "rojo", "texto": f"Estás al {p:.0%} del tope de tu categoría {categoria}: te quedan ${tope - total:,.2f}."})
    elif p >= VERDE_HASTA:
        r["avisos"].append({"nivel": "amarillo", "texto": f"Vas al {p:.0%} del tope de tu categoría {categoria}."})
    if tope != maximo and total <= tope and float(total / maximo) >= AMARILLO_HASTA:
        r["avisos"].append({"nivel": "rojo", "texto": f"Estás cerca del tope máximo de servicios ({letras[-1]})."})
    return r


def facturas_de_la_ventana(db, hoy: date) -> list:
    """Facturas de producción de Clarita + ajustes a mano dentro del período que cuenta ARCA a la fecha `hoy`."""
    desde, hasta, _ = ventana(hoy)
    facturas = db.facturado_entre(desde.isoformat(), hasta.isoformat(), "produccion")
    return facturas + [(f"{a['mes']}-01", a["importe"]) for a in db.ajustes()]


def situacion_actual(db, hoy: date) -> tuple[dict, dict]:
    escala = cargar_escala(db)
    sit = situacion(escala, db.emisor()["categoria"], facturas_de_la_ventana(db, hoy), hoy)
    desde, hasta, _ = ventana(hoy)
    if db.ajustes() and db.importadas_entre(desde.isoformat(), hasta.isoformat(), "produccion"):
        sit["avisos"].append({"nivel": "amarillo", "texto": (
            "Tenés ajustes manuales y también facturas traídas de ARCA en este período: puede que estés contando algo dos veces. "
            "Revisá «Facturación fuera de Clarita» y borrá lo que ya vino de ARCA.")})
    return sit, escala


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
