"""Los avisos de Clarita: lo que te dice por su cuenta, sin que se lo pidas.

Clarita propone, vos decidís: un aviso NUNCA emite ni cambia nada. Cada aviso tiene una clave única, así que el mismo
hecho no te llega dos veces aunque la tarea diaria corra de nuevo o entres a la app diez veces. Llegan por dos lados:
la bandeja dentro de la app (siempre) y un mail con el resumen de lo nuevo (si el mail está habilitado y todavía no lo leíste).
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal

from cryptography import x509

from clarita import agenda, ficha, ipc, monotributo, reloj, sincronizador

UMBRALES_TOPE = (0.70, 0.85, 0.95, 1.00)
DIA_CUOTA = 20          # la cuota del Monotributo vence cerca del 20: el aviso lo dice así y manda a confirmarlo
MESES_HABITUAL = 3             # facturarle 3 meses seguidos lo vuelve un cliente habitual
MESES_PRECIO_VIEJO = 6
DIAS_CERTIFICADO = (30, 7, 0)  # cuántos días antes se avisa que vence el certificado de ARCA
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


def _mes_texto(m: str) -> str:
    return f"{monotributo.MESES_ES[int(m[5:7]) - 1]} {m[:4]}"


def _precios(cfg, db, hoy: date) -> list[dict]:
    """Actualización por IPC de lo que la tiene; y para el resto, los importes que hace mucho que no cambian."""
    out, serie = [], None
    for item in db.agenda():
        if not item["activa"]:
            continue
        cliente = db.cliente(item["cliente_id"])
        if cliente.bloqueado:
            continue
        base = f"{item['id']}:{str(item['precio_desde'] or '')[:7]}"
        inmobiliario = agenda.es_inmobiliario(db, item, cfg.ambiente)
        if item["ajuste_meses"]:
            if serie is None and item["precio_desde"] and ipc.mes(hoy + timedelta(days=7)) >= ipc.sumar(
                    ipc.mes(item["precio_desde"]), item["ajuste_meses"]):
                serie = ipc.indices(db)
            a = agenda.ajuste_pendiente(db, item, hoy, serie)
            if not a:
                continue
            if "error" in a:
                out.append({"clave": f"ipc:sindato:{base}", "tipo": "ipc", "nivel": "amarillo", "accion": "agenda",
                            "titulo": f"Toca actualizar el precio de {cliente.nombre}",
                            "texto": f"Ya pasaron {item['ajuste_meses']} meses, pero {a['error'][0].lower()}{a['error'][1:]} "
                                     "Revisá el índice en indec.gob.ar."})
                continue
            out.append({"clave": f"ipc:{base}", "tipo": "ipc", "nivel": "amarillo", "accion": "agenda",
                        "titulo": f"Toca actualizar el precio de {cliente.nombre}",
                        "texto": f"IPC acumulado de {_mes_texto(a['desde_mes'])} a {_mes_texto(a['hasta_mes'])}: "
                                 f"{a['porcentaje'].replace('.', ',')}%. De {_pesos(a['actual'])} pasaría a {_pesos(a['nuevo'])}. "
                                 "Aplicalo desde la Agenda si estás de acuerdo."})
        elif item["ajuste_meses"] is None and inmobiliario:
            out.append({"clave": f"ipc:configurar:{item['id']}", "tipo": "ipc", "nivel": "info", "accion": "agenda",
                        "titulo": f"¿Cada cuánto actualizo el precio de {cliente.nombre}?",
                        "texto": "Editá el vencimiento en la Agenda y elegí cada cuántos meses ajustar por IPC y desde cuándo "
                                 "rige el precio actual (o «No ajustar»)."})
        elif item["ajuste_meses"] is None and item["precio_desde"] and \
                ipc.distancia(ipc.mes(item["precio_desde"]), ipc.mes(hoy)) >= MESES_PRECIO_VIEJO:
            out.append({"clave": f"precio:{base}", "tipo": "precio", "nivel": "info", "accion": "agenda",
                        "titulo": f"El precio de {cliente.nombre} no cambia hace {MESES_PRECIO_VIEJO} meses",
                        "texto": f"Sigue en {_pesos(item['importe'])} desde {_mes_texto(ipc.mes(item['precio_desde']))}. "
                                 "Si corresponde, actualizalo en la Agenda."})
    return out


def _sin_facturar(cfg, db, hoy: date) -> list[dict]:
    """Clientes habituales (3 meses seguidos) a los que este mes todavía no se les facturó y ya es su fecha."""
    este = ipc.mes(hoy)
    previos = [ipc.sumar(este, -i) for i in range(1, MESES_HABITUAL + 1)]
    historia: dict[int, dict] = {}
    for f in db.facturas_entre(f"{previos[-1]}-01", hoy.isoformat(), cfg.ambiente):
        if f["tipo_cbte"] == 11:
            historia.setdefault(f["cliente_id"], {}).setdefault(ipc.mes(f["fecha"]), []).append(int(str(f["fecha"])[8:10]))
    en_agenda = {i["cliente_id"] for i in db.agenda() if i["activa"]}   # a esos ya los avisa la Agenda
    out = []
    for cid, meses in historia.items():
        if cid in en_agenda or este in meses or not all(m in meses for m in previos):
            continue
        cliente = db.cliente(cid)
        if cliente.bloqueado or cliente.doc_tipo == 99:
            continue
        dias = sorted(min(meses[m]) for m in previos)
        if hoy.day < min(dias[len(dias) // 2], 25):
            continue
        out.append({"clave": f"sinfacturar:{cid}:{este}", "tipo": "sinfacturar", "nivel": "amarillo", "accion": "agenda",
                    "titulo": f"Todavía no le facturaste a {cliente.nombre} este mes",
                    "texto": f"Le venís facturando todos los meses, cerca del día {dias[len(dias) // 2]}. "
                             "Si se repite, podés agregarlo a la Agenda."})
    return out


def _proyeccion(cfg, db, hoy: date) -> list[dict]:
    """A este ritmo (promedio de los últimos 3 meses), ¿se pasa el tope antes de que cierre el período?"""
    ficha.sembrar(cfg, db)
    sit, _ = monotributo.situacion_actual(db, hoy)
    if not sit.get("tope") or sit["porcentaje"] >= UMBRALES_TOPE[0]:
        return []   # desde el 70 % ya avisa el tope
    este = ipc.mes(hoy)
    previos = [ipc.sumar(este, -i) for i in (1, 2, 3)]
    fin_previo = hoy.replace(day=1) - timedelta(days=1)
    movimientos = db.facturado_entre(f"{previos[-1]}-01", fin_previo.isoformat(), "produccion")
    movimientos += [(f"{a['mes']}-01", a["importe"]) for a in db.ajustes() if a["mes"] in previos]
    if len({ipc.mes(f) for f, _ in movimientos}) < 2:
        return []   # con un solo mes no hay ritmo que medir
    ritmo = sum(Decimal(str(i)) for _, i in movimientos) / 3
    if ritmo <= 0:
        return []
    resto = Decimal(sit["tope"]) - Decimal(sit["total_12m"])
    cruza = ipc.sumar(este, int(resto // ritmo))
    if cruza > ipc.mes(sit["periodo_hasta"]):
        return []
    return [{"clave": f"proyeccion:{sit['periodo_desde']}:{sit['categoria']}", "tipo": "proyeccion", "nivel": "amarillo",
             "accion": "limites", "titulo": f"A este ritmo pasás el tope de la categoría {sit['categoria']}",
             "texto": f"Venís facturando {_pesos(ritmo)} por mes. Así superarías {_pesos(sit['tope'])} en {_mes_texto(cruza)}."}]


def _certificado(cfg, hoy: date) -> list[dict]:
    pem = os.environ.get("CLARITA_ARCA_CERT_PEM", "").replace("\\n", "\n").encode()
    if not pem:
        if not cfg.certificado.is_file():
            return []
        pem = cfg.certificado.read_bytes()
    vence = x509.load_pem_x509_certificate(pem).not_valid_after_utc.date()
    faltan = (vence - hoy).days
    cruzados = [d for d in DIAS_CERTIFICADO if faltan <= d]
    if not cruzados:
        return []
    titulo = "El certificado de ARCA venció" if faltan < 0 else f"El certificado de ARCA vence en {faltan} días"
    return [{"clave": f"certificado:{vence.isoformat()}:{cruzados[-1]}", "tipo": "certificado", "nivel": "rojo", "accion": None,
             "titulo": titulo,
             "texto": f"Fecha de vencimiento: {vence:%d/%m/%Y}. Sin un certificado vigente no se puede facturar: "
                      "generá uno nuevo en ARCA (ver README)."}]


def _precierre(cfg, db, hoy: date) -> list[dict]:
    """Los primeros días del mes: el mes anterior cerrado, listo para el contador."""
    if hoy.day > 5:
        return []
    hasta = hoy.replace(day=1) - timedelta(days=1)
    desde = hasta.replace(day=1)
    r = db.resumen(desde.isoformat(), hasta.isoformat(), cfg.ambiente)
    if not r["cantidad"]:
        return []
    return [{"clave": f"cierre:{ipc.mes(desde)}", "tipo": "resumen", "nivel": "info", "accion": "resumen",
             "titulo": f"Cierre de {_mes_texto(ipc.mes(desde))}: {_pesos(r['total'])}",
             "texto": f"{r['cantidad']} comprobante{'s' if r['cantidad'] != 1 else ''} del {desde:%d/%m} al {hasta:%d/%m}. "
                      "Para tu contador: en Resumen elegí esas fechas y tocá «Descargar CSV»."}]


def _fallas(db, hoy: date) -> list[dict]:
    """Lo que falló sin que nadie lo vea: la sincronización con ARCA y los PDF que no salieron por mail."""
    desde = (hoy - timedelta(days=DIAS_REINTENTO_MAIL)).isoformat()
    recientes = [a for a in db.auditoria(100) if str(a["cuando"])[:10] >= desde]
    out = [{"clave": f"mail:{a['id']}", "tipo": "falla", "nivel": "amarillo", "accion": "resumen",
            "titulo": "Un PDF no salió por mail",
            "texto": f"{a['detalle']}. La factura está emitida: descargá el PDF y mandalo vos."}
           for a in recientes if a["evento"] == "mail_error"]
    estado = sincronizador.estado(db)
    errores = list(estado["errores"]) if str(estado["ultima"] or "")[:10] >= desde else []
    errores += [a["detalle"] for a in recientes if a["evento"] == "sync_error"]
    if errores:
        lunes = hoy - timedelta(days=hoy.weekday())   # como mucho un aviso por semana
        out.append({"clave": f"sync:{lunes.isoformat()}", "tipo": "falla", "nivel": "rojo", "accion": "limites",
                    "titulo": "No pude sincronizar con ARCA",
                    "texto": f"{str(errores[0])[:200]}. Los totales y topes pueden estar incompletos."})
    return out


def generar(cfg, db, hoy: date | None = None) -> list[dict]:
    """Crea los avisos que correspondan hoy y todavía no existan. Devuelve solo los nuevos."""
    hoy = hoy or reloj.hoy()
    nuevos = []
    for fuente in (lambda: _agenda(db, hoy), lambda: _topes(cfg, db, hoy), lambda: _recategorizacion(cfg, db, hoy),
                   lambda: _cuota(hoy), lambda: _escala(db, hoy), lambda: _semana(cfg, db, hoy),
                   lambda: _precios(cfg, db, hoy), lambda: _sin_facturar(cfg, db, hoy), lambda: _proyeccion(cfg, db, hoy),
                   lambda: _certificado(cfg, hoy), lambda: _precierre(cfg, db, hoy), lambda: _fallas(db, hoy)):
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
