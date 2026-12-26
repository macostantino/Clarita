"""Página web local de Clarita: escribís "facturale 50.000 a pedro" y se encarga.

Corre solo en tu computadora (127.0.0.1), no se ve desde la red. Aun así se protege:
- solo acepta pedidos cuyo Host sea 127.0.0.1/localhost (contra DNS rebinding),
- todo POST exige un token al azar que genera cada arranque (contra páginas ajenas que intenten
  mandarle órdenes a tu navegador),
- emitir una factura exige confirmar el pedido (código por mail; en homologación, botón).
"""
from __future__ import annotations

import base64
import csv
import io
import re
import secrets
import threading
import webbrowser
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from urllib.parse import urlparse

from flask import Flask, Response, abort, jsonify, request, send_file

from clarita.auth import AuthError
from clarita.ficha import FichaError
from clarita import agenda, avisos, conector as conector_mcp, emergencia, ficha, ia, leer_factura, monotributo, panico, pedidos, reimpresion, reloj, sincronizador, tablas
from clarita.facturador import parsear_monto
from clarita.interprete import interpretar
from clarita import renglones as detalle_renglones
from clarita.pedidos import PedidoError
from clarita import pdf as pdf_factura
from clarita.tablas import CONDICION_POR_CODIGO, TIPOS_DOC_NOMBRE

HTML = Path(__file__).with_name("static") / "index.html"
HTML_EMERGENCIA = Path(__file__).with_name("static") / "emergencia.html"
ICONO = HTML.with_name("icono-180.png")
CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'"
)


def _documento(tipo: str, numero: str) -> tuple[int, int]:
    n = re.sub(r"[.\-\s]", "", numero or "")
    if tipo in ("cuit", "cuil"):
        if not tablas.validar_cuit(n):
            raise ValueError(f"El {tipo.upper()} {numero} no es válido.")
        return tablas.TIPOS_DOC[tipo.upper()], int(n)
    if tipo == "dni":
        if not n.isdigit() or not 6 <= len(n) <= 8:
            raise ValueError(f"El DNI {numero} no es válido.")
        return tablas.TIPOS_DOC["DNI"], int(n)
    return tablas.TIPOS_DOC["SIN_IDENTIFICAR"], 0


def _clave_tipo(codigo: int) -> str:
    return {80: "cuit", 86: "cuil", 96: "dni"}.get(codigo, "sin_doc")


def _clave_iva(codigo: int) -> str:
    return next((k for k, (cod, _) in tablas.CONDICIONES_IVA.items() if cod == codigo), "")


def _pv_json(p) -> dict:
    return {
        "numero": p["numero"],
        "ambiente": p["ambiente"],
        "actividad_codigo": p["actividad_codigo"] or "",
        "actividad_nombre": p["actividad_nombre"] or "",
        "alias": p["alias"] or "",
        "predeterminado": bool(p["predeterminado"]),
    }


def _ficha_json(cfg, db) -> dict:
    ficha.sembrar(cfg, db)
    e = db.emisor()
    return {
        "cuit": str(e["cuit"]),
        "razon_social": e["razon_social"],
        "domicilio": e["domicilio"],
        "condicion_iva": e["condicion_iva"],
        "ingresos_brutos": e["ingresos_brutos"],
        "inicio_actividades": e["inicio_actividades"],
        "categoria": e["categoria"],
        "ambiente": cfg.ambiente,
        "puntos_venta": [_pv_json(p) for p in db.puntos_venta()],
    }


