"""Pruebas sin conexión a ARCA (respuestas simuladas)."""
from __future__ import annotations

import base64
import json
import re
import subprocess
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from clarita import cli, pdf, tablas
from clarita.config import cargar
from clarita.db import DB
from clarita.facturador import Facturador, parsear_monto
from clarita.wsaa import WSAA, crear_tra, firmar_tra, parsear_respuesta
from clarita.wsfe import WSFE, PedidoFactura, WSFEError, detalle_xml

ART = timezone(timedelta(hours=-3))


class Resp:
    def __init__(self, texto: str):
        self.text = texto
        self.content = texto.encode()


class SesionFalsa:
    """Imita a ARCA: WSAA + WSFE."""

    def __init__(self, rechazar=False):
        self.ultimo = 41
        self.pedidos: list[tuple[str, str]] = []
        self.rechazar = rechazar

    def post(self, url, data, headers, timeout):
        cuerpo = data.decode()
        self.pedidos.append((headers.get("SOAPAction", ""), cuerpo))
        if "LoginCms" in url:
            vence = (datetime.now(ART) + timedelta(hours=12)).isoformat()
            ta = (
                "<loginTicketResponse><header><expirationTime>" + vence + "</expirationTime></header>"
                "<credentials><token>TOK</token><sign>SIG</sign></credentials></loginTicketResponse>"
            )
            ta = ta.replace("<", "&lt;").replace(">", "&gt;")
            return Resp(
                '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body>'
                f"<loginCmsResponse><loginCmsReturn>{ta}</loginCmsReturn></loginCmsResponse>"
                "</soapenv:Body></soapenv:Envelope>"
            )
        if "FECompUltimoAutorizado" in headers["SOAPAction"]:
            return Resp(_sobre("FECompUltimoAutorizado", f"<PtoVta>3</PtoVta><CbteTipo>11</CbteTipo><CbteNro>{self.ultimo}</CbteNro>"))
        if "FECAESolicitar" in headers["SOAPAction"]:
            nro = re.search(r"<ar:CbteDesde>(\d+)<", cuerpo).group(1)
            if self.rechazar:
                det = (
                    f"<FECAEDetResponse><Resultado>R</Resultado><CbteDesde>{nro}</CbteDesde><CAE></CAE>"
                    "<Observaciones><Obs><Code>10246</Code><Msg>Falta CondicionIVAReceptorId</Msg></Obs></Observaciones>"
                    "</FECAEDetResponse>"
                )
            else:
                self.ultimo = int(nro)
                det = (
                    f"<FECAEDetResponse><Resultado>A</Resultado><CbteDesde>{nro}</CbteDesde>"
                    "<CAE>76123456789012</CAE><CAEFchVto>20270101</CAEFchVto></FECAEDetResponse>"
                )
            return Resp(_sobre("FECAESolicitar", f"<FeCabResp><Resultado>{'R' if self.rechazar else 'A'}</Resultado></FeCabResp><FeDetResp>{det}</FeDetResp>"))
        raise AssertionError("pedido inesperado " + headers["SOAPAction"])


def _sobre(metodo, interior):
    return (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        f'<{metodo}Response xmlns="http://ar.gov.afip.dif.FEV1/"><{metodo}Result>{interior}</{metodo}Result>'
        f"</{metodo}Response></soap:Body></soap:Envelope>"
    )


