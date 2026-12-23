"""La ficha del emisor (tus datos y tus puntos de venta) vive en la base y se edita desde la página.

config.ini solo se usa la primera vez, para sembrar la ficha. Después manda la base.
"""
from __future__ import annotations

import re
import unicodedata

from clarita.config import Emisor


class FichaError(ValueError):
    pass


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c)).strip()


def sembrar(cfg, db) -> None:
    """Primera vez: crea la ficha y su primer punto de venta con lo que dice config.ini."""
    if db.emisor() is None:
        e = cfg.emisor
        db.guardar_emisor(
            dict(
                cuit=e.cuit, razon_social=e.razon_social, domicilio=e.domicilio, condicion_iva=e.condicion_iva,
                ingresos_brutos=e.ingresos_brutos, inicio_actividades=e.inicio_actividades,
            )
        )
        if not db.puntos_venta(cfg.ambiente):
            db.guardar_punto_venta(e.punto_venta, cfg.ambiente, predeterminado=True)


def emisor_actual(cfg, db) -> Emisor:
    """Datos del emisor desde la ficha. Si todavía no hay ficha, la crea desde config.ini."""
    sembrar(cfg, db)
    fila = db.emisor()
    if int(fila["cuit"]) != cfg.emisor.cuit:
        raise FichaError(
            f"El CUIT de config.ini ({cfg.emisor.cuit}) no coincide con el de tu ficha ({fila['cuit']}). "
            "Revisá que estés usando la base de datos correcta."
        )
    return Emisor(
        cuit=int(fila["cuit"]),
        razon_social=fila["razon_social"],
        domicilio=fila["domicilio"],
        condicion_iva=fila["condicion_iva"],
        ingresos_brutos=fila["ingresos_brutos"],
        inicio_actividades=fila["inicio_actividades"],
        punto_venta=elegir_punto_venta(db, cfg),
    )


def elegir_punto_venta(db, cfg, numero: int | None = None, texto: str | None = None, cliente_pv: int | None = None) -> int:
    """Punto de venta a usar: el indicado, el que nombra la frase (por su alias), el del cliente o el predeterminado."""
    return elegir_punto_venta_y_origen(db, cfg, numero, texto, cliente_pv)[0]


def elegir_punto_venta_y_origen(db, cfg, numero: int | None = None, texto: str | None = None, cliente_pv: int | None = None) -> tuple[int, str]:
    """Igual que elegir_punto_venta, pero dice también por qué salió ese: el que sabe quién factura tiene que poder verlo.

    Origen: «indicado» (te lo pasaron), «frase» (lo nombraste), «cliente» (es el servicio del cliente), «predeterminado»
    (el de tu ficha), «unico» (no hay otro) o «cliente_ausente» (el cliente tiene uno asignado que no existe en este
    ambiente —en homologación y producción los números difieren—, y se usó el predeterminado en vez de frenar la factura).
    """
    sembrar(cfg, db)
    pvs = db.puntos_venta(cfg.ambiente)
    if not pvs:
        raise FichaError(
            f"No tenés ningún punto de venta de {cfg.ambiente} en tu ficha. Agregalo en «Mi ficha» antes de facturar."
        )
    if numero is not None:
        if int(numero) not in {p["numero"] for p in pvs}:
            raise FichaError(f"El punto de venta {numero} no está en tu ficha para {cfg.ambiente}.")
        return int(numero), "indicado"
    if texto:
        t = _norm(texto)
        hallados = [p for p in pvs if p["alias"] and re.search(rf"\b{re.escape(_norm(p['alias']))}\b", t)]
        if len(hallados) > 1:
            raise FichaError("La frase nombra más de un punto de venta; indicá solo uno.")
        if hallados:
            return hallados[0]["numero"], "frase"
    ausente = False
    if cliente_pv:
        if int(cliente_pv) in {p["numero"] for p in pvs}:
            return int(cliente_pv), "cliente"
        ausente = True
    for p in pvs:
        if p["predeterminado"]:
            return p["numero"], "cliente_ausente" if ausente else "predeterminado"
    if len(pvs) == 1:
        return pvs[0]["numero"], "cliente_ausente" if ausente else "unico"
    raise FichaError("Marcá un punto de venta como predeterminado en tu ficha.")


def detectar_servicio(db, cfg, frase: str) -> tuple[str, int | None]:
    """Si la frase nombra un servicio (el nombre de un punto de venta), lo saca de la frase y devuelve su número.

    Así «facturale 50.000 a pedro inmobiliario» busca al cliente «pedro», no «pedro inmobiliario».
    """
    sembrar(cfg, db)
    norm = _norm(frase)
    if len(norm) != len(frase):  # no se puede mapear posición por posición: no tocamos la frase
        return frase, (elegir_punto_venta(db, cfg, texto=frase) if any(
            p["alias"] and re.search(rf"\b{re.escape(_norm(p['alias']))}\b", norm) for p in db.puntos_venta(cfg.ambiente)
        ) else None)
    hallados = []
    for p in db.puntos_venta(cfg.ambiente):
        if not p["alias"]:
            continue
        m = re.search(rf"\b{re.escape(_norm(p['alias']))}\b", norm)
        if m:
            hallados.append((m.start(), m.end(), p["numero"]))
    if len(hallados) > 1:
        raise FichaError("La frase nombra más de un servicio; indicá solo uno.")
    if not hallados:
        return frase, None
    a, b, numero = hallados[0]
    limpia = re.sub(r"\s+", " ", frase[:a] + " " + frase[b:]).strip()
    return limpia, numero