def _importe(texto) -> Decimal:
    """«39.841.400», «4.500.000,50», «-1620000» o «1234.56» → Decimal; negativo para notas de crédito."""
    t = str(texto).strip().replace(" ", "").replace("$", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif t.count(".") > 1 or (t.count(".") == 1 and len(t.split(".")[1]) == 3):
        t = t.replace(".", "")
    try:
        return Decimal(t)
    except Exception as exc:
        raise ValueError("El importe no es un número (usá negativo para una nota de crédito).") from exc


def _limites_json(cfg, db) -> dict:
    ficha.sembrar(cfg, db)
    hoy = reloj.hoy()
    # Cuenta la facturación REAL: facturas de producción de Clarita + ajustes cargados a mano.
    sit, escala = monotributo.situacion_actual(db, hoy)
    sit.update(
        ajustes=[{"id": a["id"], "mes": a["mes"], "importe": str(a["importe"]), "nota": a["nota"] or ""} for a in db.ajustes()],
        ambiente=cfg.ambiente,
        sync=sincronizador.estado(db),
        topes=escala["topes"],
        escala_editada=escala["editada"],
        actualizada=escala["actualizada"],
        escala_estado=monotributo.estado_escala(escala, hoy),
        umbrales={"verde_hasta": monotributo.VERDE_HASTA, "amarillo_hasta": monotributo.AMARILLO_HASTA},
    )
    return sit


def _resumen_json(db, cfg, desde: date, hasta: date, cliente_texto: str | None, cliente_ids: list | None = None) -> dict:
    """Con clientes elegidos de la lista (ids) filtra por ellos; con texto, por todos los que coincidan (búsqueda aproximada)."""
    ids, filtro = None, None
    if cliente_ids:
        if len(cliente_ids) > 200:
            raise ValueError("Elegiste demasiados clientes.")
        ids = [db.cliente(int(i)).id for i in cliente_ids]
    elif cliente_texto:
        encontrados = db.buscar_clientes(cliente_texto)
        if not encontrados:
            raise LookupError(f"No encontré ningún cliente que coincida con '{cliente_texto}'.")
        ids = [c.id for c in encontrados]
        if len(encontrados) > 1:
            filtro = f"{len(encontrados)} clientes coinciden con «{cliente_texto}»"
    r = db.resumen(desde.isoformat(), hasta.isoformat(), cfg.ambiente, cliente_ids=ids)
    return {
        "filtro": filtro,
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "cantidad": r["cantidad"],
        "total": str(r["total"]),
        "por_cliente": [{**f, "total": str(f["total"])} for f in r["por_cliente"]],
        "facturas": [
            {
                "id": f["id"], "fecha": str(f["fecha"]), "numero": f"{f['punto_venta']:05d}-{f['numero']:08d}",
                "cliente": f["cliente"], "importe": str(f["importe"]), "detalle": f["descripcion"] or "",
                "origen": f["origen"], "tipo": f["tipo_cbte"],
            }
            for f in db.facturas_entre(desde.isoformat(), hasta.isoformat(), cfg.ambiente, cliente_ids=ids)
        ],
    }


COOKIE = "clarita_sesion"
RUTAS_ABIERTAS = {"/", "/apple-touch-icon.png", "/emergencia", "/api/emergencia/activar", "/api/auth/estado", "/api/auth/registro/opciones", "/api/auth/registro/verificar",
                  "/api/auth/login/opciones", "/api/auth/login/verificar",
                  "/api/auth/totp/alta", "/api/auth/totp/confirmar", "/api/auth/totp/login"}


def crear_app(cfg, db, fact, puerto: int = 8765, kms=None, acceso=None, origen: str = "", cron_secreto: str = "",
              conector: bool = False) -> Flask:
    """`acceso` (passkeys) activa el modo publicado: sin sesión no se ve ni se hace nada."""
    app = Flask(__name__)
    token = secrets.token_urlsafe(32)
    nube = acceso is not None
    hosts = {urlparse(origen).netloc} if nube else {f"127.0.0.1:{puerto}", f"localhost:{puerto}"}
    seguro = origen.startswith("https://")

    def cookie():
        return request.cookies.get(COOKIE)

    def de_donde() -> str:
        return (request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0].strip())[:64]

    @app.before_request
    def proteger():
        if request.host not in hosts:
            abort(403)
        try:
            db.revivir()
        except Exception:
            return jsonify(error="La base de datos no responde. Probá de nuevo en unos segundos."), 503
        if nube and request.path in ("/api/cron/agenda", "/api/cron/avisos"):
            return  # tiene su propia clave (CRON_SECRET)
        if nube and conector and request.path in conector_mcp.RUTAS_SIN_SESION:
            return  # OAuth y token propios (ver conector.py)
        if nube and request.path not in RUTAS_ABIERTAS:
            if not acceso.sesion_valida(cookie()):
                return jsonify(error="auth"), 401
        if request.method == "POST":
            if nube:
                # SameSite=Strict ya frena otras páginas; esto es la segunda barrera.
                if request.headers.get("X-Clarita") != "1" or request.headers.get("Origin", origen) != origen:
                    abort(403)
            elif not secrets.compare_digest(request.headers.get("X-Token", ""), token):
                abort(403)
            if not request.is_json:
                abort(415)
            # Bloqueada: lo único que se acepta es repetir el pánico.
            if db.bloqueado() and request.path not in ("/api/panico", "/api/emergencia/activar"):
                return jsonify(error=f"Clarita está bloqueada ({db.bloqueado()}). Hay que desbloquearla fuera de la página."), 423

    @app.after_request
    def cabeceras(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Content-Security-Policy"] = CSP
        if seguro:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        return resp

    def api(fn):
        """Convierte los errores esperables en mensajes claros para la pantalla."""

        def envoltura(*a, **k):
            try:
                return jsonify(fn(*a, **k))
            except (ValueError, LookupError, PedidoError) as exc:
                return jsonify(error=str(exc)), 400
            except Exception as exc:  # ARCA, red, mail...
                return jsonify(error=f"{type(exc).__name__}: {exc}"), 500

        envoltura.__name__ = fn.__name__
        return envoltura

    @app.get("/apple-touch-icon.png")   # el iPhone lo pide al agregar a la pantalla de inicio, sin sesión
    def icono():
        return send_file(ICONO, mimetype="image/png")

    @app.get("/")
    def inicio():
        return Response(HTML.read_text(encoding="utf-8").replace("__TOKEN__", "nube" if nube else token), mimetype="text/html")

    @app.get("/api/meta")
    @api
    def meta():
        return {
            "ambiente": cfg.ambiente,
            "confirmacion": cfg.seguridad.confirmacion,
            "emisor": ficha.emisor_actual(cfg, db).razon_social,
            "puntos_venta": [_pv_json(p) for p in db.puntos_venta(cfg.ambiente)],
            "condiciones": [{"clave": k, "nombre": v[1]} for k, v in tablas.CONDICIONES_IVA.items()],
            "hoy": reloj.hoy().isoformat(),
            "bloqueado": db.bloqueado(),
            "kms": kms is not None,
            "ia": ia.disponible(),
        }

    if nube:
        def _respuesta_sesion(tok, extra=None):
            r = jsonify({"ok": True, **(extra or {})})
            r.set_cookie(COOKIE, tok, max_age=12 * 3600, httponly=True, secure=seguro, samesite="Strict", path="/")
            return r

        def _auth(fn):
            def envoltura(*a, **k):
                try:
                    return fn(*a, **k)
                except AuthError as exc:
                    return jsonify(error=str(exc)), exc.codigo
                except (ValueError, KeyError) as exc:
                    return jsonify(error=f"Pedido inválido: {exc}"), 400

            envoltura.__name__ = fn.__name__
            return envoltura

        @app.get("/api/auth/estado")
        @_auth
        def auth_estado():
            return jsonify(acceso.estado(cookie()))

        @app.post("/api/auth/registro/opciones")
        @_auth
        def auth_registro_opciones():
            d = request.json or {}
            return jsonify(acceso.opciones_registro(cookie(), str(d.get("clave", "")), de_donde()))

        @app.post("/api/auth/registro/verificar")
        @_auth
        def auth_registro_verificar():
            d = request.json or {}
            tok = acceso.verificar_registro(cookie(), d["desafio"], d["credencial"], str(d.get("nombre", "")), de_donde(),
                                            request.headers.get("User-Agent", ""))
            return _respuesta_sesion(tok) if tok else jsonify({"ok": True})

        @app.post("/api/auth/login/opciones")
        @_auth
        def auth_login_opciones():
            return jsonify(acceso.opciones_login(de_donde()))

        @app.post("/api/auth/login/verificar")
        @_auth
        def auth_login_verificar():
            d = request.json or {}
            return _respuesta_sesion(acceso.verificar_login(d["desafio"], d["credencial"], de_donde(), request.headers.get("User-Agent", "")))

        @app.post("/api/auth/totp/alta")
        @_auth
        def auth_totp_alta():
            d = request.json or {}
            r = jsonify(acceso.totp_iniciar_alta(cookie(), str(d.get("clave", "")), de_donde()))
            r.headers["Cache-Control"] = "no-store"
            return r

        @app.post("/api/auth/totp/confirmar")
        @_auth
        def auth_totp_confirmar():
            d = request.json or {}
            tok = acceso.totp_confirmar_alta(cookie(), str(d["desafio"]), str(d.get("codigo", "")), de_donde(), request.headers.get("User-Agent", ""),
                                             str(d.get("nombre", "")))
            return _respuesta_sesion(tok) if tok else jsonify({"ok": True})

        @app.post("/api/auth/totp/login")
        @_auth
        def auth_totp_login():
            d = request.json or {}
            return _respuesta_sesion(acceso.totp_login(str(d.get("codigo", "")), de_donde(), request.headers.get("User-Agent", ""),
                                                      str(d.get("nombre", ""))))

        @app.post("/api/auth/salir")
        @_auth
        def auth_salir():
            acceso.salir(cookie())
            r = jsonify({"ok": True})
            r.delete_cookie(COOKIE, path="/")
            return r

        @app.get("/api/auth/dispositivos")
        @_auth
        def auth_dispositivos():
            return jsonify(acceso.dispositivos(cookie()))

        @app.post("/api/auth/sesiones/cerrar")
        @_auth
        def auth_cerrar_sesion():
            era_la_actual = acceso.cerrar_sesion(cookie(), str((request.json or {}).get("ref", "")))
            db.auditar("sesion_cerrada", "la actual" if era_la_actual else "otra")
            r = jsonify({"actual": era_la_actual, **({} if era_la_actual else acceso.dispositivos(cookie()))})
            if era_la_actual:
                r.delete_cookie(COOKIE, path="/")
            return r

        @app.post("/api/auth/sesiones/nombre")
        @_auth
        def auth_nombrar_sesion():
            d = request.json or {}
            nombre = acceso.nombrar_sesion(str(d.get("ref", "")), str(d.get("nombre", "")))
            db.auditar("sesion_renombrada", nombre or "(sin nombre)")
            return jsonify(acceso.dispositivos(cookie()))

        @app.post("/api/auth/sesiones/cerrar-otras")
        @_auth
        def auth_cerrar_otras():
            n = acceso.cerrar_otras_sesiones(cookie())
            db.auditar("sesiones_cerradas", f"{n} (todas menos la actual)")
            return jsonify({"cerradas": n, **acceso.dispositivos(cookie())})

        @app.post("/api/auth/dispositivos/revocar")
        @_auth
        def auth_revocar():
            n = acceso.db.revocar_credenciales(str((request.json or {}).get("id", "")))
            db.auditar("dispositivo_revocado", str((request.json or {}).get("id", ""))[:20])
            return jsonify({"revocados": n, **acceso.dispositivos(cookie())})

        @app.get("/api/cron/avisos")
        @app.get("/api/cron/agenda")   # el nombre viejo sigue andando por si quedó una tarea programada con él
        def cron_avisos():
            """La llama Vercel Cron todos los días: sincroniza con ARCA, genera los avisos y manda el mail. No emite nada."""
            esperado = f"Bearer {cron_secreto}"
            if not cron_secreto or not secrets.compare_digest(request.headers.get("Authorization", ""), esperado):
                abort(403)
            if db.bloqueado():
                return jsonify(enviado=False, motivo="bloqueada")
            sync = _sincronizar(forzar=True)
            r = avisos.ejecutar(cfg, db)
            return jsonify(enviado=r["mail"]["enviado"], cantidad=r["mail"]["cantidad"], nuevos=r["nuevos"],
                           mail=r["mail"], sync={k: sync.get(k) for k in ("importadas", "pendientes", "errores", "error")})

    if nube and conector:
        conector_mcp.registrar(app, cfg, db, origen)
    else:
        @app.get("/api/conector")
        def conector_apagado():
            return jsonify(disponible=False)

    def ejecutar_panico(motivo: str) -> dict:
        res = panico.activar(cfg, db, kms, motivo=motivo)
        if nube:  # además: nadie sigue adentro y hay que volver a registrar un dispositivo
            try:
                ses, creds = acceso.cortar_todo()
                res.append(("Cerrar todas las sesiones y revocar los dispositivos", True, f"{ses} sesión(es), {creds} dispositivo(s)"))
            except Exception as exc:
                res.append(("Cerrar todas las sesiones y revocar los dispositivos", False, f"{type(exc).__name__}: {exc}"))
        return {
            "pasos": [{"paso": n, "ok": ok, "detalle": d} for n, ok, d in res],
            "arca": panico.PASOS_ARCA,
        }

    @app.post("/api/panico")
    @api
    def boton_panico():
        return ejecutar_panico("botón de pánico")

    # --- código de emergencia: el pánico sin teléfono ---
    @app.get("/api/emergencia")
    @api
    def emergencia_estado():
        return {**emergencia.estado(db), "url": f"{origen}/emergencia" if origen else None}

    @app.post("/api/emergencia/generar")
    @api
    def emergencia_generar():
        return {"codigo": emergencia.generar(db), "url": f"{origen}/emergencia" if origen else None}

    @app.get("/emergencia")
    def emergencia_pagina():
        return Response(HTML_EMERGENCIA.read_text(encoding="utf-8"), mimetype="text/html")

    @app.post("/api/emergencia/activar")
    def emergencia_activar():
        """Sin sesión: lo único que pide es el código de emergencia. Solo corta, nunca emite ni deja entrar."""
        if not nube:
            return jsonify(error="La página de emergencia funciona en la versión publicada de Clarita."), 400
        try:
            acceso.emergencia_verificar(str((request.json or {}).get("codigo", "")), de_donde())
        except AuthError as exc:
            return jsonify(error=str(exc)), exc.codigo
        db.auditar("emergencia_activada", f"desde {de_donde()}")
        try:
            return jsonify(ejecutar_panico("código de emergencia"))
        except Exception as exc:
            return jsonify(error=f"El bloqueo local se hizo, pero algo falló después: {type(exc).__name__}: {exc}"), 500

    def _entender(frase, historial):
        """Interpreta la frase con IA si hay clave; si no hay o falla, con reglas (y se avisa). Devuelve (orden, vía, aviso)."""
        aviso = ""
        if ia.disponible():
            try:
                return ia.interpretar(frase, reloj.hoy(), historial), "ia", ""
            except ValueError:
                raise
            except Exception as exc:
                db.auditar("ia_error", f"{type(exc).__name__}: {str(exc)[:200]}")
                aviso = "No pude usar la IA en este momento; entendí tu pedido con reglas simples. Revisalo bien."
        return interpretar(frase), "reglas", aviso

    @app.post("/api/decir")
    @api
    def decir():
        d = request.json or {}
        frase = str(d.get("frase", ""))
        frase_limpia, pv_frase = ficha.detectar_servicio(db, cfg, frase)
        a, via, aviso_ia = _entender(frase_limpia, ia.limpiar_historial(d.get("historial")))
        if isinstance(a, ia.Pregunta):    # la IA necesita que aclares algo: se le contesta y sigue la charla
            return {"tipo": "pregunta", "texto": a.texto, "interprete": via}
        if a.tipo == "resumen":
            return {"tipo": "resumen", "interprete": via, "aviso_ia": aviso_ia, **_resumen_json(db, cfg, a.desde, a.hasta, a.cliente)}
        cliente = db.buscar_cliente(a.cliente)  # ambiguo o inexistente: avisa antes de pedir nada
        sel = d.get("punto_venta")
        if sel and pv_frase and int(sel) != pv_frase:
            raise ValueError("El servicio que elegiste y el que escribiste en la frase no coinciden.")
        # servicio elegido > frase > el del cliente > predeterminado de la ficha
        pv, origen = ficha.elegir_punto_venta_y_origen(db, cfg, int(sel) if sel else pv_frase, cliente_pv=cliente.punto_venta)
        if sel:
            origen = "elegido"
        elif pv_frase:
            origen = "frase"
        r = armar_pedido(cliente, a.monto, a.detalle, pv, origen=origen, **_periodo(d))
        r["interprete"], r["aviso_ia"] = via, aviso_ia
        return r

    def _periodo(d):
        """El período facturado que se eligió en la página. Sin fechas, es de contado: sin período."""
        desde, hasta = str(d.get("desde") or ""), str(d.get("hasta") or "")
        if not (desde or hasta):
            return {}
        try:
            desde, hasta = date.fromisoformat(desde), date.fromisoformat(hasta)
        except ValueError as exc:
            raise ValueError("Para el período completá las dos fechas, desde y hasta.") from exc
        if desde > hasta:
            raise ValueError("El período empieza después de terminar: revisá las fechas.")
        return {"desde": desde, "hasta": hasta}

    def _porque(origen, cliente, pv):
        """Por qué se eligió ese punto de venta, dicho para quien está por confirmar la factura."""
        return {
            "elegido": "Lo elegiste vos.",
            "indicado": "Lo elegiste vos.",
            "frase": "Lo nombraste en el pedido.",
            "agenda": "Es el que tiene este vencimiento de la Agenda.",
            "cliente": f"Es el servicio asignado a {cliente.nombre}.",
            "predeterminado": f"{cliente.nombre} no tiene un servicio asignado: se usa el predeterminado de tu ficha.",
            "unico": "Es tu único punto de venta.",
            "cliente_ausente": f"{cliente.nombre} tiene asignado el punto de venta {cliente.punto_venta}, que no existe en {cfg.ambiente}: "
                               "se usa el predeterminado de tu ficha.",
        }.get(origen, "")

    def _vista_previa(cliente, monto, detalle, pv, desde, hasta, renglones=None):
        """Todo lo que va a salir impreso en la factura, para revisarlo antes de mandarla a ARCA.

        Son los mismos datos que usa Facturador.facturar; lo único que falta es lo que da ARCA al autorizar (número y CAE).
        """
        emisor = ficha.emisor_actual(cfg, db)
        consumidor = cliente.doc_tipo == 99
        hoy = reloj.hoy()
        # Igual que el PDF: el período solo se imprime si no es el de una factura de contado (todo con la fecha de hoy).
        hay_periodo = desde and not (desde == hasta == hoy)
        return {
            "emisor": {
                "nombre": emisor.razon_social, "cuit": str(emisor.cuit), "domicilio": emisor.domicilio,
                "condicion": emisor.condicion_iva, "iibb": emisor.ingresos_brutos, "inicio": emisor.inicio_actividades,
            },
            "fecha": hoy.isoformat(),
            "periodo": {"desde": desde.isoformat(), "hasta": hasta.isoformat()} if hay_periodo else None,
            "cliente": {
                "nombre": cliente.nombre,
                "doc_tipo": "Doc." if consumidor else TIPOS_DOC_NOMBRE.get(cliente.doc_tipo, str(cliente.doc_tipo)),
                "doc": "-" if consumidor else str(cliente.doc_nro),
                "condicion": CONDICION_POR_CODIGO.get(cliente.condicion_iva, ""),
                "domicilio": cliente.domicilio or "",
            },
            "condicion_venta": "Contado",
            "renglones": [
                {**r, "subtotal": str(detalle_renglones.subtotal(r))}
                for r in renglones or [{"descripcion": detalle or cfg.descripcion, "cantidad": "1.00", "precio": str(parsear_monto(monto))}]
            ],
            "total": str(parsear_monto(monto)),
            "homologacion": not cfg.produccion,
        }

    def armar_pedido(cliente, monto, detalle, pv, agenda_id=None, origen=None, desde=None, hasta=None, renglones=None):
        """Crea el pedido pendiente (con sus topes y su confirmación) y arma lo que ve la pantalla."""
        pid = pedidos.pedir(cfg, db, f"#{cliente.id}", monto, detalle, desde, hasta, punto_venta=pv, renglones=renglones)
        if agenda_id:
            db.actualizar_pedido(pid, agenda_id=agenda_id)
        alias = next((p["alias"] for p in db.puntos_venta(cfg.ambiente) if p["numero"] == pv), "")
        return {
            "aviso": monotributo.aviso_por_factura(_limites_json(cfg, db), monto),
            "punto_venta": pv,
            "servicio": alias or "",
            "origen_servicio": origen or "",
            "porque_servicio": _porque(origen, cliente, pv),
            "tipo": "facturar",
            "pedido": pid,
            "cliente": cliente.nombre,
            "importe": str(monto),
            "detalle": detalle,
            "desde": desde.isoformat() if desde else None,
            "hasta": hasta.isoformat() if hasta else None,
            "vista": _vista_previa(cliente, monto, detalle, pv, desde, hasta, renglones),
            "confirmacion": cfg.seguridad.confirmacion,
        }

    @app.post("/api/pedido/editar")
    @api
    def pedido_editar():
        """Cambia el detalle de la vista previa. Es un pedido nuevo (si va por mail, con código nuevo) y el anterior se cancela."""
        d = request.json or {}
        viejo = db.pedido(int(d.get("pedido", 0)))
        if viejo["estado"] != "pendiente":
            raise ValueError("Ese pedido ya no se puede editar: hacé uno nuevo.")
        lista = detalle_renglones.validar(d.get("renglones"))
        cliente = db.cliente(viejo["cliente_id"])
        fechas = {k: date.fromisoformat(str(viejo[k])) for k in ("desde", "hasta") if viejo[k]}
        r = armar_pedido(cliente, detalle_renglones.total(lista), detalle_renglones.descripcion(lista), viejo["punto_venta"],
                         agenda_id=viejo["agenda_id"], origen=str(d.get("origen") or ""), renglones=lista, **fechas)
        pedidos.cancelar(db, viejo["id"])   # recién ahora: si el nuevo falla (un tope, el mail), el anterior sigue en pie
        return r

    def _agenda_json():
        hoy = reloj.hoy()
        todas = agenda.listar(db, hoy)
        for x in todas:
            x["inmobiliario"] = agenda.es_inmobiliario(db, db.agenda_item(x["id"]), cfg.ambiente)
        return {
            "hoy": hoy.isoformat(),
            "vencidas": [x for x in todas if x["estado"] == "vencida" and not x["cliente_bloqueado"]],   # a un cliente bloqueado no se le propone facturar
            "proximas": [x for x in todas if x["estado"] == "proxima"],
            "todas": todas,
            "frecuencias": [{"clave": k, "nombre": v[0]} for k, v in agenda.FRECUENCIAS.items()],
        }

    @app.get("/api/agenda")
    @api
    def agenda_ver():
        return _agenda_json()

    @app.post("/api/agenda/guardar")
    @api
    def agenda_guardar():
        d = request.json or {}
        v = agenda.validar(db, d.get("cliente_id"), d.get("importe"), d.get("frecuencia"), d.get("proxima"), d.get("detalle"))
        pv = int(d["punto_venta"]) if d.get("punto_venta") else None
        if pv and pv not in [p["numero"] for p in db.puntos_venta(cfg.ambiente)]:
            raise ValueError(f"El punto de venta {pv} no está en tu ficha para {cfg.ambiente}.")
        campos = dict(cliente_id=v["cliente_id"], importe=float(v["importe"]), detalle=v["detalle"], punto_venta=pv,
                      frecuencia=v["frecuencia"], proxima=v["proxima"].isoformat())
        anterior = db.agenda_item(int(d["id"])) if d.get("id") else None
        cada = d.get("ajuste_meses")
        if cada in (None, ""):   # sin elegir: se conserva lo que había
            cada = anterior["ajuste_meses"] if anterior else None
        else:
            cada = int(cada)
            if not 0 <= cada <= agenda.MAX_AJUSTE_MESES:
                raise ValueError(f"El ajuste por IPC va de 1 a {agenda.MAX_AJUSTE_MESES} meses (0 = no ajustar).")
        # El precio «rige desde» hoy cuando cambia el importe; si no cambia, se conserva (o lo que indiques).
        cambio = anterior is None or Decimal(str(anterior["importe"])) != v["importe"]
        previo = "" if anterior is None else str(anterior["precio_desde"] or "")
        desde = str(d.get("precio_desde") or "")[:7]
        if desde and desde != previo[:7]:
            try:
                desde = date.fromisoformat(desde + "-01")
            except ValueError as exc:
                raise ValueError("Elegí el mes desde el que rige el precio.") from exc
            if desde > reloj.hoy():
                raise ValueError("El precio no puede regir desde un mes que todavía no llegó.")
            desde = desde.isoformat()
        else:
            desde = reloj.hoy().isoformat() if cambio or not previo else previo
        campos.update(ajuste_meses=cada, precio_desde=desde)
        if anterior is not None:
            db.actualizar_agenda(anterior["id"], **campos, posponida_hasta=None, activa=1)
        else:
            db.agregar_agenda(v["cliente_id"], v["importe"], v["detalle"], pv, v["frecuencia"], campos["proxima"],
                              ajuste_meses=cada, precio_desde=desde)
        db.auditar("agenda_guardada", f"cliente {v['cliente_id']} {v['importe']} {v['frecuencia']}")
        return _agenda_json()

    @app.post("/api/agenda/aplicar-ipc")
    @api
    def agenda_aplicar_ipc():
        """Guarda el precio propuesto. Se recalcula acá y tiene que coincidir con el que viste."""
        d = request.json or {}
        item = db.agenda_item(int(d.get("id", 0)))
        a = agenda.ajuste_pendiente(db, item, reloj.hoy())
        if not a or "error" in a:
            raise ValueError("No hay una actualización para aplicar.")
        if str(d.get("nuevo")) != a["nuevo"]:
            raise ValueError("El valor propuesto cambió. Revisalo de nuevo.")
        db.actualizar_agenda(item["id"], importe=float(a["nuevo"]), precio_desde=f"{a['objetivo']}-01")
        db.auditar("ipc_aplicado", f"vencimiento {item['id']}: {a['actual']} -> {a['nuevo']} ({a['porcentaje']}%)")
        return _agenda_json()

    @app.post("/api/agenda/borrar")
    @api
    def agenda_borrar():
        db.borrar_agenda(int((request.json or {}).get("id", 0)))
        return _agenda_json()

    @app.post("/api/agenda/posponer")
    @api
    def agenda_posponer():
        d = request.json or {}
        db.agenda_item(int(d.get("id", 0)))
        agenda.posponer(db, int(d["id"]), reloj.hoy(), int(d.get("dias", 1)))
        return _agenda_json()

    @app.post("/api/agenda/omitir")
    @api
    def agenda_omitir():
        i = int((request.json or {}).get("id", 0))
        db.agenda_item(i)
        agenda.avanzar(db, i, reloj.hoy(), emitida=False)
        db.auditar("agenda_omitida", f"vencimiento {i}")
        return _agenda_json()

    @app.post("/api/agenda/preparar")
    @api
    def agenda_preparar():
        """Propone la factura del vencimiento: queda pendiente y se confirma como cualquier otra."""
        d = request.json or {}
        item = db.agenda_item(int(d.get("id", 0)))
        if not item["activa"]:
            raise ValueError("Ese vencimiento ya terminó.")
        cliente = db.cliente(item["cliente_id"])
        monto = Decimal(str(d["importe"])) if d.get("importe") else Decimal(str(item["importe"]))
        pv, origen = ficha.elegir_punto_venta_y_origen(db, cfg, item["punto_venta"], cliente_pv=cliente.punto_venta)
        if item["punto_venta"]:
            origen = "agenda"
        return armar_pedido(cliente, monto, item["detalle"], pv, agenda_id=item["id"], origen=origen)

    @app.post("/api/confirmar")
    @api
    def confirmar():
        d = request.json or {}
        pid = int(d.get("pedido", 0))
        if cfg.seguridad.confirmacion == "pantalla":
            r = pedidos.confirmar_en_pantalla(cfg, db, fact, pid)
        else:
            r = pedidos.confirmar(cfg, db, fact, pid, str(d.get("codigo", "")))
        fila = next(f for f in db.facturas(5) if f["numero"] == r.numero)
        return {
            "numero": f"{r.punto_venta:05d}-{r.numero:08d}",
            "cae": str(r.cae),
            "factura_id": fila["id"],
            "observaciones": [f"[{c}] {m}" for c, m in r.observaciones],
            "aviso_mail": (f"La factura salió bien, pero no pude mandar el mail: {r.mail_error}" if r.mail_error else "")
        }

    @app.get("/api/ficha")
    @api
    def ficha_ver():
        return _ficha_json(cfg, db)

    @app.post("/api/ficha")
    @api
    def ficha_guardar():
        d = request.json or {}
        razon, dom = str(d.get("razon_social", "")).strip(), str(d.get("domicilio", "")).strip()
        cond = str(d.get("condicion_iva", "")).strip()
        iibb, inicio = str(d.get("ingresos_brutos", "")).strip(), str(d.get("inicio_actividades", "")).strip()
        if not razon or not dom or not cond:
            raise ValueError("Razón social, domicilio y condición frente al IVA son obligatorios.")
        if max(len(razon), len(dom), len(cond), len(iibb)) > 150:
            raise ValueError("Algún dato es demasiado largo.")
        try:
            datetime.strptime(inicio, "%d/%m/%Y")
        except ValueError as exc:
            raise ValueError("La fecha de inicio de actividades debe ser dd/mm/aaaa.") from exc
        categoria = str(d.get("categoria", "")).strip().upper()
        if categoria and categoria not in monotributo.TOPES_DEFECTO:
            raise ValueError("La categoría de servicios va de la A a la H.")
        ficha.sembrar(cfg, db)
        db.guardar_emisor(dict(razon_social=razon, domicilio=dom, condicion_iva=cond, ingresos_brutos=iibb, inicio_actividades=inicio, categoria=categoria))
        db.auditar("ficha_editada", "datos del emisor")
        return _ficha_json(cfg, db)

    @app.post("/api/pv/guardar")
    @api
    def pv_guardar():
        d = request.json or {}
        try:
            numero = int(d.get("numero"))
        except (TypeError, ValueError) as exc:
            raise ValueError("El número de punto de venta debe ser un número.") from exc
        if not 1 <= numero <= 99999:
            raise ValueError("El punto de venta debe estar entre 1 y 99999.")
        amb = str(d.get("ambiente", ""))
        if amb not in ("homologacion", "produccion"):
            raise ValueError("Elegí el ambiente: homologación o producción.")
        codigo = re.sub(r"\s", "", str(d.get("actividad_codigo", "")))
        if codigo and not (codigo.isdigit() and len(codigo) <= 8):
            raise ValueError("El código de actividad son solo números (por ejemplo 681098).")
        nombre = str(d.get("actividad_nombre", "")).strip()[:120]
        alias = str(d.get("alias", "")).strip().lower()
        if alias and not re.fullmatch(r"[a-záéíóúüñ0-9 ]{2,30}", alias):
            raise ValueError("El nombre del servicio usa letras y números (2 a 30 caracteres).")
        ficha.sembrar(cfg, db)
        repetido = next((p for p in db.puntos_venta(amb) if alias and p["alias"] == alias and p["numero"] != numero), None)
        if repetido:
            raise ValueError(f"El punto de venta {repetido['numero']} ya usa el nombre de servicio «{alias}». Cada servicio necesita un nombre distinto "
                             f"(así Clarita sabe cuál usar cuando decís «a pedro {alias}»). Cambiá el nombre o editá el {repetido['numero']}.")
        db.guardar_punto_venta(numero, amb, codigo or None, nombre or None, alias or None, bool(d.get("predeterminado")))
        db.auditar("punto_venta_guardado", f"{amb} {numero} {alias}")
        return _ficha_json(cfg, db)

    @app.post("/api/pv/borrar")
    @api
    def pv_borrar():
        d = request.json or {}
        db.borrar_punto_venta(int(d.get("numero", 0)), str(d.get("ambiente", "")))
        db.auditar("punto_venta_borrado", f"{d.get('ambiente')} {d.get('numero')}")
        return _ficha_json(cfg, db)

    @app.get("/api/limites")
    @api
    def limites():
        return _limites_json(cfg, db)

    # --- sincronización con ARCA y avisos ---
    def _sincronizar(forzar: bool) -> dict:
        """Una pasada contra ARCA si toca. Un fallo (clave sin configurar, ARCA caída…) queda dicho en `error`, no rompe nada."""
        est = sincronizador.estado(db)
        if db.bloqueado():
            return {**est, "error": "Clarita está bloqueada.", "corrio": False}
        if not forzar and not sincronizador.debe_sincronizar(db):
            return {**est, "corrio": False}
        try:
            return {**sincronizador.sincronizar(cfg, db, fact.wsfe), "corrio": True}
        except Exception as exc:
            db.auditar("sync_error", f"{type(exc).__name__}: {exc}"[:300])
            return {**est, "error": f"No pude hablar con ARCA: {str(exc)[:160]}", "corrio": False}

    @app.get("/api/sync")
    @api
    def sync_estado():
        return {**sincronizador.estado(db), "toca": sincronizador.debe_sincronizar(db), "ambiente_actual": cfg.ambiente}

    @app.post("/api/sync")
    @api
    def sync_ahora():
        return _sincronizar(forzar=bool((request.json or {}).get("forzar")))

    @app.get("/api/avisos")
    @api
    def avisos_lista():
        try:
            avisos.generar(cfg, db)   # al entrar también se revisa: así lo del día está aunque la tarea diaria no haya corrido
        except Exception as exc:
            db.auditar("aviso_error", f"{type(exc).__name__}: {exc}"[:300])
        return {"avisos": [{"id": a["id"], "creado": str(a["creado"]), "tipo": a["tipo"], "nivel": a["nivel"], "titulo": a["titulo"],
                            "texto": a["texto"], "accion": a["accion"], "leido": bool(a["leido"])} for a in db.avisos()],
                "sin_leer": db.avisos_sin_leer()}

    @app.post("/api/avisos/leer")
    @api
    def avisos_leer():
        d = request.json or {}
        db.marcar_leido(None if d.get("todos") else int(d.get("id", 0)))
        return {"sin_leer": db.avisos_sin_leer()}

    @app.post("/api/limites/escala")
    @api
    def limites_escala():
        d = request.json or {}
        monotributo.guardar_escala(db, str(d.get("vigente_desde", "")), d.get("topes") or {})
        db.auditar("escala_monotributo_editada", str(d.get("vigente_desde")))
        return _limites_json(cfg, db)

    @app.post("/api/limites/ajuste")
    @api
    def limites_ajuste():
        d = request.json or {}
        mes = str(d.get("mes", ""))
        try:
            datetime.strptime(mes, "%Y-%m")
        except ValueError as exc:
            raise ValueError("Elegí el mes del ajuste.") from exc
        importe = _importe(d.get("importe", ""))
        if importe == 0:
            raise ValueError("El importe no puede ser cero.")
        db.agregar_ajuste(mes, importe, str(d.get("nota", "")).strip()[:120] or None)
        db.auditar("ajuste_facturacion", f"{mes} {importe}")
        return _limites_json(cfg, db)

    @app.post("/api/limites/ajuste/borrar")
    @api
    def limites_ajuste_borrar():
        db.borrar_ajuste(int((request.json or {}).get("id", 0)))
        return _limites_json(cfg, db)

    @app.post("/api/cancelar")
    @api
    def cancelar():
        pedidos.cancelar(db, int((request.json or {}).get("pedido", 0)))
        return {"ok": True}

    @app.get("/api/facturas")
    @api
    def facturas():
        return [
            {
                "id": f["id"],
                "fecha": str(f["fecha"]),
                "numero": f"{f['punto_venta']:05d}-{f['numero']:08d}",
                "cliente": f["cliente"],
                "importe": str(f["importe"]),
                "ambiente": f["ambiente"],
                "origen": f["origen"],
                "tipo": f["tipo_cbte"],
            }
            for f in db.facturas(30)
        ]

    @app.get("/factura/<int:factura_id>.pdf")
    def pdf(factura_id: int):
        """Ver o descargar (`?descargar=1`) una factura. Si no hay archivo guardado, se vuelve a armar."""
        try:
            f = db.factura(factura_id)
        except LookupError:
            abort(404)
        try:
            datos = reimpresion.pdf_de_factura(cfg, db, f)
        except (reimpresion.ReimpresionError, FichaError) as exc:
            return Response(str(exc), status=422, mimetype="text/plain; charset=utf-8")
        except Exception as exc:   # que un fallo no baje una página de error con cara de archivo
            db.auditar("pdf_error", f"factura {factura_id}: {type(exc).__name__}: {exc}"[:300])
            return Response("No pude armar el PDF de esta factura.", status=500, mimetype="text/plain; charset=utf-8")
        resp = Response(datos, mimetype="application/pdf")
        resp.headers["Content-Disposition"] = reimpresion.cabecera_descarga(
            reimpresion.nombre_archivo(db, f), bool(request.args.get("descargar")))
        return resp

    @app.get("/api/clientes")
    @api
    def clientes():
        n_facturas = db.cantidad_facturas_por_cliente()
        return [
            {
                "bloqueado": c.bloqueado,
                "facturas": n_facturas.get(c.id, 0),
                "id": c.id,
                "nombre": c.nombre,
                "documento": "sin documento"
                if c.doc_tipo == 99
                else f"{tablas.TIPOS_DOC_NOMBRE.get(c.doc_tipo, c.doc_tipo)} {c.doc_nro}",
                "iva": tablas.CONDICION_POR_CODIGO.get(c.condicion_iva, str(c.condicion_iva)),
                "email": c.email or "",
                "apodo": c.apodo or "",
                "domicilio": c.domicilio or "",
                "tipo": _clave_tipo(c.doc_tipo),
                "numero": "" if c.doc_tipo == 99 else str(c.doc_nro),
                "iva_clave": _clave_iva(c.condicion_iva),
                "punto_venta": c.punto_venta,
            }
            for c in db.clientes()
        ]

    def _pv_cliente(d, actual: int | None = None) -> int | None:
        """Servicio por defecto del cliente: vacío = ninguno. Tiene que existir en tu ficha (en cualquier ambiente)."""
        crudo = d.get("punto_venta")
        if crudo in (None, ""):
            return None
        try:
            n = int(crudo)
        except (TypeError, ValueError) as exc:
            raise ValueError("El punto de venta del cliente no es válido.") from exc
        if n != actual and n not in {p["numero"] for p in db.puntos_venta()}:
            raise ValueError(f"El punto de venta {n} no está en tu ficha. Agregalo en «Mi ficha» antes de asignarlo a un cliente.")
        return n

    @app.post("/api/clientes")
    @api
    def cliente_nuevo():
        d = request.json or {}
        nombre = str(d.get("nombre", "")).strip()
        if not nombre:
            raise ValueError("Falta el nombre del cliente.")
        tipo, nro = _documento(str(d.get("tipo", "sin_doc")), str(d.get("numero", "")))
        iva, _ = tablas.condicion(str(d.get("iva", "")))
        email = str(d.get("email", "")).strip() or None
        dom = str(d.get("domicilio", "")).strip() or None
        c = db.agregar_cliente(nombre, tipo, nro, iva, email, dom, str(d.get("apodo", "")), _pv_cliente(d))
        return {"id": c.id, "nombre": c.nombre, "apodo": c.apodo or ""}

    @app.post("/api/clientes/leer-pdf")
    @api
    def cliente_leer_pdf():
        """Propone los datos del cliente a partir de una factura en PDF. No guarda nada."""
        crudo = str((request.json or {}).get("pdf", ""))
        if len(crudo) > leer_factura.MAX_BYTES * 4 // 3 + 4:
            raise ValueError("El PDF es demasiado grande (máximo 2 MB).")
        try:
            datos = base64.b64decode(crudo, validate=True)
        except ValueError as exc:
            raise ValueError("El archivo llegó dañado. Probá de nuevo.") from exc
        ficha.sembrar(cfg, db)
        d = leer_factura.datos_cliente(datos, db.emisor()["cuit"])
        tipo, nro = _documento(d["tipo"], d["numero"])
        ya = db.cliente_por_documento(tipo, nro)
        return {**d, "id": ya.id if ya else None, "nombre_actual": ya.nombre if ya else ""}

    @app.post("/api/clientes/editar")
    @api
    def cliente_editar():
        d = request.json or {}
        try:
            cid = int(d.get("id"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Falta elegir el cliente.") from exc
        nombre = str(d.get("nombre", "")).strip()
        if not nombre:
            raise ValueError("Falta el nombre del cliente.")
        tipo, nro = _documento(str(d.get("tipo", "sin_doc")), str(d.get("numero", "")))
        iva, _ = tablas.condicion(str(d.get("iva", "")))
        c = db.editar_cliente(
            cid, nombre=nombre, doc_tipo=tipo, doc_nro=nro, condicion_iva=iva,
            email=str(d.get("email", "")).strip(), domicilio=str(d.get("domicilio", "")).strip(), apodo=str(d.get("apodo", "")),
            punto_venta=_pv_cliente(d, db.cliente(cid).punto_venta),
        )
        db.auditar("cliente_editado", f"#{c.id}")
        return {"id": c.id, "nombre": c.nombre, "apodo": c.apodo or ""}

    def _id_cliente(d) -> int:
        try:
            return int(d.get("id"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Falta elegir el cliente.") from exc

    @app.post("/api/clientes/bloquear")
    @api
    def cliente_bloquear():
        d = request.json or {}
        c = db.bloquear_cliente(_id_cliente(d), bool(d.get("bloqueado", True)))
        db.auditar("cliente_bloqueado" if c.bloqueado else "cliente_desbloqueado", f"#{c.id} {c.nombre}")
        return {"id": c.id, "nombre": c.nombre, "bloqueado": c.bloqueado}

    @app.post("/api/clientes/borrar")
    @api
    def cliente_borrar():
        cid = _id_cliente(request.json or {})
        c = db.cliente(cid)
        db.borrar_cliente(cid)
        db.auditar("cliente_borrado", f"#{c.id} {c.nombre}")
        return {"id": cid, "nombre": c.nombre}

    @app.post("/api/clientes/apodo")
    @api
    def cliente_apodo():
        d = request.json or {}
        try:
            cid = int(d.get("id"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Falta elegir el cliente.") from exc
        c = db.editar_cliente(cid, apodo=str(d.get("apodo", "")))
        return {"id": c.id, "nombre": c.nombre, "apodo": c.apodo or ""}

    @app.post("/api/resumen")
    @api
    def resumen():
        d = request.json or {}
        try:
            desde, hasta = date.fromisoformat(d["desde"]), date.fromisoformat(d["hasta"])
        except (KeyError, ValueError) as exc:
            raise ValueError("Elegí las fechas desde y hasta.") from exc
        return _resumen_json(db, cfg, desde, hasta, (d.get("cliente") or "").strip() or None, d.get("cliente_ids") or None)

    @app.get("/api/resumen.csv")
    def resumen_csv():
        try:
            desde, hasta = date.fromisoformat(request.args["desde"]), date.fromisoformat(request.args["hasta"])
        except (KeyError, ValueError):
            return Response("Elegí las fechas desde y hasta.", status=400, mimetype="text/plain; charset=utf-8")

        def celda(v):   # que una planilla no tome un nombre o un detalle como fórmula
            t = str(v or "")
            return "'" + t if t.startswith(("=", "+", "-", "@", "\t", "\r")) else t

        salida = io.StringIO()
        w = csv.writer(salida, delimiter=";")
        w.writerow(["Fecha", "Tipo", "Número", "Cliente", "Detalle", "Importe"])
        for f in reversed(db.facturas_entre(desde.isoformat(), hasta.isoformat(), cfg.ambiente)):
            w.writerow([str(f["fecha"]), sincronizador.NOMBRE_TIPO.get(f["tipo_cbte"], f["tipo_cbte"]),
                        f"{f['punto_venta']:05d}-{f['numero']:08d}", celda(f["cliente"]), celda(f["descripcion"]),
                        f"{Decimal(str(f['importe'])):.2f}".replace(".", ",")])
        resp = Response("\ufeff" + salida.getvalue(), mimetype="text/csv; charset=utf-8")
        resp.headers["Content-Disposition"] = f'attachment; filename="facturas_{desde}_{hasta}.csv"'
        return resp

    return app


def servir(cfg, db, puerto: int = 8765, abrir_navegador: bool = True, kms=None) -> int:
    from clarita.facturador import Facturador

    app = crear_app(cfg, db, Facturador(cfg, db), puerto, kms)
    url = f"http://127.0.0.1:{puerto}"
    print(f"Clarita está en {url}  (Ctrl+C para cerrar). Ambiente: {cfg.ambiente}")
    if abrir_navegador:
        threading.Timer(1.0, webbrowser.open, [url]).start()
    app.run(host="127.0.0.1", port=puerto, threaded=False, debug=False)
    return 0
