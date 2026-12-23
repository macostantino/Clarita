"""Lee una factura de ARCA en PDF (p. ej. de «Comprobantes en línea») y saca los datos del cliente.

No guarda nada: propone los datos para que los revises en «Clientes».
"""
from __future__ import annotations

import io
import re
import unicodedata

from pypdf import PdfReader

from clarita import tablas

MAX_BYTES = 2 * 1024 * 1024


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t)
    return " ".join("".join(c for c in t if not unicodedata.combining(c)).lower().split())


def _clave_iva(texto: str) -> str:
    """La clave de la condición frente al IVA, o "" si no se reconoce (la elegís a mano)."""
    buscado = _norm(texto).removeprefix("iva ")
    for clave, (_, descripcion) in tablas.CONDICIONES_IVA.items():
        if buscado == _norm(descripcion).removeprefix("iva "):
            return clave
    return ""


def _texto(datos: bytes) -> str:
    if len(datos) > MAX_BYTES:
        raise ValueError("El PDF es demasiado grande (máximo 2 MB).")
    try:
        return PdfReader(io.BytesIO(datos)).pages[0].extract_text(extraction_mode="layout")
    except Exception as exc:
        raise ValueError("No pude leer el archivo. ¿Es el PDF de la factura?") from exc


def datos_cliente(datos: bytes, cuit_emisor: int) -> dict:
    """{nombre, tipo, numero, iva, domicilio} del cliente al que le hiciste la factura."""
    lineas = _texto(datos).splitlines()
    texto = "\n".join(lineas)
    cliente = re.search(r"(CUIT|CUIL|DNI):[ \t]*(\d{7,11})[ \t]+Apellido y Nombre / Razón Social:[ \t]*(\S.*)", texto)
    if not cliente:
        raise ValueError("No encontré los datos del cliente. Tiene que ser el PDF de una factura de ARCA "
                         "(no una foto ni un escaneo), con el cliente identificado.")
    tipo, numero, nombre = cliente.group(1).lower(), cliente.group(2), " ".join(cliente.group(3).split())

    emisor = re.search(r"(?<!\S)CUIT:[ \t]*(\d{11})", texto[: cliente.start()])
    if not emisor or int(emisor.group(1)) != int(cuit_emisor):
        raise ValueError("Esa factura no la emitiste vos (el CUIT del emisor no es el de tu ficha).")

    iva, domicilio = "", ""
    for i, linea in enumerate(lineas):
        m = re.search(r"Condición frente al IVA:[ \t]*(.*?)[ \t]{2,}Domicilio:(.*)", linea)
        if not m:
            continue
        iva = _clave_iva(m.group(1))
        partes = [m.group(2)]
        for sigue in lineas[i + 1:]:   # un domicilio largo continúa en los renglones de abajo
            if "Condición de venta" in sigue:
                break
            partes.append(sigue)
        domicilio = " ".join(" ".join(partes).split())
        break
    return {"nombre": nombre, "tipo": tipo, "numero": numero, "iva": iva, "domicilio": domicilio}
