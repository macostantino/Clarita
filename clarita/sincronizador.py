"""Sincronizador con ARCA: trae a Clarita las facturas que ARCA ya autorizó y que Clarita todavía no tiene.

Cómo funciona: para cada punto de venta de tu ficha y cada tipo de comprobante (factura C, nota de débito C, nota de
crédito C) le pregunta a ARCA cuál fue el último número autorizado y lee, de a una, las que faltan en la base.
Va de la más nueva a la más vieja, así lo reciente (lo que cuenta para tus topes) llega primero; si no alcanza el
tiempo de una pasada, sigue en la próxima. Es solo lectura: no emite ni modifica nada en ARCA.

Qué NO ve: lo emitido por «Comprobantes en línea» o por controladores fiscales, porque esos puntos de venta no
están disponibles por web service. Eso entra desde el archivo de «Mis Comprobantes» (ver `importador.py`).
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta

from clarita import ficha, reloj as hora, tablas
from clarita.wsfe import WSFEError

TIPOS = {11: 1, 12: 1, 13: -1}   # factura C, nota de débito C (suman) y nota de crédito C (resta)
NOMBRE_TIPO = {11: "factura C", 12: "nota de débito C", 13: "nota de crédito C"}
CLAVE_ESTADO = "sync_estado"
CLAVE_HUECOS = "sync_huecos"
MINUTOS_ENTRE_AUTOMATICAS = 15
MAX_HUECOS = 2000


def _cargar(db, clave: str, defecto):
    crudo = db.sistema_get(clave)
    try:
        return json.loads(crudo) if crudo else defecto
    except ValueError:
        return defecto


def estado(db) -> dict:
    e = _cargar(db, CLAVE_ESTADO, {})
    return {"ultima": e.get("ultima"), "ambiente": e.get("ambiente"), "importadas": e.get("importadas", 0),
            "pendientes": e.get("pendientes", 0), "errores": e.get("errores", []), "total_importadas": e.get("total_importadas", 0)}


def debe_sincronizar(db, ahora: datetime | None = None, minutos: int = MINUTOS_ENTRE_AUTOMATICAS) -> bool:
    ultima = estado(db)["ultima"]
    if not ultima:
        return True
    return (ahora or hora.ahora()) - datetime.fromisoformat(ultima) >= timedelta(minutes=minutos)


def _cliente_para(db, doc_tipo: int, doc_nro: int):
    c = db.cliente_por_documento(doc_tipo, doc_nro)
    if c:
        return c
    if doc_tipo == tablas.TIPOS_DOC["SIN_IDENTIFICAR"]:
        return db.agregar_cliente("Consumidor final", doc_tipo, 0, 5)
    nombre = f"Cliente {tablas.TIPOS_DOC_NOMBRE.get(doc_tipo, doc_tipo)} {doc_nro}"
    return db.agregar_cliente(nombre, doc_tipo, doc_nro, 5)   # ARCA no devuelve el nombre: se lo ponés vos en Clientes


def sincronizar(cfg, db, wsfe, presupuesto_seg: float = 40.0, ahora: datetime | None = None, reloj=time.monotonic) -> dict:
    """Una pasada. Nunca levanta por un fallo de ARCA: lo deja anotado en `errores` y sigue con el resto."""
    inicio = reloj()
    ficha.sembrar(cfg, db)   # los puntos de venta salen de la ficha
    huecos = set(_cargar(db, CLAVE_HUECOS, []))
    importadas, pendientes, errores = 0, 0, []
    puntos = [p["numero"] for p in db.puntos_venta(cfg.ambiente)]
    if not puntos:
        errores.append("No hay puntos de venta cargados en Mi ficha: no sé qué preguntarle a ARCA.")
    for pv in puntos:
        for tipo, signo in TIPOS.items():
            try:
                ultimo = wsfe.ultimo_autorizado(pv, tipo)
            except Exception as exc:
                errores.append(f"PV {pv} ({NOMBRE_TIPO[tipo]}): {str(exc)[:160]}")
                continue
            conocidos = db.numeros_conocidos(cfg.ambiente, pv, tipo)
            faltan = [n for n in range(ultimo, 0, -1) if n not in conocidos and f"{pv}-{tipo}-{n}" not in huecos]
            for i, n in enumerate(faltan):
                if reloj() - inicio > presupuesto_seg:
                    pendientes += len(faltan) - i
                    break
                try:
                    c = wsfe.detalle(pv, n, tipo)
                except Exception as exc:
                    errores.append(f"PV {pv} n.º {n}: {str(exc)[:160]}")
                    pendientes += len(faltan) - i
                    break   # si ARCA falla en una, seguir golpeando no ayuda: se reintenta en la próxima pasada
                if c is None:
                    huecos.add(f"{pv}-{tipo}-{n}")   # número que ARCA no tiene: no se vuelve a preguntar
                    continue
                if _guardar(cfg, db, c, signo):
                    importadas += 1
    if len(huecos) > MAX_HUECOS:
        huecos = set(sorted(huecos)[-MAX_HUECOS:])
    db.sistema_set(CLAVE_HUECOS, json.dumps(sorted(huecos)))
    previo = _cargar(db, CLAVE_ESTADO, {})
    res = {"ultima": (ahora or hora.ahora()).isoformat(timespec="seconds"), "ambiente": cfg.ambiente, "importadas": importadas,
           "pendientes": pendientes, "errores": errores[:6], "total_importadas": previo.get("total_importadas", 0) + importadas}
    db.sistema_set(CLAVE_ESTADO, json.dumps(res))
    if importadas:
        db.auditar("sync_arca", f"{importadas} comprobante(s) importado(s), {pendientes} pendiente(s)")
    return res


def _guardar(cfg, db, c, signo: int) -> bool:
    cliente = _cliente_para(db, c.doc_tipo, c.doc_nro)
    try:
        db.registrar_factura(
            cliente_id=cliente.id, ambiente=cfg.ambiente, fecha=c.fecha.isoformat(), punto_venta=c.punto_venta,
            tipo_cbte=c.tipo, numero=c.numero, importe=float(abs(c.importe)) * signo, concepto=c.concepto or 1,
            descripcion=None, cae=c.cae, cae_vto=(c.cae_vto or c.fecha).isoformat(), pdf=None, origen="arca")
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            return False   # la cargó otro pedido en el mismo instante
        raise
    return True