def _cert(tmp: Path):
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    ahora = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(nombre)
        .issuer_name(nombre)
        .public_key(clave.public_key())
        .serial_number(1)
        .not_valid_before(ahora - timedelta(days=1))
        .not_valid_after(ahora + timedelta(days=30))
        .sign(clave, hashes.SHA256())
    )
    (tmp / "certs").mkdir()
    (tmp / "certs/clarita.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp / "certs/clarita.key").write_bytes(
        clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


@pytest.fixture
def entorno(tmp_path):
    ejemplo = Path(__file__).resolve().parents[1] / "config.example.ini"
    texto = ejemplo.read_text(encoding="utf-8").replace("punto_venta = 1", "punto_venta = 3")
    (tmp_path / "config.ini").write_text(texto, encoding="utf-8")
    _cert(tmp_path)
    return tmp_path


def test_cuit():
    assert tablas.validar_cuit("20-12345678-6")
    assert not tablas.validar_cuit("20-12345678-5")
    assert tablas.validar_cuit("30500010912")


@pytest.mark.parametrize(
    "texto,esperado",
    [("150000", "150000.00"), ("150.000", "150000.00"), ("150.000,50", "150000.50"), ("$ 1.234,5", "1234.50"), ("99.9", "99.90")],
)
def test_montos(texto, esperado):
    assert parsear_monto(texto) == Decimal(esperado)


def test_firma_cms_valida(entorno):
    tra = crear_tra("wsfe")
    cms = firmar_tra(tra, (entorno / "certs/clarita.crt").read_bytes(), (entorno / "certs/clarita.key").read_bytes())
    der = entorno / "tra.cms"
    der.write_bytes(base64.b64decode(cms))
    out = subprocess.run(
        ["openssl", "smime", "-verify", "-inform", "DER", "-in", str(der), "-noverify"],
        capture_output=True,
    )
    assert out.returncode == 0, out.stderr
    assert b"<service>wsfe</service>" in out.stdout


def test_wsaa_error():
    from clarita.wsaa import WSAAError

    falla = (
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body>'
        "<soapenv:Fault><faultcode>ns1:cms.cert.untrusted</faultcode><faultstring>Certificado no emitido por AC de confianza</faultstring></soapenv:Fault>"
        "</soapenv:Body></soapenv:Envelope>"
    )
    with pytest.raises(WSAAError, match="AC de confianza"):
        parsear_respuesta(falla)


def test_detalle_factura_c():
    p = PedidoFactura(3, 42, date(2026, 12, 21), 2, 96, 30123456, 5, Decimal("1500"), date(2026, 12, 1), date(2026, 12, 21), date(2026, 12, 31))
    x = detalle_xml(p)
    assert "<ar:ImpTotal>1500.00</ar:ImpTotal>" in x and "<ar:ImpNeto>1500.00</ar:ImpNeto>" in x
    assert "<ar:ImpIVA>0.00</ar:ImpIVA>" in x and "<ar:Iva>" not in x
    assert "<ar:CondicionIVAReceptorId>5</ar:CondicionIVAReceptorId>" in x
    assert x.index("MonCotiz") < x.index("CondicionIVAReceptorId")
    assert "<ar:FchServDesde>20261201</ar:FchServDesde>" in x


def test_facturar_completo(entorno):
    cfg = cargar(entorno / "config.ini")
    sesion = SesionFalsa()
    wsaa = WSAA(cfg.ambiente, cfg.certificado, cfg.clave, cfg.carpeta_datos, sesion)
    f = Facturador(cfg, wsfe=WSFE(cfg.ambiente, cfg.emisor.cuit, wsaa, sesion))
    f.db.agregar_cliente("José Pérez", 96, 30123456, 5, "jose@example.com")
    r = f.facturar("jose perez", "150.000", fecha=date(2026, 12, 21))
    assert r.numero == 42 and r.cae == "76123456789012"
    assert r.pdf.exists() and r.pdf.read_bytes()[:4] == b"%PDF"
    assert f.db.facturas()[0]["numero"] == 42
    # El ticket se reutiliza: un solo login
    assert sum(1 for a, _ in sesion.pedidos if a == '""') == 1
    f.facturar("#1", 1000)
    assert sum(1 for a, _ in sesion.pedidos if a == '""') == 1
    assert f.db.facturas()[0]["numero"] == 43


def test_rechazo(entorno):
    cfg = cargar(entorno / "config.ini")
    sesion = SesionFalsa(rechazar=True)
    wsaa = WSAA(cfg.ambiente, cfg.certificado, cfg.clave, cfg.carpeta_datos, sesion)
    f = Facturador(cfg, wsfe=WSFE(cfg.ambiente, cfg.emisor.cuit, wsaa, sesion))
    f.db.agregar_cliente("Acme SA", 80, 30500010912, 1)
    with pytest.raises(WSFEError, match="10246"):
        f.facturar("acme", 5000)
    assert f.db.facturas() == []


def test_qr():
    d = pdf.DatosPDF(20123456786, "X", "Y", "Monotributo", "", "", 3, 42, date(2026, 12, 21), 2, "Juan", 96, 30123456, 5, None, "Serv", Decimal("1500.00"), "76123456789012", date(2027, 1, 1))
    u = urlparse(pdf.url_qr(d))
    assert u.netloc == "www.afip.gob.ar" and u.path == "/fe/qr/"
    datos = json.loads(base64.b64decode(parse_qs(u.query)["p"][0]))
    assert datos["ver"] == 1 and datos["tipoCmp"] == 11 and datos["codAut"] == 76123456789012
    assert datos["fecha"] == "2026-12-21" and datos["tipoCodAut"] == "E"


def test_busqueda_ambigua():
    db = DB(":memory:")
    db.agregar_cliente("Juan Pérez", 96, 1, 5)
    db.agregar_cliente("Juan Gómez", 96, 2, 5)
    with pytest.raises(LookupError, match="varios"):
        db.buscar_cliente("juan")
    assert db.buscar_cliente("gomez").doc_nro == 2


def test_cli_clientes(entorno, capsys):
    cfg = str(entorno / "config.ini")
    assert cli.main(["--config", cfg, "cliente", "agregar", "Acme SA", "--cuit", "30-50001091-2", "--iva", "ri"]) == 0
    assert cli.main(["--config", cfg, "cliente", "agregar", "Mal", "--cuit", "30-50001091-3", "--iva", "ri"]) == 1
    assert cli.main(["--config", cfg, "cliente", "listar"]) == 0
    assert "Acme SA" in capsys.readouterr().out


def test_config_database_url(entorno, monkeypatch):
    from clarita.config import cargar

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert cargar(entorno / "config.ini").database_url == ""
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db?sslmode=require")
    assert cargar(entorno / "config.ini").destino_db.startswith("postgresql://")
