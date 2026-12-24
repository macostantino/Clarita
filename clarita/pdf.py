"""PDF de la Factura C con el QR obligatorio de ARCA (RG 4892)."""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import qrcode
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

from clarita.tablas import CONCEPTOS, CONDICION_POR_CODIGO, FACTURA_C, TIPOS_DOC_NOMBRE

URL_QR = "https://www.afip.gob.ar/fe/qr/?p="


@dataclass
class DatosPDF:
    emisor_cuit: int
    emisor_nombre: str
    emisor_domicilio: str
    emisor_condicion: str
    emisor_iibb: str
    emisor_inicio: str
    punto_venta: int
    numero: int
    fecha: date
    concepto: int
    cliente_nombre: str
    cliente_doc_tipo: int
    cliente_doc_nro: int
    cliente_condicion: int
    cliente_domicilio: str | None
    descripcion: str
    importe: Decimal
    cae: str
    cae_vto: date
    servicio_desde: date | None = None
    servicio_hasta: date | None = None
    vto_pago: date | None = None
    homologacion: bool = False
    copia: bool = False   # una reimpresión armada de nuevo (no el archivo original) dice DUPLICADO


def url_qr(d: DatosPDF) -> str:
    datos = {
        "ver": 1,
        "fecha": d.fecha.isoformat(),
        "cuit": d.emisor_cuit,
        "ptoVta": d.punto_venta,
        "tipoCmp": FACTURA_C,
        "nroCmp": d.numero,
        "importe": float(d.importe),
        "moneda": "PES",
        "ctz": 1,
        "tipoDocRec": d.cliente_doc_tipo,
        "nroDocRec": d.cliente_doc_nro,
        "tipoCodAut": "E",
        "codAut": int(d.cae),
    }
    js = json.dumps(datos, separators=(",", ":"))
    return URL_QR + base64.b64encode(js.encode()).decode()


def pesos(m: Decimal) -> str:
    s = f"{Decimal(m):,.2f}"
    return "$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt(d: date | None) -> str:
    return d.strftime("%d/%m/%Y") if d else ""


def cuit_fmt(n: int) -> str:
    s = str(n)
    return f"{s[:2]}-{s[2:10]}-{s[10:]}" if len(s) == 11 else s


def _entra(c, texto: str, fuente: str, tam: float, ancho_max: float) -> str:
    """Recorta con «…» lo que no entre en el ancho dado, para que un dato largo no pise a otro."""
    if c.stringWidth(texto, fuente, tam) <= ancho_max:
        return texto
    while texto and c.stringWidth(texto + "…", fuente, tam) > ancho_max:
        texto = texto[:-1]
    return texto.rstrip() + "…"


def dibujar_qr(c, texto: str, x: float, y: float, lado: float) -> None:
    """Dibuja el QR como vectores y no como imagen: una imagen se emborrona al achicarla o ampliarla y el celular no lo lee.

    Lleva 4 módulos de margen en blanco (lo que pide el estándar) dentro del lado indicado. Las filas se dibujan en tramos
    seguidos y con un pequeño solape para que ningún visor deje rayitas blancas entre módulos.
    """
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(texto)
    qr.make(fit=True)
    matriz = qr.get_matrix()
    n = len(matriz)
    margen = 4
    mod = lado / (n + 2 * margen)
    c.saveState()
    c.setFillColor(colors.white)
    c.rect(x, y, lado, lado, stroke=0, fill=1)
    c.setFillColor(colors.black)
    solape = mod * 0.04
    for fila, celdas in enumerate(matriz):
        yy = y + lado - (margen + fila + 1) * mod
        col = 0
        while col < n:
            if not celdas[col]:
                col += 1
                continue
            ini = col
            while col < n and celdas[col]:
                col += 1
            c.rect(x + (margen + ini) * mod - solape, yy - solape, (col - ini) * mod + 2 * solape, mod + 2 * solape, stroke=0, fill=1)
    c.restoreState()


