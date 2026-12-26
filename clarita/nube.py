"""Arma Clarita para la nube (Vercel): todo sale de variables de entorno, la base es Postgres (Neon),
el acceso es por passkey y la clave de ARCA vive en Google Cloud KMS."""
from __future__ import annotations

import os
from urllib.parse import urlparse

import requests
from flask import request

from clarita import config, kms, web
from clarita.auth import Acceso
from clarita.db import DB
from clarita.facturador import Facturador
from clarita.wsaa import WSAA, AlmacenDB, FirmadorKMSCert
from clarita.wsfe import WSFE


def _token_oidc() -> str:
    """Token que Vercel le da a cada pedido para probar quién es (no hay ninguna clave guardada)."""
    try:
        tok = request.headers.get("x-vercel-oidc-token")
    except RuntimeError:  # fuera de un pedido
        tok = None
    tok = tok or os.environ.get("VERCEL_OIDC_TOKEN", "")
    if not tok:
        raise kms.KMSError("No llegó el token OIDC de Vercel (activá «Secure Backend Access with OIDC» en el proyecto).")
    return tok


def crear_aplicacion(env=None, sesion=None, db=None):
    env = os.environ if env is None else env
    cfg, extra = config.desde_entorno(env)
    db = db or DB(cfg.database_url)
    sesion = sesion or requests.Session()
    firma = None
    if extra["kms"]:
        k = extra["kms"]
        token = kms.token_por_federacion(_token_oidc, k["audiencia"], k["cuenta"], sesion)
        firma = kms.FirmadorGoogleKMS(k["version"], token, sesion)
        firmador = FirmadorKMSCert(k["cert"].replace("\\n", "\n").encode(), firma)
        wsaa = WSAA(cfg.ambiente, cfg.certificado, cfg.clave, cfg.carpeta_datos, sesion, firmador, AlmacenDB(db))
    else:  # solo homologación (config.desde_entorno lo exige)
        wsaa = WSAA(cfg.ambiente, cfg.certificado, cfg.clave, cfg.carpeta_datos, sesion, almacen=AlmacenDB(db))
    fact = Facturador(cfg, db, WSFE(cfg.ambiente, cfg.emisor.cuit, wsaa, sesion))
    host = urlparse(extra["origen"]).hostname
    acceso = Acceso(db, rp_id=host, origen=extra["origen"], nombre="Clarita", clave_alta=extra["clave_alta"], secreto=extra["secreto"])
    return web.crear_app(cfg, db, fact, kms=firma, acceso=acceso, origen=extra["origen"], cron_secreto=extra["cron_secreto"],
                         conector=extra["conector"])
