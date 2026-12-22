"""Firma con una clave que NO sale de Google Cloud KMS.

El programa nunca tiene la clave privada: arma lo que hay que firmar (el pedido de certificado, el
login de ARCA), le manda a KMS solo el hash SHA-256 y recibe la firma. Si se apagan las credenciales
o la clave en Google, se corta todo al instante.

Todo se firma con RSA PKCS#1 v1.5 + SHA-256 (algoritmo `rsa-sign-pkcs1-2048-sha256` de KMS).
"""
from __future__ import annotations

import base64
import hashlib
import os
from datetime import datetime, timezone
from typing import Callable, Protocol

import requests
from asn1crypto import algos, cms, csr, keys, pem
from asn1crypto import x509 as ax509


class FirmaExterna(Protocol):
    def clave_publica_der(self) -> bytes:
        """Clave pública en formato SubjectPublicKeyInfo (DER)."""

    def firmar_digest(self, digest_sha256: bytes) -> bytes:
        """Firma RSA PKCS#1 v1.5 de un hash SHA-256 ya calculado."""


class FirmadorLocal:
    """Misma interfaz que KMS pero con una clave en memoria. Solo para pruebas."""

    def __init__(self, clave_privada):
        self._k = clave_privada

    def clave_publica_der(self) -> bytes:
        from cryptography.hazmat.primitives import serialization

        return self._k.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    def firmar_digest(self, digest_sha256: bytes) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, utils

        return self._k.sign(digest_sha256, padding.PKCS1v15(), utils.Prehashed(hashes.SHA256()))


class KMSError(Exception):
    pass


class FirmadorGoogleKMS:
    """Firma con una versión de clave de Cloud KMS.

    `version` es el nombre completo:
      projects/P/locations/L/keyRings/R/cryptoKeys/K/cryptoKeyVersions/1
    `token` es una función que devuelve un access token de Google (ver token_por_federacion).
    """

    API = "https://cloudkms.googleapis.com/v1/"

    def __init__(self, version: str, token: Callable[[], str], sesion=None):
        self.version = version.strip("/")
        self.token = token
        self.sesion = sesion or requests.Session()

    def _pedir(self, metodo: str, sufijo: str, cuerpo=None) -> dict:
        r = self.sesion.request(
            metodo,
            f"{self.API}{self.version}{sufijo}",
            json=cuerpo,
            headers={"Authorization": f"Bearer {self.token()}"},
            timeout=30,
        )
        if r.status_code >= 300:
            raise KMSError(f"Google KMS respondió {r.status_code}: {r.text[:300]}")
        return r.json()

    def deshabilitar(self) -> None:
        """Apaga esta versión de la clave: deja de firmar al instante. Reactivarla se hace a mano en Google."""
        self._pedir("PATCH", "?updateMask=state", {"state": "DISABLED"})

    def clave_publica_der(self) -> bytes:
        d = self._pedir("GET", "/publicKey")
        if "RSA" not in d.get("algorithm", "") or "SHA256" not in d["algorithm"]:
            raise KMSError(f"La clave de KMS tiene algoritmo {d.get('algorithm')}; hace falta RSA_SIGN_PKCS1_2048_SHA256.")
        return pem.unarmor(d["pem"].encode())[2]

    def firmar_digest(self, digest_sha256: bytes) -> bytes:
        d = self._pedir("POST", ":asymmetricSign", {"digest": {"sha256": base64.b64encode(digest_sha256).decode()}})
        return base64.b64decode(d["signature"])


def token_por_federacion(
    token_oidc: Callable[[], str], audiencia: str, cuenta_servicio: str, sesion=None
) -> Callable[[], str]:
    """Access token de Google a partir del token OIDC de Vercel, sin ninguna clave guardada.

    Vercel prueba quién es (token OIDC); Google lo cambia (STS) por un token de corta duración de una
    cuenta de servicio que SOLO puede firmar con esa clave. Si se borra la federación, se corta el acceso.
    """
    ses = sesion or requests.Session()
    cache: dict = {}

    def obtener() -> str:
        if cache.get("vence", 0) > datetime.now(timezone.utc).timestamp() + 60:
            return cache["token"]
        sts = ses.post(
            "https://sts.googleapis.com/v1/token",
            json={
                "grantType": "urn:ietf:params:oauth:grant-type:token-exchange",
                "audience": audiencia,
                "scope": "https://www.googleapis.com/auth/cloud-platform",
                "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
                "subjectToken": token_oidc(),
                "subjectTokenType": "urn:ietf:params:oauth:token-type:jwt",
            },
            timeout=30,
        )
        if sts.status_code >= 300:
            raise KMSError(f"Google rechazó la federación ({sts.status_code}): {sts.text[:300]}")
        imp = ses.post(
            f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{cuenta_servicio}:generateAccessToken",
            json={"scope": ["https://www.googleapis.com/auth/cloud-platform"], "lifetime": "600s"},
            headers={"Authorization": f"Bearer {sts.json()['access_token']}"},
            timeout=30,
        )
        if imp.status_code >= 300:
            raise KMSError(f"Google no dio permiso a la cuenta de servicio ({imp.status_code}): {imp.text[:300]}")
        cache["token"] = imp.json()["accessToken"]
        cache["vence"] = datetime.now(timezone.utc).timestamp() + 540
        return cache["token"]

    return obtener


