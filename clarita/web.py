"""Página web local de Clarita: escribís "facturale 50.000 a pedro" y se encarga.

Corre solo en tu computadora (127.0.0.1), no se ve desde la red. Aun así se protege:
- solo acepta pedidos cuyo Host sea 127.0.0.1/localhost (contra DNS rebinding),
- todo POST exige un token al azar que genera cada arranque (contra páginas ajenas que intenten
  mandarle órdenes a tu navegador),
- emitir una factura exige confirmar el pedido (código por mail; en homologación, botón).
"""
from __future__ import annotations

import re
import secrets
import threading
import webbrowser
from datetime import date
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file

from clarita import panico, pedidos, tablas
from clarita.interprete import interpretar
from clarita.pedidos import PedidoError

HTML = Path(__file__).with_name("static") / "index.html"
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


def _resumen_json(db, cfg, desde: date, hasta: date, cliente_texto: str | None) -> dict:
    cid = db.buscar_cliente(cliente_texto).id if cliente_texto else None
    r = db.resumen(desde.isoformat(), hasta.isoformat(), cfg.ambiente, cid)
    return {
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "cantidad": r["cantidad"],
        "total": str(r["total"]),
        "por_cliente": [{**f, "total": str(f["total"])} for f in r["por_cliente"]],
    }


def crear_app(cfg, db, fact, puerto: int = 8765, kms=None) -> Flask:
    app = Flask(__name__)
    token = secrets.token_urlsafe(32)
    hosts = {f"127.0.0.1:{puerto}", f"localhost:{puerto}"}

    @app.before_request
    def proteger():
        if request.host not in hosts:
            abort(403)
        if request.method == "POST":
            if not secrets.compare_digest(request.headers.get("X-Token", ""), token):
                abort(403)
            if not request.is_json:
                abort(415)
            # Bloqueada: lo único que se acepta es repetir el pánico.
            if db.bloqueado() and request.path != "/api/panico":
                return jsonify(error=f"Clarita está bloqueada ({db.bloqueado()}). Hay que desbloquearla fuera de la página."), 423

    @app.after_request
    def cabeceras(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Content-Security-Policy"] = CSP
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

    @app.get("/")
    def inicio():
        return Response(HTML.read_text(encoding="utf-8").replace("__TOKEN__", token), mimetype="text/html")

    @app.get("/api/meta")
    @api
    def meta():
        return {
            "ambiente": cfg.ambiente,
            "confirmacion": cfg.seguridad.confirmacion,
            "emisor": cfg.emisor.razon_social,
            "condiciones": [{"clave": k, "nombre": v[1]} for k, v in tablas.CONDICIONES_IVA.items()],
            "hoy": date.today().isoformat(),
            "bloqueado": db.bloqueado(),
            "kms": kms is not None,
        }

    @app.post("/api/panico")
    @api
    def boton_panico():
        res = panico.activar(cfg, db, kms)
        return {
            "pasos": [{"paso": n, "ok": ok, "detalle": d} for n, ok, d in res],
            "arca": panico.PASOS_ARCA,
        }

    @app.post("/api/decir")
    @api
    def decir():
        a = interpretar(str((request.json or {}).get("frase", "")))
        if a.tipo == "resumen":
            return {"tipo": "resumen", **_resumen_json(db, cfg, a.desde, a.hasta, a.cliente)}
        cliente = db.buscar_cliente(a.cliente)  # ambiguo o inexistente: avisa antes de pedir nada
        pid = pedidos.pedir(cfg, db, f"#{cliente.id}", a.monto, a.detalle)
        return {
            "tipo": "facturar",
            "pedido": pid,
            "cliente": cliente.nombre,
            "importe": str(a.monto),
            "detalle": a.detalle,
            "confirmacion": cfg.seguridad.confirmacion,
        }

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
            "numero": f"{cfg.emisor.punto_venta:05d}-{r.numero:08d}",
            "cae": str(r.cae),
            "factura_id": fila["id"],
            "observaciones": [f"[{c}] {m}" for c, m in r.observaciones],
        }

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
            }
            for f in db.facturas(30)
        ]

    @app.get("/factura/<int:factura_id>.pdf")
    def pdf(factura_id: int):
        try:
            ruta = Path(db.factura(factura_id)["pdf"] or "").resolve()
        except LookupError:
            abort(404)
        if not ruta.is_file() or cfg.carpeta_pdf.resolve() not in ruta.parents:
            abort(404)
        return send_file(ruta, mimetype="application/pdf")

    @app.get("/api/clientes")
    @api
    def clientes():
        return [
            {
                "id": c.id,
                "nombre": c.nombre,
                "documento": "sin documento"
                if c.doc_tipo == 99
                else f"{tablas.TIPOS_DOC_NOMBRE.get(c.doc_tipo, c.doc_tipo)} {c.doc_nro}",
                "iva": tablas.CONDICION_POR_CODIGO.get(c.condicion_iva, str(c.condicion_iva)),
                "email": c.email or "",
            }
            for c in db.clientes()
        ]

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
        c = db.agregar_cliente(nombre, tipo, nro, iva, email, dom)
        return {"id": c.id, "nombre": c.nombre}

    @app.post("/api/resumen")
    @api
    def resumen():
        d = request.json or {}
        try:
            desde, hasta = date.fromisoformat(d["desde"]), date.fromisoformat(d["hasta"])
        except (KeyError, ValueError) as exc:
            raise ValueError("Elegí las fechas desde y hasta.") from exc
        return _resumen_json(db, cfg, desde, hasta, (d.get("cliente") or "").strip() or None)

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
