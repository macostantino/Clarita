"""Punto de entrada de Vercel.

Vercel busca acá un `app = Flask(...)` a la vista, así que este `app` es una cáscara fina que le pasa cada
pedido a la aplicación real. Si falta algo de la configuración, responde 503 diciendo QUÉ falta (sin datos
sensibles) en vez de arrancar a medias.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flask import Flask  # noqa: E402

app = Flask(__name__)

_real = None


def _aplicacion_real():
    global _real
    if _real is None:
        try:
            from clarita.nube import crear_aplicacion

            _real = crear_aplicacion()
        except Exception as exc:  # configuración incompleta o base inaccesible
            motivo = f"{type(exc).__name__}: {exc}"[:300]
            _real = Flask("clarita-sin-configurar")

            @_real.route("/", defaults={"ruta": ""})
            @_real.route("/<path:ruta>")
            def sin_configurar(ruta):
                return {"error": "Clarita no está configurada", "detalle": motivo}, 503

    return _real


def _wsgi(environ, start_response):
    return _aplicacion_real().wsgi_app(environ, start_response)


app.wsgi_app = _wsgi
