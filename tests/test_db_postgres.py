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
    db.con.execute("TRUNCATE facturas, clientes RESTART IDENTITY CASCADE")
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
