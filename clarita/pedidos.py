"""Pedidos de factura con confirmación por código enviado por mail.

Flujo: pedir() -> te llega un código por mail con cliente y monto -> confirmar() -> recién ahí se emite.
El código vale para ESE pedido (cliente e importe incluidos), vence, se usa una sola vez y se anula
tras varios intentos fallidos. En la base solo se guarda un HMAC del código, nunca el código.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from decimal import Decimal

from clarita import ficha, mailer, reloj
from clarita import renglones as detalle_renglones
from clarita.config import Config
from clarita.db import DB
from clarita.facturador import Facturador, parsear_monto


class PedidoError(Exception):
    pass


def _secreto() -> bytes:
    s = os.environ.get("CLARITA_SECRETO", "")
    if len(s) < 24:
        raise PedidoError("Falta la variable de entorno CLARITA_SECRETO (mínimo 24 caracteres al azar).")
    return s.encode()


def _hash(pedido_id: int, cliente_id: int, importe, punto_venta, codigo: str) -> str:
    msg = f"{pedido_id}|{cliente_id}|{Decimal(str(importe)):.2f}|{punto_venta}|{codigo}".encode()
    return hmac.new(_secreto(), msg, hashlib.sha256).hexdigest()


def pedir(
    cfg: Config, db: DB, cliente_texto: str, monto, detalle=None, desde=None, hasta=None, enviar=None,
    punto_venta: int | None = None, texto: str | None = None, renglones: list[dict] | None = None,
) -> int:
    """Registra el pedido como pendiente y manda el código por mail. Devuelve el id del pedido."""
    motivo = db.bloqueado()
    if motivo:
        raise PedidoError(f"Clarita está bloqueada ({motivo}).")
    pantalla = cfg.seguridad.confirmacion == "pantalla"
    enviar = enviar or mailer.enviar
    if not pantalla:
        _secreto()
        if not cfg.email.habilitado or not cfg.email.enviar_a:
            raise PedidoError("Para confirmar por código hay que habilitar [email] en config.ini.")
    cliente = db.buscar_cliente(cliente_texto)
    if renglones:   # ya validados: el total sale de ellos, no de un importe suelto
        monto, detalle = detalle_renglones.total(renglones), detalle_renglones.descripcion(renglones)
    importe = parsear_monto(monto)
    # El punto de venta se elige por servicio: el indicado, el que nombra la frase, o el predeterminado.
    pv = ficha.elegir_punto_venta(db, cfg, punto_venta, texto, cliente_pv=cliente.punto_venta)
    sg = cfg.seguridad
    if importe > Decimal(str(sg.tope_por_factura)):
        raise PedidoError(f"El importe supera el tope por factura ({sg.tope_por_factura:,.0f}).")
    from datetime import date

    hoy = reloj.hoy().isoformat()
    n, total = db.emitido_hoy(hoy, cfg.ambiente)
    if n + 1 > sg.max_facturas_por_dia:
        raise PedidoError(f"Ya llegaste al máximo de {sg.max_facturas_por_dia} facturas por día.")
    if total + importe > Decimal(str(sg.max_importe_por_dia)):
        raise PedidoError(f"Superaría el máximo diario de {sg.max_importe_por_dia:,.0f}.")

    pid = db.crear_pedido(cliente.id, importe, detalle, desde.isoformat() if desde else None, hasta.isoformat() if hasta else None, pv)
    if renglones:
        db.actualizar_pedido(pid, renglones=detalle_renglones.a_json(renglones))
    if pantalla:
        db.actualizar_pedido(pid, codigo_hash="PANTALLA", vence=int(time.time()) + sg.minutos_codigo * 60)
        return pid
    codigo = f"{secrets.randbelow(1_000_000):06d}"
    db.actualizar_pedido(
        pid,
        codigo_hash=_hash(pid, cliente.id, importe, pv, codigo),
        vence=int(time.time()) + sg.minutos_codigo * 60,
    )
    try:
        enviar(
            cfg.email,
            [cfg.email.enviar_a],
            f"Clarita: código para facturar ({codigo})",
            f"Pedido #{pid}\nFactura C a {cliente.nombre}\nImporte: $ {importe:,.2f} ({cfg.ambiente})\nPunto de venta: {pv}\n"
            + "".join(f"  · {r['descripcion']} — {r['cantidad']} x $ {Decimal(r['precio']):,.2f}\n" for r in renglones or [])
            + (f"Período: {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}\n" if desde and hasta else "") + "\n"
            f"Código: {codigo}\nVence en {sg.minutos_codigo} minutos.\n\n"
            "Si no pediste esta factura, ignorá este mail y no pasa nada.",
        )
    except Exception as exc:
        db.actualizar_pedido(pid, estado="cancelado", error="no se pudo enviar el mail")
        raise PedidoError(f"No pude mandar el mail con el código: {exc}") from exc
    return pid


def confirmar(cfg: Config, db: DB, fact: Facturador, pedido_id: int, codigo: str):
    """Verifica el código y emite la factura. Devuelve el Resultado del Facturador."""
    if cfg.seguridad.confirmacion != "mail":
        raise PedidoError("Este modo confirma en pantalla, no con código.")
    p = db.pedido(pedido_id)
    if p["estado"] != "pendiente":
        raise PedidoError(f"El pedido #{pedido_id} está '{p['estado']}', no se puede confirmar.")
    if time.time() > p["vence"]:
        db.pasar_estado(pedido_id, "pendiente", "vencido")
        raise PedidoError("El código venció. Hacé un pedido nuevo.")
    esperado = _hash(pedido_id, p["cliente_id"], p["importe"], p["punto_venta"], codigo.strip())
    if not hmac.compare_digest(esperado, p["codigo_hash"]):
        intentos = p["intentos"] + 1
        db.actualizar_pedido(pedido_id, intentos=intentos)
        if intentos >= cfg.seguridad.max_intentos:
            db.pasar_estado(pedido_id, "pendiente", "anulado")
            raise PedidoError("Código incorrecto demasiadas veces: el pedido quedó anulado.")
        raise PedidoError(f"Código incorrecto ({cfg.seguridad.max_intentos - intentos} intentos restantes).")
    return _emitir(cfg, db, fact, pedido_id, p)


def confirmar_en_pantalla(cfg: Config, db: DB, fact: Facturador, pedido_id: int):
    """Modo de pruebas locales (solo homologación): confirma sin código."""
    if cfg.seguridad.confirmacion != "pantalla" or cfg.produccion:
        raise PedidoError("La confirmación en pantalla no está habilitada.")
    p = db.pedido(pedido_id)
    if p["estado"] != "pendiente":
        raise PedidoError(f"El pedido #{pedido_id} está '{p['estado']}', no se puede confirmar.")
    if time.time() > p["vence"]:
        db.pasar_estado(pedido_id, "pendiente", "vencido")
        raise PedidoError("El pedido venció. Hacé uno nuevo.")
    return _emitir(cfg, db, fact, pedido_id, p)


def _emitir(cfg: Config, db: DB, fact: Facturador, pedido_id: int, p):
    # Un solo confirmador gana: evita emitir dos veces si llegan dos confirmaciones juntas.
    if not db.pasar_estado(pedido_id, "pendiente", "confirmado"):
        raise PedidoError("El pedido ya fue procesado.")
    desde = _fecha(p["desde"])
    hasta = _fecha(p["hasta"])
    try:
        r = fact.facturar(
            f"#{p['cliente_id']}", Decimal(str(p["importe"])), descripcion=p["detalle"], desde=desde, hasta=hasta,
            punto_venta=p["punto_venta"], renglones=detalle_renglones.de_json(p["renglones"]),
        )
    except Exception as exc:
        db.actualizar_pedido(pedido_id, estado="fallido", error=str(exc)[:500])
        raise
    db.actualizar_pedido(pedido_id, estado="emitido", factura_numero=r.numero)
    if p["agenda_id"]:  # venía de la agenda: pasa al próximo vencimiento
        from datetime import date as _date

        from clarita import agenda

        try:
            agenda.avanzar(db, int(p["agenda_id"]), reloj.hoy(), emitida=True)
        except Exception as exc:  # la factura ya salió: un problema acá no debe tirarla abajo
            db.auditar("agenda_error", f"pedido {pedido_id}: {exc}")
    db.auditar("factura_emitida", f"pedido {pedido_id}, número {r.numero}, importe {p['importe']}")
    return r


def cancelar(db: DB, pedido_id: int) -> None:
    if not db.pasar_estado(pedido_id, "pendiente", "cancelado"):
        raise PedidoError("Solo se pueden cancelar pedidos pendientes.")


def _fecha(valor):
    from datetime import date

    if not valor:
        return None
    return valor if isinstance(valor, date) else date.fromisoformat(str(valor))
