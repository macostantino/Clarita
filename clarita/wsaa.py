"""WSAA: autenticación con certificado ante ARCA. Obtiene y guarda el Ticket de Acceso (TA)."""
from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7

URLS = {
    "homologacion": "https://wsaahomo.afip.gov.ar/ws/services/LoginCms",
    "produccion": "https://wsaa.afip.gov.ar/ws/services/LoginCms",
}
ART = timezone(timedelta(hours=-3))


class WSAAError(Exception):
    pass


@dataclass
class Ticket:
    token: str
    sign: str
    vence: datetime

    def vigente(self, margen_min: int = 10) -> bool:
        return datetime.now(ART) + timedelta(minutes=margen_min) < self.vence


def crear_tra(servicio: str, ahora: datetime | None = None) -> bytes:
    ahora = ahora or datetime.now(ART)
    desde = (ahora - timedelta(minutes=10)).isoformat(timespec="seconds")
    hasta = (ahora + timedelta(hours=12)).isoformat(timespec="seconds")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<loginTicketRequest version="1.0"><header>'
        f"<uniqueId>{int(time.time())}</uniqueId>"
        f"<generationTime>{desde}</generationTime>"
        f"<expirationTime>{hasta}</expirationTime>"
        f"</header><service>{escape(servicio)}</service></loginTicketRequest>"
    ).encode("utf-8")


def firmar_tra(tra: bytes, cert_pem: bytes, clave_pem: bytes) -> str:
    """Firma el TRA en CMS (PKCS#7, con el contenido adentro) y lo devuelve en base64."""
    cert = x509.load_pem_x509_certificate(cert_pem)
    clave = serialization.load_pem_private_key(clave_pem, password=None)
    cms = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(tra)
        .add_signer(cert, clave, hashes.SHA256())
        .sign(serialization.Encoding.DER, [])
    )
    return base64.b64encode(cms).decode("ascii")


def _sobre_login(cms_b64: str) -> str:
    return (
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
        'xmlns:wsaa="http://wsaa.view.sua.dvadac.desein.afip.gov">'
        "<soapenv:Header/><soapenv:Body><wsaa:loginCms>"
        f"<wsaa:in0>{cms_b64}</wsaa:in0>"
        "</wsaa:loginCms></soapenv:Body></soapenv:Envelope>"
    )


def parsear_respuesta(xml_soap: str) -> Ticket:
    raiz = ET.fromstring(xml_soap)
    falla = next((e for e in raiz.iter() if e.tag.endswith("Fault")), None)
    if falla is not None:
        msg = next((e.text for e in falla.iter() if e.tag.endswith("faultstring")), "error desconocido")
        raise WSAAError(f"WSAA rechazó el pedido: {msg}")
    ret = next((e for e in raiz.iter() if e.tag.endswith("loginCmsReturn")), None)
    if ret is None or not ret.text:
        raise WSAAError("Respuesta de WSAA sin loginCmsReturn.")
    ta = ET.fromstring(ret.text.encode("utf-8"))
    return Ticket(
        token=ta.findtext("credentials/token"),
        sign=ta.findtext("credentials/sign"),
        vence=datetime.fromisoformat(ta.findtext("header/expirationTime")),
    )


class FirmadorArchivo:
    """Firma con la clave privada guardada en un archivo (modo local)."""

    def __init__(self, certificado: Path, clave: Path):
        self.certificado, self.clave = Path(certificado), Path(clave)

    def firmar_cms(self, tra: bytes) -> str:
        for archivo in (self.certificado, self.clave):
            if not archivo.exists():
                raise WSAAError(f"No encuentro {archivo}. Revisá [arca] en config.ini.")
        return firmar_tra(tra, self.certificado.read_bytes(), self.clave.read_bytes())


class FirmadorKMSCert:
    """Firma con una clave que vive en Google Cloud KMS; el certificado (público) viene de ARCA."""

    def __init__(self, certificado_pem: bytes, firma):
        self.certificado_pem, self.firma = certificado_pem, firma

    def firmar_cms(self, tra: bytes) -> str:
        from clarita import kms

        return kms.firmar_cms(tra, self.certificado_pem, self.firma)


class WSAA:
    def __init__(self, ambiente: str, certificado: Path, clave: Path, carpeta_cache: Path, sesion=None, firmador=None, almacen=None):
        self.url = URLS[ambiente]
        self.ambiente = ambiente
        self.certificado = Path(certificado)
        self.clave = Path(clave)
        self.carpeta_cache = Path(carpeta_cache)
        self.sesion = sesion or requests.Session()
        self.firmador = firmador or FirmadorArchivo(self.certificado, self.clave)
        self.almacen = almacen  # None = archivo en disco; en la nube, la base de datos

    def _cache(self, servicio: str) -> Path:
        return self.carpeta_cache / f"ta_{servicio}_{self.ambiente}.json"

    def ticket(self, servicio: str = "wsfe") -> Ticket:
        cache = self._cache(servicio)
        clave_db = f"ta:{self.ambiente}:{servicio}"
        crudo = self.almacen.leer(clave_db) if self.almacen else (cache.read_text() if cache.exists() else None)
        if crudo:
            d = json.loads(crudo)
            t = Ticket(d["token"], d["sign"], datetime.fromisoformat(d["vence"]))
            if t.vigente():
                return t
        cms = self.firmador.firmar_cms(crear_tra(servicio))
        resp = self.sesion.post(
            self.url,
            data=_sobre_login(cms).encode("utf-8"),
            headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""'},
            timeout=60,
        )
        t = parsear_respuesta(resp.text)
        nuevo = json.dumps({"token": t.token, "sign": t.sign, "vence": t.vence.isoformat()})
        if self.almacen:
            self.almacen.escribir(clave_db, nuevo)
            return t
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(nuevo)
        try:
            cache.chmod(0o600)
        except OSError:
            pass
        return t


class AlmacenDB:
    """Guarda los tickets de ARCA en la base (la nube no tiene disco permanente)."""

    def __init__(self, db):
        self.db = db

    def leer(self, clave: str):
        return self.db.sistema_get(clave)

    def escribir(self, clave: str, valor: str) -> None:
        self.db.sistema_set(clave, valor)
