"""Los avisos de Clarita: lo que te dice por su cuenta, sin que se lo pidas.

Clarita propone, vos decidís: un aviso NUNCA emite ni cambia nada. Cada aviso tiene una clave única, así que el mismo
hecho no te llega dos veces aunque la tarea diaria corra de nuevo o entres a la app diez veces. Llegan por dos lados:
la bandeja dentro de la app (siempre) y un mail con el resumen de lo nuevo (si el mail está habilitado y todavía no lo leíste).
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from clarita import agenda, ficha, monotributo, reloj

UMBRALES_TOPE = (0.70, 0.85, 0.95, 1.00)
DIA_CUOTA = 20          # la cuota del Monotributo vence cerca del 20: el aviso lo dice así y manda a confirmarlo
DIAS_REINTENTO_MAIL = 3  # un mail que falló se vuelve a intentar unos días; después queda solo en la bandeja
ACCIONES = ("agenda", "limites", "ficha", "resumen", None)


def _pesos(v) -> str:
    return "$" + f"{Decimal(str(v)):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _agenda(db, hoy: date) -> list[dict]:
    out = []
    for v in agenda.listar(db, hoy):
        if v["estado"] != "vencida" or v["cliente_bloqueado"]:   # a un cliente bloqueado no se le propone facturar
            continue
        out.append({
            "clave": f"agenda:{v['id']}:{v['proxima']}", "tipo": "agenda", "nivel": "amarillo", "accion": "agenda",
            "titulo": f"Hoy te toca facturar a {v['cliente']}",
            "texto": f"{_pesos(v['importe'])}" + (f" · {v['detalle']}" if v["detalle"] else "")
                     + ". Entrá a la Agenda y tocá «Preparar factura»: no se emite nada hasta que confirmes.",
        })
    return out


def _topes(cfg, db, hoy: date) -> list[dict]:
    ficha.sembrar(cfg, db)
    sit, escala = monotributo.situacion_actual(db, hoy)
    if not sit.get("tope"):
        return [{"clave": "categoria:sin", "tipo": "ficha", "nivel": "amarillo", "accion": "ficha",
                 "titulo": "Elegí tu categoría de Monotributo",
                 "texto": "Sin la categoría no puedo avisarte cuánto te falta para el tope. Se elige en Mi ficha."}]
    p = sit["porcentaje"]
    cruzados = [u for u in UMBRALES_TOPE if p >= u]
    if not cruzados:
        return []
    u = cruzados[-1]   # solo el más alto: si ya pasaste el 95 % no tiene sentido avisar el 70 % atrasado
    cat = sit["categoria"]
    resto = Decimal(sit["tope"]) - Decimal(sit["total_12m"])
    if u >= 1.0:
        titulo, nivel = f"Superaste el tope de tu categoría {cat}", "rojo"
        texto = (f"Llevás {_pesos(sit['total_12m'])} de {_pesos(sit['tope'])} en el período de ARCA. "
                 f"Te correspondería la categoría {sit['sugerida'] or 'más alta que existe (consultá a tu contador)'} "
                 f"en la recategorización de {sit['recategorizacion']}.")
    else:
        titulo, nivel = f"Vas al {p:.0%} del tope de tu categoría {cat}", ("rojo" if u >= 0.85 else "amarillo")
        texto = (f"Llevás {_pesos(sit['total_12m'])} de {_pesos(sit['tope'])} y te quedan {_pesos(resto)} "
                 f"hasta la recategorización de {sit['recategorizacion']}.")
    if escala["editada"] is False:
        texto += " Ojo: la tabla de topes todavía no está toda confirmada con ARCA."
    return [{"clave": f"tope:{sit['periodo_desde']}:{cat}:{int(u * 100)}", "tipo": "tope", "nivel": nivel,
             "accion": "limites", "titulo": titulo, "texto": texto}]


def _recategorizacion(cfg, db, hoy: date) -> list[dict]:
    """Aviso previo (15 al fin de diciembre y de junio) y aviso del mes en que ARCA abre la recategorización."""
    previo = hoy.month in (6, 12) and hoy.day >= 15
    en_curso = hoy.month in (1, 7)
    if not (previo or en_curso):
        return []
    # En enero/julio lo que cuenta es el período que acaba de cerrar: se mira desde el último día del mes anterior.
    ref = hoy if previo else hoy.replace(day=1) - timedelta(days=1)
    escala = monotributo.cargar_escala(db)
    ficha.sembrar(cfg, db)
    sit = monotributo.situacion(escala, db.emisor()["categoria"], monotributo.facturas_de_la_ventana(db, ref), ref)
    if not sit.get("tope"):
        return []
    cat, sug = sit["categoria"], sit["sugerida"]
    if sug is None:
        veredicto = "superaste el tope más alto de servicios: consultalo ya con tu contador"
    elif sug == cat:
        veredicto = f"seguirías en la categoría {cat}, no habría que cambiar nada"
    else:
        veredicto = f"te correspondería pasar de la {cat} a la {sug}"
    desde, hasta = date.fromisoformat(sit["periodo_desde"]), date.fromisoformat(sit["periodo_hasta"])
    if previo:
        titulo = f"Se viene la recategorización de {sit['recategorizacion']}"
        cabeza = f"Con lo facturado hasta hoy ({_pesos(sit['total_12m'])}), {veredicto}."
    else:
        titulo = f"Es momento de recategorizarte ({sit['recategorizacion']})"
        cabeza = f"Facturaste {_pesos(sit['total_12m'])} entre {desde:%d/%m/%Y} y {hasta:%d/%m/%Y}: {veredicto}."
    return [{"clave": f"recat:{hoy.year}-{hoy.month:02d}:{'previo' if previo else 'ahora'}", "tipo": "recategorizacion",
             "nivel": "amarillo", "accion": "limites", "titulo": titulo,
             "texto": cabeza + " La fecha límite la fija ARCA: confirmala en su sitio."}]


def _cuota(hoy: date) -> list[dict]:
    if not (DIA_CUOTA - 5 <= hoy.day <= DIA_CUOTA):
        return []
    return [{"clave": f"cuota:{hoy.year}-{hoy.month:02d}", "tipo": "cuota", "nivel": "amarillo", "accion": None,
             "titulo": "Se acerca el vencimiento de la cuota del Monotributo",
             "texto": f"Suele vencer cerca del día {DIA_CUOTA}: confirmá la fecha y pagala desde ARCA o tu banco. Si ya la pagaste, ignorá este aviso."}]


def _escala(db, hoy: date) -> list[dict]:
    escala = monotributo.cargar_escala(db)
    estado = monotributo.estado_escala(escala, hoy)
    out = []
    if (hoy - date.fromisoformat(escala["vigente_desde"])).days > 190:
        out.append({"clave": f"escala:vencida:{escala['vigente_desde']}", "tipo": "escala", "nivel": "amarillo", "accion": "limites",
                    "titulo": "Los topes del Monotributo pueden estar vencidos",
                    "texto": "ARCA los actualiza cada seis meses (febrero y agosto). Confirmalos en arca.gob.ar y cargalos en Límites."})
    elif estado["aviso"] and not escala["editada"]:
        out.append({"clave": f"escala:sin-confirmar:{escala['vigente_desde']}", "tipo": "escala", "nivel": "info", "accion": "limites",
                    "titulo": "Confirmá los topes de tu categoría con ARCA",
                    "texto": estado["aviso"]})
    return out


def _semana(cfg, db, hoy: date) -> list[dict]:
    if hoy.weekday() != 0:   # lunes
        return []
    desde, hasta = hoy - timedelta(days=7), hoy - timedelta(days=1)
    r = db.resumen(desde.isoformat(), hasta.isoformat(), cfg.ambiente)
    if not r["cantidad"]:
        return []
    top = ", ".join(f"{f['cliente']} {_pesos(f['total'])}" for f in r["por_cliente"][:3])
    return [{"clave": f"semana:{hoy.isoformat()}", "tipo": "resumen", "nivel": "info", "accion": "resumen",
             "titulo": f"Tu semana: {r['cantidad']} factura{'s' if r['cantidad'] != 1 else ''}, {_pesos(r['total'])}",
             "texto": f"Del {desde:%d/%m} al {hasta:%d/%m}. {top}."}]


def generar(cfg, db, hoy: date | None = None) -> list[dict]:
    """Crea los avisos que correspondan hoy y todavía no existan. Devuelve solo los nuevos."""
    hoy = hoy or reloj.hoy()
    nuevos = []
    for fuente in (lambda: _agenda(db, hoy), lambda: _topes(cfg, db, hoy), lambda: _recategorizacion(cfg, db, hoy),
                   lambda: _cuota(hoy), lambda: _escala(db, hoy), lambda: _semana(cfg, db, hoy)):
        try:
            candidatos = fuente()
        except Exception as exc:   # un aviso que falla no puede tirar abajo a los demás ni a la página
            db.auditar("aviso_error", f"{type(exc).__name__}: {exc}"[:300])
            continue
        for a in candidatos:
            assert a["accion"] in ACCIONES
            if db.crear_aviso(a["clave"], a["tipo"], a["nivel"], a["titulo"], a["texto"], a["accion"]):
                nuevos.append(a)
    return nuevos


def texto_mail(avisos: list) -> tuple[str, str]:
    asunto = f"Clarita: {avisos[0]['titulo']}" if len(avisos) == 1 else f"Clarita: {len(avisos)} avisos para vos"
    lineas = ["Hola, te cuento lo nuevo:", ""]
    for a in avisos:
        lineas += [f"• {a['titulo']}", f"  {a['texto']}", ""]
    lineas.append("Abrí Clarita para verlos. Yo no emito nada por mi cuenta: siempre confirmás vos.")
    return asunto, "\n".join(lineas)


def enviar_mail(cfg, db, hoy: date | None = None, mailer=None) -> dict:
    """Manda en un solo mail lo que sigue sin leer y todavía no se mandó. Los fallos quedan anotados, nunca se tapan."""
    if not (cfg.email.habilitado and cfg.email.enviar_a):
        return {"enviado": False, "cantidad": 0, "motivo": "mail deshabilitado"}
    if db.bloqueado():
        return {"enviado": False, "cantidad": 0, "motivo": "bloqueada"}
    desde = ((hoy or reloj.hoy()) - timedelta(days=DIAS_REINTENTO_MAIL)).isoformat()
    pendientes = db.avisos_sin_mail(desde)
    if not pendientes:
        return {"enviado": False, "cantidad": 0, "motivo": "nada nuevo"}
    if mailer is None:
        from clarita import mailer as mailer
    asunto, cuerpo = texto_mail(pendientes)
    try:
        mailer.enviar(cfg.email, [cfg.email.enviar_a], asunto, cuerpo)
    except Exception as exc:
        db.auditar("aviso_mail_error", f"{type(exc).__name__}: {exc}"[:300])
        return {"enviado": False, "cantidad": len(pendientes), "motivo": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}
    db.marcar_avisos_mandados([a["id"] for a in pendientes])
    return {"enviado": True, "cantidad": len(pendientes)}


def ejecutar(cfg, db, hoy: date | None = None, mailer=None) -> dict:
    """Lo que hace la tarea diaria: generar lo nuevo y mandar el mail."""
    nuevos = generar(cfg, db, hoy)
    return {"nuevos": len(nuevos), "mail": enviar_mail(cfg, db, hoy, mailer)}
