"""Lectura de config.ini."""
from __future__ import annotations

import configparser
import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass
class Emisor:
    cuit: int
    razon_social: str
    domicilio: str
    condicion_iva: str
    ingresos_brutos: str
    inicio_actividades: str
    punto_venta: int


@dataclass
class Email:
    habilitado: bool
    remitente: str
    enviar_a: str
    enviar_al_cliente: bool


@dataclass
class Seguridad:
    tope_por_factura: float = 1_000_000
    max_facturas_por_dia: int = 5
    max_importe_por_dia: float = 3_000_000
    minutos_codigo: int = 10
    max_intentos: int = 3
    # 'mail' = código por mail (lo seguro) | 'pantalla' = botón Confirmar, solo para pruebas locales
    confirmacion: str = "mail"


@dataclass
class Config:
    base: Path
    emisor: Emisor
    ambiente: str
    certificado: Path
    clave: Path
    concepto: int
    descripcion: str
    dias_vto_pago: int
    base_de_datos: Path
    carpeta_pdf: Path
    email: Email
    database_url: str = ""
    seguridad: Seguridad = field(default_factory=Seguridad)

    @property
    def produccion(self) -> bool:
        return self.ambiente == "produccion"

    @property
    def destino_db(self) -> str | Path:
        """Postgres si hay URL (config o variable DATABASE_URL); si no, el SQLite local."""
        return self.database_url or self.base_de_datos

    @property
    def carpeta_datos(self) -> Path:
        return self.base_de_datos.parent


def cargar(ruta: str | Path = "config.ini") -> Config:
    ruta = Path(ruta)
    if not ruta.exists():
        raise ConfigError(
            f"No encuentro {ruta}. Copiá config.example.ini como config.ini y completalo."
        )
    cp = configparser.ConfigParser()
    cp.read(ruta, encoding="utf-8")
    base = ruta.resolve().parent

    def p(valor: str) -> Path:
        v = Path(valor)
        return v if v.is_absolute() else base / v

    try:
        e = cp["emisor"]
        emisor = Emisor(
            cuit=int(e["cuit"].replace("-", "").strip()),
            razon_social=e["razon_social"].strip(),
            domicilio=e["domicilio"].strip(),
            condicion_iva=e.get("condicion_iva", "Responsable Monotributo").strip(),
            ingresos_brutos=e.get("ingresos_brutos", "").strip(),
            inicio_actividades=e.get("inicio_actividades", "").strip(),
            punto_venta=int(e["punto_venta"]),
        )
        a = cp["arca"]
        ambiente = a.get("ambiente", "homologacion").strip().lower()
        if ambiente not in ("homologacion", "produccion"):
            raise ConfigError("[arca] ambiente debe ser 'homologacion' o 'produccion'.")
        f = cp["factura"] if cp.has_section("factura") else {}
        r = cp["rutas"] if cp.has_section("rutas") else {}
        m = cp["email"] if cp.has_section("email") else configparser.SectionProxy(cp, "email")
        email = Email(
            habilitado=_bool(m.get("habilitado", "false")),
            remitente=m.get("remitente", "Clarita <onboarding@resend.dev>"),
            enviar_a=m.get("enviar_a", ""),
            enviar_al_cliente=_bool(m.get("enviar_al_cliente", "false")),
        )
        sg = cp["seguridad"] if cp.has_section("seguridad") else {}
        seguridad = Seguridad(
            tope_por_factura=float(sg.get("tope_por_factura", 1_000_000)),
            max_facturas_por_dia=int(sg.get("max_facturas_por_dia", 5)),
            max_importe_por_dia=float(sg.get("max_importe_por_dia", 3_000_000)),
            minutos_codigo=int(sg.get("minutos_codigo", 10)),
            max_intentos=int(sg.get("max_intentos", 3)),
            confirmacion=sg.get("confirmacion", "mail").strip().lower(),
        )
        if seguridad.confirmacion not in ("mail", "pantalla"):
            raise ConfigError("[seguridad] confirmacion debe ser 'mail' o 'pantalla'.")
        if seguridad.confirmacion == "pantalla" and ambiente == "produccion":
            raise ConfigError(
                "En producción la confirmación tiene que ser por mail: confirmacion = pantalla solo se permite en homologación."
            )
        concepto = int(f.get("concepto", "2"))
        if concepto not in (1, 2, 3):
            raise ConfigError("[factura] concepto debe ser 1, 2 o 3.")
        return Config(
            base=base,
            emisor=emisor,
            ambiente=ambiente,
            certificado=p(a["certificado"]),
            clave=p(a["clave"]),
            concepto=concepto,
            descripcion=f.get("descripcion", "Servicios profesionales"),
            dias_vto_pago=int(f.get("dias_vto_pago", "10")),
            base_de_datos=p(r.get("base_de_datos", "data/clarita.db")),
            carpeta_pdf=p(r.get("carpeta_pdf", "facturas")),
            email=email,
            seguridad=seguridad,
            database_url=(os.environ.get("DATABASE_URL") or r.get("database_url", "")).strip(),
        )
    except KeyError as exc:
        raise ConfigError(f"Falta el dato {exc} en {ruta}.") from exc
    except ValueError as exc:
        raise ConfigError(f"Dato inválido en {ruta}: {exc}") from exc


def _bool(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "si", "sí", "yes")
