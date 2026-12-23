"""Pruebas de la base Postgres. Se saltean si no hay TEST_DATABASE_URL.

Usá una base DESCARTABLE (se borran sus tablas):
  TEST_DATABASE_URL=postgresql://usuario@localhost/clarita_test python -m pytest
"""
import os
import tempfile
from pathlib import Path

import pytest

from clarita.db import DB, copiar

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="sin TEST_DATABASE_URL")


@pytest.fixture
def pg():
    db = DB(URL)
    db.con.execute("TRUNCATE pedidos, facturas, clientes RESTART IDENTITY CASCADE")
    yield db
    db.cerrar()


def _factura(db, cliente_id, numero=1):
    return db.registrar_factura(
        cliente_id=cliente_id, ambiente="homologacion", fecha="2026-12-21", punto_venta=1,
        tipo_cbte=11, numero=numero, importe=150000.5, concepto=2, descripcion="x",
        cae="123", cae_vto="2026-12-31", pdf="a.pdf",
    )


def test_clientes_y_facturas(pg):
    c = pg.agregar_cliente("José Pérez", 80, 30500010912, 1, "j@x.com")
    assert pg.buscar_cliente("jose").id == c.id
    _factura(pg, c.id)
    assert float(pg.facturas()[0]["importe"]) == 150000.5
    with pytest.raises(ValueError):
        pg.borrar_cliente(c.id)
    with pytest.raises(Exception):  # número repetido
        _factura(pg, c.id)
    pg.editar_cliente(c.id, email="nuevo@x.com")
    assert pg.cliente(c.id).email == "nuevo@x.com"


def test_migracion_desde_sqlite(pg):
    lite = DB(Path(tempfile.mkdtemp()) / "o.db")
    a = lite.agregar_cliente("Ana López", 80, 27112223334, 6)
    _factura(lite, a.id, numero=7)
    assert copiar(lite, pg) == (1, 1)
    assert copiar(lite, pg) == (0, 0)  # repetir no duplica
    assert pg.agregar_cliente("Nuevo", 99, 0, 5).id == 2  # la secuencia sigue


def test_resumen_y_pedidos(pg):
    from decimal import Decimal

    a = pg.agregar_cliente("Ana", 96, 1, 5)
    _factura(pg, a.id, numero=1)
    r = pg.resumen("2026-12-01", "2026-12-31", "homologacion")
    assert r["total"] == Decimal("150000.50") and r["por_cliente"][0]["cliente"] == "Ana"
    pid = pg.crear_pedido(a.id, 1000, "x")
    assert pg.pasar_estado(pid, "pendiente", "confirmado") is True
    assert pg.pasar_estado(pid, "pendiente", "confirmado") is False  # solo uno gana
    assert pg.emitido_hoy("2026-12-21", "homologacion")[0] == 2  # 1 factura + 1 pedido confirmado


def test_cuenta_de_intentos_fallidos(pg):
    """El ingreso depende de estas consultas: un «%» literal rompía psycopg y nadie podía entrar."""
    pg.con.execute("TRUNCATE intentos_auth")
    for origen, ok in (("1.2.3.4", False), ("1.2.3.4", True), ("emerg:1.2.3.4", False)):
        pg.registrar_intento(origen, ok, "2026-12-23T10:00:00")
    assert pg.fallos_recientes("2026-01-01") == 1
    assert pg.fallos_recientes("2026-01-01", "1.2.3.4") == 1
    assert pg.fallos_emergencia("2026-01-01") == 1
    assert pg.fallos_emergencia("2026-01-01", "emerg:1.2.3.4") == 1
