"""Punto de entrada de Vercel. Si falta algo de la configuración, muestra QUÉ falta (sin datos sensibles)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from clarita.nube import crear_aplicacion

    app = crear_aplicacion()
except Exception as exc:  # configuración incompleta o base inaccesible: no arrancar a medias
    from flask import Flask

    app = Flask(__name__)
    _motivo = f"{type(exc).__name__}: {exc}"[:300]

    @app.route("/", defaults={"ruta": ""})
    @app.route("/<path:ruta>")
    def sin_configurar(ruta):
        return {"error": "Clarita no está configurada", "detalle": _motivo}, 503
