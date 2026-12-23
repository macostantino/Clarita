"""Línea de comandos de Clarita.

Ejemplos:
  python -m clarita certificado
  python -m clarita estado
  python -m clarita cliente agregar "Juan Pérez" --dni 30123456 --iva consumidor_final --email juan@mail.com
  python -m clarita cliente agregar "Acme SA" --cuit 30-71234567-8 --iva ri
  python -m clarita cliente listar
  python -m clarita facturar "Juan Pérez" 150000
  python -m clarita facturas
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from clarita import reloj, tablas
from clarita.config import ConfigError, cargar
from clarita.kms import KMSError as _KMSError
from clarita.pedidos import PedidoError as _PedidoError


def _fecha(s: str) -> date:
    for sep in ("/", "-"):
        partes = s.split(sep)
        if len(partes) == 3:
            if len(partes[0]) == 4:
                return date(int(partes[0]), int(partes[1]), int(partes[2]))
            return date(int(partes[2]), int(partes[1]), int(partes[0]))
    raise argparse.ArgumentTypeError(f"Fecha inválida: {s} (usá dd/mm/aaaa)")


def _documento(args) -> tuple[int, int]:
    if args.cuit:
        n = args.cuit.replace("-", "").strip()
        if not tablas.validar_cuit(n):
            raise ValueError(f"El CUIT {args.cuit} no es válido.")
        return tablas.TIPOS_DOC["CUIT"], int(n)
    if args.cuil:
        n = args.cuil.replace("-", "").strip()
        if not tablas.validar_cuit(n):
            raise ValueError(f"El CUIL {args.cuil} no es válido.")
        return tablas.TIPOS_DOC["CUIL"], int(n)
    if args.dni:
        n = args.dni.replace(".", "").strip()
        if not n.isdigit() or not 6 <= len(n) <= 8:
            raise ValueError(f"El DNI {args.dni} no es válido.")
        return tablas.TIPOS_DOC["DNI"], int(n)
    return tablas.TIPOS_DOC["SIN_IDENTIFICAR"], 0


def _mostrar_cliente(c) -> str:
    tipo = tablas.TIPOS_DOC_NOMBRE.get(c.doc_tipo, c.doc_tipo)
    doc = "sin documento" if c.doc_tipo == 99 else f"{tipo} {c.doc_nro}"
    iva = tablas.CONDICION_POR_CODIGO.get(c.condicion_iva, c.condicion_iva)
    apodo = f"«{c.apodo}»" if c.apodo else ""
    return f"#{c.id:<3} {c.nombre:<30} {apodo:<14} {doc:<18} {iva:<28} {c.email or ''}"


def construir_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="clarita", description="Clarita: tu facturadora de Factura C.")
    ap.add_argument("--config", default="config.ini", help="ruta a config.ini")
    sub = ap.add_subparsers(dest="comando", required=True)

    cert = sub.add_parser("certificado", help="genera la clave privada y el pedido de certificado (CSR)")
    cert.add_argument("--alias", default="clarita")

    es = sub.add_parser("estado", help="verifica conexión con ARCA y el último número emitido")
    es.add_argument("--pv", type=int, help="punto de venta a consultar")

    cli = sub.add_parser("cliente", help="administrar clientes")
    csub = cli.add_subparsers(dest="accion", required=True)
    for nombre in ("agregar", "editar"):
        p = csub.add_parser(nombre)
        if nombre == "editar":
            p.add_argument("id", type=int)
            p.add_argument("--nombre")
        else:
            p.add_argument("nombre")
        g = p.add_mutually_exclusive_group()
        g.add_argument("--cuit")
        g.add_argument("--cuil")
        g.add_argument("--dni")
        g.add_argument("--sin-doc", action="store_true", help="consumidor final sin identificar")
        p.add_argument("--iva", required=(nombre == "agregar"), help=", ".join(tablas.CONDICIONES_IVA))
        p.add_argument("--email")
        p.add_argument("--domicilio")
        p.add_argument("--apodo", help="cómo lo nombrás al pedir facturas (en editar, vacío lo borra)")
    csub.add_parser("listar")
    b = csub.add_parser("borrar")
    b.add_argument("id", type=int)

    f = sub.add_parser("facturar", help="emite una Factura C")
    f.add_argument("cliente", help="nombre (o parte), documento o #id")
    f.add_argument("monto", help="ej: 150000 o 150.000,50")
    f.add_argument("--detalle", help="descripción del servicio (por defecto la de config.ini)")
    f.add_argument("--fecha", type=_fecha)
    f.add_argument("--desde", type=_fecha, help="inicio del período facturado")
    f.add_argument("--hasta", type=_fecha, help="fin del período facturado")
    f.add_argument("--sin-mail", action="store_true")
    f.add_argument("--pv", type=int, help="punto de venta (si no, el predeterminado de tu ficha)")
    f.add_argument("-y", "--si", action="store_true", help="no pedir confirmación")

    dc = sub.add_parser("decir", help='escribile lo que querés: "facturale 50.000 a pedro" o "cuánto facturé en noviembre"')
    dc.add_argument("frase", nargs="+")

    r = sub.add_parser("resumen", help="cuánto facturaste entre dos fechas, en total y por cliente")
    r.add_argument("--desde", type=_fecha, help="por defecto, el 1° del mes")
    r.add_argument("--hasta", type=_fecha, help="por defecto, hoy")
    r.add_argument("--cliente", help="nombre, documento o #id")

    pd = sub.add_parser("pedir", help="pide una factura: te llega un código por mail para confirmarla")
    pd.add_argument("cliente")
    pd.add_argument("monto")
    pd.add_argument("--detalle")
    pd.add_argument("--desde", type=_fecha)
    pd.add_argument("--hasta", type=_fecha)
    pd.add_argument("--pv", type=int, help="punto de venta (si no, el predeterminado de tu ficha)")
    cf = sub.add_parser("confirmar", help="confirma un pedido con el código del mail y emite la factura")
    cf.add_argument("pedido", type=int)
    cf.add_argument("--codigo", help="si no lo ponés, te lo pide (así no queda en el historial)")
    cn = sub.add_parser("cancelar", help="cancela un pedido pendiente")
    cn.add_argument("pedido", type=int)
    sub.add_parser("pedidos", help="lista los últimos pedidos")

    w = sub.add_parser("web", help="abre la página de Clarita en tu navegador (sin comandos)")
    w.add_argument("--puerto", type=int, default=8765)
    w.add_argument("--sin-navegador", action="store_true")

    kc = sub.add_parser("kms-csr", help="pedido de certificado (CSR) con una clave de Google Cloud KMS")
    kc.add_argument("--version", required=True, help="projects/.../cryptoKeys/NOMBRE/cryptoKeyVersions/1")
    kc.add_argument("--cuit", required=True)
    kc.add_argument("--razon-social", required=True)
    kc.add_argument("--alias", default="clarita-kms")
    kc.add_argument("--salida", help="archivo donde guardar el CSR (si no, se muestra en pantalla)")

    sub.add_parser("panico", help="bloquea la app y avisa qué falta cortar en ARCA")
    sub.add_parser("desbloquear", help="levanta el bloqueo (la clave de KMS se reactiva a mano en Google)")

    sub.add_parser("migrar-db", help="copia clientes y facturas del SQLite local a Postgres (Neon)")

    ag = sub.add_parser("agenda", help="vencimientos de facturación; con --avisar manda por mail los que vencen hoy")
    ag.add_argument("--avisar", action="store_true", help="manda un mail con lo que toca facturar (sirve para una tarea programada)")
    h = sub.add_parser("facturas", help="lista las últimas facturas emitidas")
    h.add_argument("-n", type=int, default=20)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = construir_parser().parse_args(argv)
    try:
        return _ejecutar(args)
    except (ConfigError, ValueError, LookupError, _PedidoError, _KMSError) as exc:  # FichaError es ValueError
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # errores de ARCA, red, etc.
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def _ejecutar(args) -> int:
    if args.comando == "certificado":
        return _certificado(args)
    if args.comando == "kms-csr":
        return _kms_csr(args)

    cfg = cargar(args.config)
    from clarita.db import DB

    if args.comando == "migrar-db":
        return _migrar_db(cfg)

    db = DB(cfg.destino_db)

    if args.comando == "cliente":
        if args.accion == "listar":
            clientes = db.clientes()
            print("\n".join(_mostrar_cliente(c) for c in clientes) or "Todavía no hay clientes.")
        elif args.accion == "agregar":
            tipo, nro = _documento(args)
            iva, _ = tablas.condicion(args.iva)
            c = db.agregar_cliente(args.nombre, tipo, nro, iva, args.email, args.domicilio, args.apodo)
            print("Cliente guardado:\n" + _mostrar_cliente(c))
        elif args.accion == "editar":
            campos = {"nombre": args.nombre, "email": args.email, "domicilio": args.domicilio, "apodo": args.apodo}
            if args.cuit or args.cuil or args.dni or args.sin_doc:
                campos["doc_tipo"], campos["doc_nro"] = _documento(args)
            if args.iva:
                campos["condicion_iva"] = tablas.condicion(args.iva)[0]
            print("Cliente actualizado:\n" + _mostrar_cliente(db.editar_cliente(args.id, **campos)))
        elif args.accion == "borrar":
            db.borrar_cliente(args.id)
            print(f"Cliente #{args.id} borrado.")
        return 0

    if args.comando == "panico":
        from clarita import panico

        for n, ok, d in panico.activar(cfg, db, motivo="comando panico"):
            print(f"[{'OK' if ok else 'FALLÓ'}] {n}: {d}")
        print("\nFalta lo que solo podés hacer vos en ARCA:\n- " + "\n- ".join(panico.PASOS_ARCA))
        return 0

    if args.comando == "desbloquear":
        motivo = db.bloqueado()
        db.desbloquear()
        db.auditar("desbloqueo", motivo)
        print("Desbloqueada." if motivo else "No estaba bloqueada.")
        return 0

    if args.comando == "web":
        from clarita.web import servir

        return servir(cfg, db, args.puerto, not args.sin_navegador)

    if args.comando == "decir":
        from clarita.interprete import interpretar

        from clarita import ficha

        frase_limpia, pv_frase = ficha.detectar_servicio(db, cfg, " ".join(args.frase))
        a = interpretar(frase_limpia)
        if a.tipo == "resumen":
            return _mostrar_resumen(db, cfg, a.desde, a.hasta, a.cliente)
        from clarita import pedidos

        cliente = db.buscar_cliente(a.cliente)  # si es ambiguo o no existe, avisa antes de pedir nada
        print(f"Entendí: Factura C a {cliente.nombre} por $ {a.monto:,.2f}" + (f" ({a.detalle})" if a.detalle else ""))
        pid = pedidos.pedir(cfg, db, f"#{cliente.id}", a.monto, a.detalle, punto_venta=pv_frase)
        print(f"Pedido #{pid}: te mandé un código por mail. Confirmalo con:  python -m clarita confirmar {pid}")
        return 0

    if args.comando == "resumen":
        hoy = reloj.hoy()
        return _mostrar_resumen(db, cfg, args.desde or hoy.replace(day=1), args.hasta or hoy, args.cliente)

    if args.comando in ("pedir", "confirmar", "cancelar", "pedidos"):
        from clarita import pedidos

        if args.comando == "pedir":
            pid = pedidos.pedir(cfg, db, args.cliente, args.monto, args.detalle, args.desde, args.hasta, punto_venta=args.pv)
            print(f"Pedido #{pid} creado. Te mandé un código por mail; confirmalo con:  python -m clarita confirmar {pid}")
        elif args.comando == "cancelar":
            pedidos.cancelar(db, args.pedido)
            print(f"Pedido #{args.pedido} cancelado.")
        elif args.comando == "pedidos":
            for p in db.pedidos():
                print(f"#{p['id']:<4} {p['estado']:<10} {p['cliente']:<28} $ {float(p['importe']):>12,.2f}")
        else:
            import getpass

            from clarita.facturador import Facturador

            codigo = args.codigo or getpass.getpass("Código del mail: ")
            r = pedidos.confirmar(cfg, db, Facturador(cfg, db), args.pedido, codigo)
            print(f"Factura C {r.punto_venta:05d}-{r.numero:08d} autorizada. CAE {r.cae}\nPDF: {r.pdf}")
        return 0

    if args.comando == "agenda":
        from datetime import date as _date

        from clarita import agenda, mailer

        items = agenda.listar(db, reloj.hoy())
        for i in items:
            print(f"{i['estado']:<9} {i['proxima']}  {i['cliente']:<28} $ {float(i['importe']):>12,.2f}  {i['frecuencia_texto']}")
        if not items:
            print("No hay vencimientos cargados (se cargan desde la página, pestaña Agenda).")
        vencidas = [i for i in items if i["estado"] == "vencida"]
        if args.avisar and vencidas:
            if not (cfg.email.habilitado and cfg.email.enviar_a):
                print("El mail no está habilitado en config.ini ([email] habilitado = true).")
                return 1
            mailer.enviar(cfg.email, [cfg.email.enviar_a], "Clarita: hoy te toca facturar", agenda.texto_aviso(vencidas))
            print(f"Aviso enviado ({len(vencidas)}).")
        return 0

    if args.comando == "facturas":
        for r in db.facturas(args.n):
            print(
                f"{r['fecha']}  {r['punto_venta']:05d}-{r['numero']:08d}  {r['cliente']:<30} "
                f"$ {r['importe']:>12,.2f}  CAE {r['cae']}  [{r['ambiente']}]"
            )
        return 0

    from clarita.facturador import Facturador, parsear_monto

    fact = Facturador(cfg, db)

    if args.comando == "estado":
        print(f"Ambiente: {cfg.ambiente}")
        print("Servidores ARCA:", fact.wsfe.dummy())
        from clarita import ficha

        pv = ficha.elegir_punto_venta(db, cfg, args.pv)
        ultimo = fact.wsfe.ultimo_autorizado(pv)
        print(f"Último Factura C autorizada en PV {pv}: {ultimo}")
        return 0

    if args.comando == "facturar":
        cliente = db.buscar_cliente(args.cliente)
        importe = parsear_monto(args.monto)
        print(f"Factura C a {cliente.nombre} por $ {importe:,.2f} ({cfg.ambiente})")
        if not args.si and input("¿Confirmás? [s/N] ").strip().lower() not in ("s", "si", "sí"):
            print("Cancelado.")
            return 0
        r = fact.facturar(
            args.cliente,
            importe,
            descripcion=args.detalle,
            fecha=args.fecha,
            desde=args.desde,
            hasta=args.hasta,
            enviar_mail=not args.sin_mail,
            punto_venta=args.pv,
        )
        print(f"Factura C {r.punto_venta:05d}-{r.numero:08d} autorizada.")
        print(f"CAE {r.cae} (vence {r.cae_vto:%d/%m/%Y})")
        print(f"PDF: {r.pdf}")
        if r.mail_enviado_a:
            print("Enviada a: " + ", ".join(r.mail_enviado_a))
        if r.mail_error:
            print(f"Ojo: la factura salió bien, pero no pude mandar el mail: {r.mail_error}")
        for cod, msg in r.observaciones:
            print(f"Observación ARCA [{cod}]: {msg}")
        return 0
    return 1


def _mostrar_resumen(db, cfg, desde, hasta, cliente_texto) -> int:
    cid = db.buscar_cliente(cliente_texto).id if cliente_texto else None
    res = db.resumen(desde.isoformat(), hasta.isoformat(), cfg.ambiente, cid)
    print(f"Facturado del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y} [{cfg.ambiente}]")
    for f in res["por_cliente"]:
        print(f"  {f['cliente']:<32} {f['cantidad']:>3} fact.   $ {f['total']:>14,.2f}")
    print(f"TOTAL: {res['cantidad']} facturas   $ {res['total']:,.2f}")
    return 0


def _kms_csr(args) -> int:
    """Genera el CSR firmando con KMS. El token de Google viene de GOOGLE_ACCESS_TOKEN."""
    from clarita import kms

    cuit = args.cuit.replace("-", "").strip()
    if not tablas.validar_cuit(cuit):
        raise ValueError(f"El CUIT {args.cuit} no es válido.")
    firmador = kms.FirmadorGoogleKMS(args.version, kms.token_fijo_desde_entorno)
    csr = kms.crear_csr(firmador, int(cuit), args.razon_social, args.alias)
    if args.salida:
        Path(args.salida).write_text(csr)
        print(f"Pedido de certificado guardado en {args.salida}")
    else:
        print(csr)
    print("La clave privada NO está en este equipo: vive dentro de Google KMS.", file=sys.stderr)
    return 0


def _migrar_db(cfg) -> int:
    """Copia clientes y facturas del SQLite local a la base Postgres configurada."""
    from clarita.db import DB, es_url_postgres, copiar

    if not es_url_postgres(cfg.destino_db):
        print("Primero configurá database_url en [rutas] de config.ini (o la variable DATABASE_URL).", file=sys.stderr)
        return 1
    if not cfg.base_de_datos.exists():
        print(f"No hay base SQLite en {cfg.base_de_datos}; no hay nada que migrar.")
        return 0
    origen, destino = DB(cfg.base_de_datos), DB(cfg.destino_db)
    n_cli, n_fac = copiar(origen, destino)
    print(f"Migrados {n_cli} clientes y {n_fac} facturas nuevas a Postgres.")
    return 0


def _certificado(args) -> int:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    cfg = cargar(args.config)
    carpeta = cfg.clave.parent
    carpeta.mkdir(parents=True, exist_ok=True)
    if cfg.clave.exists():
        print(f"Ya existe {cfg.clave}; no la piso. Borrala a mano si querés generar otra.")
        return 1
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cfg.clave.write_bytes(
        clave.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    cfg.clave.chmod(0o600)
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(
            x509.Name(
                [
                    x509.NameAttribute(NameOID.COUNTRY_NAME, "AR"),
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, cfg.emisor.razon_social),
                    x509.NameAttribute(NameOID.COMMON_NAME, args.alias),
                    x509.NameAttribute(NameOID.SERIAL_NUMBER, f"CUIT {cfg.emisor.cuit}"),
                ]
            )
        )
        .sign(clave, hashes.SHA256())
    )
    ruta_csr = carpeta / f"{args.alias}.csr"
    ruta_csr.write_bytes(csr.public_bytes(serialization.Encoding.PEM))
    print(f"Clave privada: {cfg.clave}  (no la compartas con nadie)")
    print(f"Pedido de certificado: {ruta_csr}")
    print("Subí el .csr en ARCA y guardá el certificado que te den como", cfg.certificado)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
