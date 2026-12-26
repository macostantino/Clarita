"""Une todo: cliente + monto -> CAE -> PDF -> base de datos -> mail."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

from clarita import mailer, pdf, reloj
from clarita.config import Config
from clarita import ficha
from clarita.db import DB, Cliente
from clarita.tablas import FACTURA_C
from clarita.wsaa import WSAA
from clarita.wsfe import WSFE, Autorizacion, PedidoFactura, WSFEError

# RG 5700: a consumidor final hay que identificarlo desde este importe (actualizable).
TOPE_CONSUMIDOR_FINAL_SIN_IDENTIFICAR = Decimal("10000000")


@dataclass
class Resultado:
    cliente: Cliente
    numero: int
    importe: Decimal
    cae: str
    cae_vto: date
    pdf: Path
    mail_enviado_a: list[str]
    observaciones: list[tuple[str, str]]
    punto_venta: int = 0
    mail_error: str | None = None     # la factura salió bien pero el mail no se pudo mandar


def parsear_monto(texto: str | int | float | Decimal) -> Decimal:
    """Acepta 150000, 150.000, 150.000,50, 150000.50, $ 150.000."""
    if isinstance(texto, (int, float, Decimal)):
        valor = Decimal(str(texto))
    else:
        s = texto.strip().replace("$", "").replace(" ", "")
        if "," in s:
            s = s.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
            s = s.replace(".", "")
        try:
            valor = Decimal(s)
        except InvalidOperation as exc:
            raise ValueError(f"Monto inválido: '{texto}'") from exc
    if valor <= 0:
        raise ValueError("El monto tiene que ser mayor a cero.")
    return valor.quantize(Decimal("0.01"))


class Bloqueado(Exception):
    pass


class Facturador:
    def __init__(self, cfg: Config, db: DB | None = None, wsfe: WSFE | None = None):
        self.cfg = cfg
        self.db = db or DB(cfg.destino_db)
        if wsfe is None:
            sesion = requests.Session()
            wsaa = WSAA(cfg.ambiente, cfg.certificado, cfg.clave, cfg.carpeta_datos, sesion)
            wsfe = WSFE(cfg.ambiente, cfg.emisor.cuit, wsaa, sesion)
        self.wsfe = wsfe

    def facturar(
        self,
        cliente_texto: str,
        monto,
        descripcion: str | None = None,
        fecha: date | None = None,
        desde: date | None = None,
        hasta: date | None = None,
        enviar_mail: bool = True,
        punto_venta: int | None = None,
        renglones: list[dict] | None = None,
    ) -> Resultado:
        cfg = self.cfg
        emisor = ficha.emisor_actual(cfg, self.db)
        motivo = self.db.bloqueado()
        if motivo:
            raise Bloqueado(f"Clarita está bloqueada ({motivo}). No se emite nada hasta que la desbloquees.")
        cliente = self.db.buscar_cliente(cliente_texto)
        importe = parsear_monto(monto)
        if renglones:
            from clarita import renglones as detalle_renglones   # él usa parsear_monto de este módulo

            if detalle_renglones.total(renglones) != importe:
                raise ValueError("El importe no coincide con la suma de los renglones.")
            descripcion = detalle_renglones.descripcion(renglones)
        if cliente.doc_tipo == 99 and importe >= TOPE_CONSUMIDOR_FINAL_SIN_IDENTIFICAR:
            raise ValueError(
                "Para este importe ARCA exige identificar al consumidor final (DNI o CUIT). "
                "Cargale el documento al cliente."
            )
        fecha = fecha or reloj.hoy()
        concepto = cfg.concepto
        if concepto in (2, 3):
            # Venta de contado: ARCA exige estas tres fechas en servicios, pero sin período ni plazo: todas son la de la
            # factura (hoy), y el PDF no las muestra; si se elige un período, se manda
            # y se imprime. Por defecto, el mes o lo que haga falta va en la descripción.
            desde = desde or fecha
            hasta = hasta or fecha
            vto = fecha   # de contado: vence el día que se emite, también cuando se indica un período
        else:
            desde = hasta = vto = None
        pv = ficha.elegir_punto_venta(self.db, cfg, punto_venta, cliente_pv=cliente.punto_venta)
        numero = self.wsfe.ultimo_autorizado(pv, FACTURA_C) + 1
        pedido = PedidoFactura(
            punto_venta=pv,
            numero=numero,
            fecha=fecha,
            concepto=concepto,
            doc_tipo=cliente.doc_tipo,
            doc_nro=cliente.doc_nro if cliente.doc_tipo != 99 else 0,
            condicion_iva_receptor=cliente.condicion_iva,
            importe=importe,
            servicio_desde=desde,
            servicio_hasta=hasta,
            vto_pago=vto,
        )
        aut = self._autorizar_seguro(pedido)
        descripcion = descripcion or cfg.descripcion

        nombre_pdf = (
            f"FC-C_{pv:05d}-{numero:08d}_{_archivo(cliente.nombre)}"
            f"{'_HOMOLOGACION' if not cfg.produccion else ''}.pdf"
        )
        ruta_pdf = pdf.generar(
            pdf.DatosPDF(
                emisor_cuit=emisor.cuit,
                emisor_nombre=emisor.razon_social,
                emisor_domicilio=emisor.domicilio,
                emisor_condicion=emisor.condicion_iva,
                emisor_iibb=emisor.ingresos_brutos,
                emisor_inicio=emisor.inicio_actividades,
                punto_venta=pv,
                numero=numero,
                fecha=fecha,
                concepto=concepto,
                cliente_nombre=cliente.nombre,
                cliente_doc_tipo=pedido.doc_tipo,
                cliente_doc_nro=pedido.doc_nro,
                cliente_condicion=cliente.condicion_iva,
                cliente_domicilio=cliente.domicilio,
                descripcion=descripcion,
                importe=importe,
                cae=aut.cae,
                cae_vto=aut.cae_vto,
                servicio_desde=desde,
                servicio_hasta=hasta,
                vto_pago=vto,
                homologacion=not cfg.produccion,
                renglones=renglones,
            ),
            cfg.carpeta_pdf / nombre_pdf,
        )
        self.db.registrar_factura(
            cliente_id=cliente.id,
            ambiente=cfg.ambiente,
            fecha=fecha.isoformat(),
            punto_venta=pv,
            tipo_cbte=FACTURA_C,
            numero=numero,
            importe=float(importe),
            concepto=concepto,
            descripcion=descripcion,
            renglones=json.dumps(renglones, ensure_ascii=False) if renglones else None,
            cae=aut.cae,
            cae_vto=aut.cae_vto.isoformat(),
            pdf=str(ruta_pdf),
            pdf_datos=Path(ruta_pdf).read_bytes(),  # copia en la base: en la nube no hay disco permanente
        )
        enviados: list[str] = []
        mail_error = None
        if enviar_mail and cfg.email.habilitado:
            destinos = [cfg.email.enviar_a]
            if cfg.email.enviar_al_cliente and cliente.email:
                destinos.append(cliente.email)
            # La factura ya está autorizada por ARCA y guardada: un problema con el mail NO puede hacerla pasar por fallida
            # (el que factura reintentaría y emitiría otra). Se avisa aparte.
            try:
                mailer.enviar(
                    cfg.email,
                    destinos,
                    f"Factura C {pv:05d}-{numero:08d} - {emisor.razon_social}",
                    f"Hola {cliente.nombre},\n\nTe adjunto la Factura C N° {pv:05d}-{numero:08d} "
                    f"por {pdf.pesos(importe)}.\n\nSaludos,\n{emisor.razon_social}\n",
                    ruta_pdf,
                )
                enviados = destinos
            except Exception as exc:
                mail_error = str(exc)[:300]
                self.db.auditar("mail_error", f"factura {pv:05d}-{numero:08d}: {mail_error}")
        return Resultado(cliente, numero, importe, aut.cae, aut.cae_vto, ruta_pdf, enviados, aut.observaciones, pv, mail_error)

    def _autorizar_seguro(self, pedido: PedidoFactura) -> Autorizacion:
        """Si se corta la conexión después de enviar, verifica si ARCA llegó a autorizar."""
        try:
            return self.wsfe.autorizar(pedido)
        except WSFEError:
            raise
        except requests.RequestException:
            ultimo = self.wsfe.ultimo_autorizado(pedido.punto_venta, pedido.tipo_cbte)
            if ultimo >= pedido.numero:
                recuperada = self.wsfe.consultar(pedido.punto_venta, pedido.numero, pedido.tipo_cbte)
                if recuperada:
                    return recuperada
            raise


def _archivo(nombre: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", nombre).strip("_")[:40]