def generar(d: DatosPDF, destino: Path) -> Path:
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(destino), pagesize=A4)
    ancho, alto = A4
    m = 15 * mm
    c.setTitle(f"Factura C {d.punto_venta:05d}-{d.numero:08d}")

    # Encabezado
    top = alto - m
    c.setStrokeColor(colors.black)
    c.rect(m, top - 50 * mm, ancho - 2 * m, 50 * mm)
    c.setFont("Helvetica-Bold", 10)
    c.drawCentredString(ancho / 2, top - 5 * mm, "DUPLICADO" if d.copia else "ORIGINAL")
    c.line(m, top - 7 * mm, ancho - m, top - 7 * mm)
    medio = ancho / 2
    c.line(medio, top - 7 * mm, medio, top - 50 * mm)
    # Letra
    caja = 14 * mm
    c.setFillColor(colors.white)
    c.rect(medio - caja / 2, top - 7 * mm - caja, caja, caja, fill=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 26)
    c.drawCentredString(medio, top - 7 * mm - 9.5 * mm, "C")
    c.setFont("Helvetica-Bold", 6)
    c.drawCentredString(medio, top - 7 * mm - 12.5 * mm, "COD. 011")

    # Emisor (izquierda)
    y = top - 16 * mm
    c.setFont("Helvetica-Bold", 14)
    c.drawString(m + 4 * mm, y, d.emisor_nombre[:34])
    c.setFont("Helvetica", 9)
    x_emisor, limite = m + 4 * mm, medio - 3 * mm
    for etiqueta, valor in (
        ("Domicilio comercial: ", d.emisor_domicilio),
        ("Condición frente al IVA: ", d.emisor_condicion),
    ):
        y -= 8 * mm
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(x_emisor, y, etiqueta)
        x_valor = x_emisor + c.stringWidth(etiqueta, "Helvetica-Bold", 8.5)
        c.setFont("Helvetica", 8.5)
        lineas = simpleSplit(valor, "Helvetica", 8.5, limite - x_valor) or [""]
        if len(lineas) > 2:   # no hay lugar para más de dos renglones: lo que sobra se corta
            lineas = [lineas[0], _entra(c, " ".join(lineas[1:]), "Helvetica", 8.5, limite - x_valor)]
        c.drawString(x_valor, y, lineas[0])
        for extra in lineas[1:]:
            y -= 4 * mm
            c.drawString(x_valor, y, extra)

    # Comprobante (derecha)
    x = medio + 12 * mm
    y = top - 16 * mm
    c.setFont("Helvetica-Bold", 16)
    c.drawString(x, y, "FACTURA")
    filas = (
        ("Punto de Venta: ", f"{d.punto_venta:05d}    Comp. Nro: {d.numero:08d}"),
        ("Fecha de Emisión: ", fmt(d.fecha)),
        ("CUIT: ", cuit_fmt(d.emisor_cuit)),
        ("Ingresos Brutos: ", d.emisor_iibb),
        ("Fecha de Inicio de Actividades: ", d.emisor_inicio),
    )
    for etiqueta, valor in filas:
        y -= 5.5 * mm
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(x, y, etiqueta)
        c.setFont("Helvetica", 8.5)
        c.drawString(x + c.stringWidth(etiqueta, "Helvetica-Bold", 8.5), y, valor)

    # Período (servicios): las facturas de contado de Clarita llevan todas las fechas iguales a la de emisión y no
    # muestran el recuadro; solo se dibuja si hay un período o un vencimiento reales (facturas viejas o hechas fuera).
    y = top - 50 * mm
    de_contado = all(x in (None, d.fecha) for x in (d.servicio_desde, d.servicio_hasta, d.vto_pago))
    if d.concepto in (2, 3) and not de_contado:
        c.rect(m, y - 8 * mm, ancho - 2 * m, 8 * mm)
        if d.servicio_desde or d.servicio_hasta or d.vto_pago:
            c.setFont("Helvetica-Bold", 8.5)
            c.drawString(
                m + 4 * mm,
                y - 5.3 * mm,
                f"Período Facturado Desde: {fmt(d.servicio_desde)}     Hasta: {fmt(d.servicio_hasta)}"
                f"     Fecha de Vto. para el pago: {fmt(d.vto_pago)}",
            )
        y -= 8 * mm

    # Receptor
    alto_rec = 25 * mm
    c.rect(m, y - alto_rec - 1 * mm, ancho - 2 * m, alto_rec)
    tipo = TIPOS_DOC_NOMBRE.get(d.cliente_doc_tipo, str(d.cliente_doc_tipo))
    doc = cuit_fmt(d.cliente_doc_nro) if d.cliente_doc_tipo in (80, 86) else str(d.cliente_doc_nro)
    if d.cliente_doc_tipo == 99:
        doc, tipo = "-", "Doc."
    filas = (
        (f"{tipo}: ", doc, "Condición frente al IVA: ", CONDICION_POR_CODIGO.get(d.cliente_condicion, "")),
        ("Apellido y Nombre / Razón Social: ", d.cliente_nombre, "", ""),
        ("Domicilio: ", d.cliente_domicilio or "", "", ""),
        ("Condición de venta: ", "Contado", "", ""),
    )
    yy = y - 6 * mm
    derecha = m + 78 * mm
    for e1, v1, e2, v2 in filas:
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(m + 4 * mm, yy, e1)
        x1 = m + 4 * mm + c.stringWidth(e1, "Helvetica-Bold", 8.5)
        c.setFont("Helvetica", 8.5)
        c.drawString(x1, yy, _entra(c, v1, "Helvetica", 8.5, (derecha - 3 * mm if e2 else ancho - m - 4 * mm) - x1))
        if e2:
            c.setFont("Helvetica-Bold", 8.5)
            c.drawString(derecha, yy, e2)
            x2 = derecha + c.stringWidth(e2, "Helvetica-Bold", 8.5)
            c.setFont("Helvetica", 8.5)
            c.drawString(x2, yy, _entra(c, v2, "Helvetica", 8.5, ancho - m - 4 * mm - x2))
        yy -= 5.5 * mm
    y -= alto_rec + 3 * mm

    # Detalle
    cols = [m, m + 105 * mm, m + 125 * mm, m + 152 * mm, ancho - m]
    c.setFillColor(colors.HexColor("#DDDDDD"))
    c.rect(m, y - 7 * mm, ancho - 2 * m, 7 * mm, fill=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 8.5)
    for texto, x0 in zip(("Producto / Servicio", "Cantidad", "Precio Unit.", "Subtotal"), cols):
        c.drawString(x0 + 2 * mm, y - 4.8 * mm, texto)
    y -= 13 * mm
    c.setFont("Helvetica", 9)
    c.drawString(cols[0] + 2 * mm, y, d.descripcion[:70] or CONCEPTOS.get(d.concepto, ""))
    c.drawRightString(cols[2] - 4 * mm, y, "1,00")
    c.drawRightString(cols[3] - 3 * mm, y, pesos(d.importe))
    c.drawRightString(cols[4] - 3 * mm, y, pesos(d.importe))

    # Totales
    base = 62 * mm
    c.rect(m, base, ancho - 2 * m, 22 * mm)
    c.setFont("Helvetica-Bold", 10)
    for i, (etq, val) in enumerate(
        (("Subtotal: ", d.importe), ("Importe Otros Tributos: ", Decimal(0)), ("Importe Total: ", d.importe))
    ):
        yy = base + 16 * mm - i * 6 * mm
        c.drawRightString(ancho - m - 45 * mm, yy, etq)
        c.drawRightString(ancho - m - 4 * mm, yy, pesos(val))

    # QR y CAE
    lado = 32 * mm
    dibujar_qr(c, url_qr(d), m, m + 8 * mm, lado)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(m + lado + 6 * mm, m + 30 * mm, "ARCA")
    c.setFont("Helvetica-BoldOblique", 9)
    c.drawString(m + lado + 6 * mm, m + 24 * mm, "Comprobante Autorizado")
    c.setFont("Helvetica", 7)
    c.drawString(
        m + lado + 6 * mm,
        m + 19 * mm,
        "Esta Agencia no se responsabiliza por los datos ingresados en el detalle de la operación",
    )
    c.setFont("Helvetica-Bold", 10)
    c.drawRightString(ancho - m, m + 30 * mm, f"CAE N°: {d.cae}")
    c.drawRightString(ancho - m, m + 24 * mm, f"Fecha de Vto. de CAE: {fmt(d.cae_vto)}")
    c.setFont("Helvetica", 8)
    c.drawCentredString(ancho / 2, m, "Pág. 1/1")

    if d.homologacion:
        c.saveState()
        c.setFillColor(colors.red)
        c.setFillAlpha(0.18)
        c.setFont("Helvetica-Bold", 40)
        c.translate(ancho / 2, alto / 2)
        c.rotate(35)
        c.drawCentredString(0, 0, "HOMOLOGACIÓN")
        c.setFont("Helvetica-Bold", 22)
        c.drawCentredString(0, -12 * mm, "SIN VALIDEZ FISCAL")
        c.restoreState()

    c.showPage()
    c.save()
    return destino
