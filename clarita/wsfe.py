"""WSFEv1: pedido de CAE para Factura C."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from xml.etree import ElementTree as ET

import requests

from clarita.tablas import FACTURA_C

URLS = {
    "homologacion": "https://wswhomo.afip.gov.ar/wsfev1/service.asmx",
    "produccion": "https://servicios1.afip.gov.ar/wsfev1/service.asmx",
}
NS = "http://ar.gov.afip.dif.FEV1/"


class WSFEError(Exception):
    def __init__(self, mensaje: str, errores=None, observaciones=None):
        super().__init__(mensaje)
        self.errores = errores or []
        self.observaciones = observaciones or []


@dataclass
class PedidoFactura:
    punto_venta: int
    numero: int
    fecha: date
    concepto: int
    doc_tipo: int
    doc_nro: int
    condicion_iva_receptor: int
    importe: Decimal
    servicio_desde: date | None = None
    servicio_hasta: date | None = None
    vto_pago: date | None = None
    tipo_cbte: int = FACTURA_C


@dataclass
class Autorizacion:
    resultado: str
    cae: str
    cae_vto: date
    numero: int
    observaciones: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Comprobante:
    """Un comprobante tal como ARCA lo tiene autorizado (para sincronizar la historia)."""
    tipo: int
    punto_venta: int
    numero: int
    fecha: date
    importe: float
    doc_tipo: int
    doc_nro: int
    concepto: int
    cae: str
    cae_vto: date | None


def _fecha_arca(txt: str | None) -> date | None:
    return date(int(txt[:4]), int(txt[4:6]), int(txt[6:8])) if txt and len(txt) >= 8 else None


def _f(d: date) -> str:
    return d.strftime("%Y%m%d")


def _monto(m: Decimal) -> str:
    return str(Decimal(m).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _sin_ns(raiz: ET.Element) -> ET.Element:
    for e in raiz.iter():
        if isinstance(e.tag, str) and "}" in e.tag:
            e.tag = e.tag.split("}", 1)[1]
    return raiz


def _lista(nodo: ET.Element | None, contenedor: str, item: str) -> list[tuple[str, str]]:
    if nodo is None:
        return []
    c = nodo.find(contenedor)
    if c is None:
        return []
    return [(e.findtext("Code", ""), e.findtext("Msg", "")) for e in c.findall(item)]


def detalle_xml(p: PedidoFactura) -> str:
    imp = _monto(p.importe)
    serv = ""
    if p.concepto in (2, 3):
        if not (p.servicio_desde and p.servicio_hasta and p.vto_pago):
            raise ValueError("Para servicios hacen falta fechas de servicio y vencimiento de pago.")
        serv = (
            f"<ar:FchServDesde>{_f(p.servicio_desde)}</ar:FchServDesde>"
            f"<ar:FchServHasta>{_f(p.servicio_hasta)}</ar:FchServHasta>"
            f"<ar:FchVtoPago>{_f(p.vto_pago)}</ar:FchVtoPago>"
        )
    # Factura C: todo el importe va como neto, sin IVA discriminado.
    return (
        "<ar:FECAEDetRequest>"
        f"<ar:Concepto>{p.concepto}</ar:Concepto>"
        f"<ar:DocTipo>{p.doc_tipo}</ar:DocTipo>"
        f"<ar:DocNro>{p.doc_nro}</ar:DocNro>"
        f"<ar:CbteDesde>{p.numero}</ar:CbteDesde>"
        f"<ar:CbteHasta>{p.numero}</ar:CbteHasta>"
        f"<ar:CbteFch>{_f(p.fecha)}</ar:CbteFch>"
        f"<ar:ImpTotal>{imp}</ar:ImpTotal>"
        "<ar:ImpTotConc>0.00</ar:ImpTotConc>"
        f"<ar:ImpNeto>{imp}</ar:ImpNeto>"
        "<ar:ImpOpEx>0.00</ar:ImpOpEx>"
        "<ar:ImpTrib>0.00</ar:ImpTrib>"
        "<ar:ImpIVA>0.00</ar:ImpIVA>"
        f"{serv}"
        "<ar:MonId>PES</ar:MonId>"
        "<ar:MonCotiz>1</ar:MonCotiz>"
        f"<ar:CondicionIVAReceptorId>{p.condicion_iva_receptor}</ar:CondicionIVAReceptorId>"
        "</ar:FECAEDetRequest>"
    )


class WSFE:
    def __init__(self, ambiente: str, cuit: int, wsaa, sesion=None):
        self.url = URLS[ambiente]
        self.cuit = cuit
        self.wsaa = wsaa
        self.sesion = sesion or requests.Session()

    def _auth(self) -> str:
        t = self.wsaa.ticket("wsfe")
        return (
            f"<ar:Auth><ar:Token>{t.token}</ar:Token><ar:Sign>{t.sign}</ar:Sign>"
            f"<ar:Cuit>{self.cuit}</ar:Cuit></ar:Auth>"
        )

    def _llamar(self, metodo: str, cuerpo: str) -> ET.Element:
        sobre = (
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
            f'xmlns:ar="{NS}"><soapenv:Header/><soapenv:Body>'
            f"<ar:{metodo}>{self._auth()}{cuerpo}</ar:{metodo}>"
            "</soapenv:Body></soapenv:Envelope>"
        )
        resp = self.sesion.post(
            self.url,
            data=sobre.encode("utf-8"),
            headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}{metodo}"'},
            timeout=60,
        )
        raiz = _sin_ns(ET.fromstring(resp.content))
        falla = raiz.find(".//Fault")
        if falla is not None:
            raise WSFEError(f"WSFE {metodo}: {falla.findtext('faultstring')}")
        res = raiz.find(f".//{metodo}Result")
        if res is None:
            raise WSFEError(f"Respuesta inesperada de WSFE en {metodo}.")
        return res

    def dummy(self) -> dict:
        """Estado de los servidores de ARCA (no requiere certificado)."""
        sobre = (
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
            f'xmlns:ar="{NS}"><soapenv:Body><ar:FEDummy/></soapenv:Body></soapenv:Envelope>'
        )
        resp = self.sesion.post(
            self.url,
            data=sobre.encode(),
            headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}FEDummy"'},
            timeout=30,
        )
        r = _sin_ns(ET.fromstring(resp.content)).find(".//FEDummyResult")
        return {e.tag: e.text for e in r} if r is not None else {}

    def ultimo_autorizado(self, punto_venta: int, tipo_cbte: int = FACTURA_C) -> int:
        res = self._llamar(
            "FECompUltimoAutorizado",
            f"<ar:PtoVta>{punto_venta}</ar:PtoVta><ar:CbteTipo>{tipo_cbte}</ar:CbteTipo>",
        )
        errores = _lista(res, "Errors", "Err")
        if errores:
            raise WSFEError("No pude consultar el último comprobante: " + _texto(errores), errores)
        return int(res.findtext("CbteNro", "0"))

    def consultar(self, punto_venta: int, numero: int, tipo_cbte: int = FACTURA_C) -> Autorizacion | None:
        res = self._llamar(
            "FECompConsultar",
            "<ar:FeCompConsReq>"
            f"<ar:CbteTipo>{tipo_cbte}</ar:CbteTipo><ar:CbteNro>{numero}</ar:CbteNro>"
            f"<ar:PtoVta>{punto_venta}</ar:PtoVta></ar:FeCompConsReq>",
        )
        g = res.find("ResultGet")
        if g is None or not g.findtext("CodAutorizacion"):
            return None
        vto = g.findtext("FchVto")
        return Autorizacion(
            resultado=g.findtext("Resultado", "A"),
            cae=g.findtext("CodAutorizacion"),
            cae_vto=date(int(vto[:4]), int(vto[4:6]), int(vto[6:8])),
            numero=numero,
        )

    def detalle(self, punto_venta: int, numero: int, tipo_cbte: int = FACTURA_C) -> Comprobante | None:
        """Lee de ARCA un comprobante ya autorizado (fecha, importe, receptor). None si ese número no existe."""
        res = self._llamar(
            "FECompConsultar",
            "<ar:FeCompConsReq>"
            f"<ar:CbteTipo>{tipo_cbte}</ar:CbteTipo><ar:CbteNro>{numero}</ar:CbteNro>"
            f"<ar:PtoVta>{punto_venta}</ar:PtoVta></ar:FeCompConsReq>",
        )
        g = res.find("ResultGet")
        if g is None or not g.findtext("CodAutorizacion") or g.findtext("Resultado", "A") != "A":
            return None
        fecha = _fecha_arca(g.findtext("CbteFch"))
        if fecha is None:
            raise WSFEError(f"ARCA devolvió el comprobante {punto_venta}-{numero} sin fecha.")
        return Comprobante(
            tipo=tipo_cbte, punto_venta=punto_venta, numero=numero, fecha=fecha,
            importe=float(g.findtext("ImpTotal", "0") or 0),
            doc_tipo=int(g.findtext("DocTipo", "99") or 99), doc_nro=int(g.findtext("DocNro", "0") or 0),
            concepto=int(g.findtext("Concepto", "1") or 1),
            cae=g.findtext("CodAutorizacion"), cae_vto=_fecha_arca(g.findtext("FchVto")),
        )

    def autorizar(self, p: PedidoFactura) -> Autorizacion:
        cuerpo = (
            "<ar:FeCAEReq><ar:FeCabReq><ar:CantReg>1</ar:CantReg>"
            f"<ar:PtoVta>{p.punto_venta}</ar:PtoVta><ar:CbteTipo>{p.tipo_cbte}</ar:CbteTipo>"
            f"</ar:FeCabReq><ar:FeDetReq>{detalle_xml(p)}</ar:FeDetReq></ar:FeCAEReq>"
        )
        res = self._llamar("FECAESolicitar", cuerpo)
        return interpretar_cae(res, p.numero)


def interpretar_cae(res: ET.Element, numero: int) -> Autorizacion:
    errores = _lista(res, "Errors", "Err")
    det = res.find("FeDetResp/FECAEDetResponse")
    obs = _lista(det, "Observaciones", "Obs")
    resultado = det.findtext("Resultado") if det is not None else res.findtext("FeCabResp/Resultado")
    cae = det.findtext("CAE") if det is not None else None
    if resultado != "A" or not cae:
        detalle = _texto(errores + obs) or "sin detalle"
        raise WSFEError(f"ARCA rechazó la factura: {detalle}", errores, obs)
    vto = det.findtext("CAEFchVto")
    return Autorizacion(
        resultado=resultado,
        cae=cae,
        cae_vto=date(int(vto[:4]), int(vto[4:6]), int(vto[6:8])),
        numero=numero,
        observaciones=obs,
    )


def _texto(items: list[tuple[str, str]]) -> str:
    return "; ".join(f"[{c}] {m}" for c, m in items)