def token_fijo_desde_entorno() -> str:
    """Para pruebas manuales: GOOGLE_ACCESS_TOKEN (por ejemplo, `gcloud auth print-access-token`)."""
    t = os.environ.get("GOOGLE_ACCESS_TOKEN", "")
    if not t:
        raise KMSError("Falta GOOGLE_ACCESS_TOKEN.")
    return t


# ---------------------------------------------------------------- armado de lo que se firma
_SHA256_RSA = {"algorithm": "sha256_rsa"}


def _nombre(campos: list[tuple[str, str]]) -> ax509.Name:
    """Nombre (DN) con los campos en el orden dado, igual que el pedido que arma `clarita certificado`."""
    rdns = [ax509.Name.build({tipo: valor}).chosen[0] for tipo, valor in campos]
    return ax509.Name(name="", value=ax509.RDNSequence(rdns))


def crear_csr(firma: FirmaExterna, cuit: int, razon_social: str, alias: str) -> str:
    """Pedido de certificado (CSR, PEM) cuya clave vive en KMS."""
    info = csr.CertificationRequestInfo(
        {
            "version": "v1",
            "subject": _nombre(
                [("country_name", "AR"), ("organization_name", razon_social), ("common_name", alias),
                 ("serial_number", f"CUIT {cuit}")]
            ),
            "subject_pk_info": keys.PublicKeyInfo.load(firma.clave_publica_der()),
            "attributes": [],
        }
    )
    firma_der = firma.firmar_digest(hashlib.sha256(info.dump()).digest())
    req = csr.CertificationRequest(
        {"certification_request_info": info, "signature_algorithm": _SHA256_RSA, "signature": firma_der}
    )
    return pem.armor("CERTIFICATE REQUEST", req.dump()).decode()


def certificado_coincide(cert_pem: bytes, firma: FirmaExterna) -> bool:
    """¿El certificado que dio ARCA es el de la clave guardada en KMS?"""
    _, _, der = pem.unarmor(cert_pem)
    c = ax509.Certificate.load(der)
    return c["tbs_certificate"]["subject_public_key_info"].dump() == firma.clave_publica_der()


def firmar_cms(tra: bytes, cert_pem: bytes, firma: FirmaExterna) -> str:
    """Firma el TRA en CMS (PKCS#7, con el contenido adentro) y lo devuelve en base64."""
    _, _, der = pem.unarmor(cert_pem)
    cert = ax509.Certificate.load(der)
    atributos = cms.CMSAttributes(
        [
            cms.CMSAttribute({"type": "content_type", "values": ["data"]}),
            cms.CMSAttribute({"type": "signing_time", "values": [cms.Time({"utc_time": datetime.now(timezone.utc)})]}),
            cms.CMSAttribute({"type": "message_digest", "values": [hashlib.sha256(tra).digest()]}),
        ]
    )
    # La firma se hace sobre los atributos codificados como SET (así lo exige CMS).
    firma_der = firma.firmar_digest(hashlib.sha256(atributos.dump()).digest())
    firmante = cms.SignerInfo(
        {
            "version": "v1",
            "sid": cms.SignerIdentifier(
                {
                    "issuer_and_serial_number": cms.IssuerAndSerialNumber(
                        {"issuer": cert.issuer, "serial_number": cert.serial_number}
                    )
                }
            ),
            "digest_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
            "signed_attrs": atributos,
            "signature_algorithm": algos.SignedDigestAlgorithm({"algorithm": "rsassa_pkcs1v15"}),
            "signature": firma_der,
        }
    )
    datos = cms.SignedData(
        {
            "version": "v1",
            "digest_algorithms": [algos.DigestAlgorithm({"algorithm": "sha256"})],
            "encap_content_info": {"content_type": "data", "content": tra},
            "certificates": [cms.CertificateChoices({"certificate": cert})],
            "signer_infos": [firmante],
        }
    )
    return base64.b64encode(cms.ContentInfo({"content_type": "signed_data", "content": datos}).dump()).decode("ascii")
