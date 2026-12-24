"""Reimprimir y descargar una factura en PDF.

- Si Clarita la emitió, se entrega el PDF original que quedó guardado (en disco o en la base).
- Si no hay PDF guardado (por ejemplo una factura traída de ARCA con el sincronizador), se vuelve a armar con los datos
  que ARCA tiene autorizados: mismo CAE, mismo número y mismo QR. Esa copia dice «DUPLICADO» para no pasar por el original.
- Las notas de crédito y de débito todavía no tienen PDF en Clarita.
"""
from __future__ import annotations

import re
import tempfile
import unicodedata
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from clarita import ficha, pdf, renglones

FACTURA_C = 11


class ReimpresionError(Exception):
    pass


def _fecha(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _original(cfg, f) -> bytes | None:
    ruta = Path(f["pdf"] or "").resolve() if f["pdf"] else None
    if ruta and ruta.is_file() and cfg.carpeta_pdf.resolve() in ruta.parents:
        return ruta.read_bytes()
    if f["pdf_datos"]:   # versión publicada: el PDF se guarda en la base, no en disco
        return bytes(f["pdf_datos"])
    return None


def _rearmar(cfg, db, f) -> bytes:
    if int(f["tipo_cbte"]) != FACTURA_C:
        raise ReimpresionError("Por ahora solo se pueden reimprimir facturas C. Las notas de crédito y de débito no tienen PDF en Clarita.")
    cliente = db.cliente(f["cliente_id"])
    emisor = ficha.emisor_actual(cfg, db)
    datos = pdf.DatosPDF(
        emisor_cuit=emisor.cuit, emisor_nombre=emisor.razon_social, emisor_domicilio=emisor.domicilio,
        emisor_condicion=emisor.condicion_iva, emisor_iibb=emisor.ingresos_brutos, emisor_inicio=emisor.inicio_actividades,
        punto_venta=int(f["punto_venta"]), numero=int(f["numero"]), fecha=_fecha(f["fecha"]), concepto=int(f["concepto"]),
        cliente_nombre=cliente.nombre, cliente_doc_tipo=cliente.doc_tipo,
        cliente_doc_nro=cliente.doc_nro if cliente.doc_tipo != 99 else 0,
        cliente_condicion=cliente.condicion_iva, cliente_domicilio=cliente.domicilio,
        descripcion=f["descripcion"] or "", importe=Decimal(str(f["importe"])),
        renglones=renglones.de_json(f["renglones"]),
        cae=str(f["cae"]), cae_vto=_fecha(f["cae_vto"]), homologacion=f["ambiente"] != "produccion", copia=True,
    )
    with tempfile.TemporaryDirectory() as tmp:
        return pdf.generar(datos, Path(tmp) / "factura.pdf").read_bytes()


def pdf_de_factura(cfg, db, f) -> bytes:
    return _original(cfg, f) or _rearmar(cfg, db, f)


def nombre_archivo(db, f) -> str:
    cliente = db.cliente(f["cliente_id"]).nombre
    n = f"Factura C {int(f['punto_venta']):05d}-{int(f['numero']):08d} - {cliente}"
    return re.sub(r"[\\/:*?\"<>|\r\n\t]+", " ", n).strip()[:120] + (" (prueba)" if f["ambiente"] != "produccion" else "") + ".pdf"


def cabecera_descarga(nombre: str, descargar: bool) -> str:
    """Content-Disposition con nombre en ASCII para los aparatos viejos y en UTF-8 para los que entienden tildes."""
    ascii_ = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode().replace('"', "")
    return f"{'attachment' if descargar else 'inline'}; filename=\"{ascii_}\"; filename*=UTF-8''{quote(nombre)}"
