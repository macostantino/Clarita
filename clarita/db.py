"""Base de datos SQLite de clientes y facturas emitidas."""
from __future__ import annotations

import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS clientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    doc_tipo INTEGER NOT NULL,
    doc_nro INTEGER NOT NULL,
    condicion_iva INTEGER NOT NULL,
    email TEXT,
    domicilio TEXT,
    creado TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS facturas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    ambiente TEXT NOT NULL,
    fecha TEXT NOT NULL,
    punto_venta INTEGER NOT NULL,
    tipo_cbte INTEGER NOT NULL,
    numero INTEGER NOT NULL,
    importe REAL NOT NULL,
    concepto INTEGER NOT NULL,
    descripcion TEXT,
    cae TEXT NOT NULL,
    cae_vto TEXT NOT NULL,
    pdf TEXT,
    creado TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (ambiente, punto_venta, tipo_cbte, numero)
);
"""


@dataclass
class Cliente:
    id: int
    nombre: str
    doc_tipo: int
    doc_nro: int
    condicion_iva: int
    email: str | None
    domicilio: str | None


def _normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in t if not unicodedata.combining(c)).lower().strip()


class DB:
    def __init__(self, ruta: str | Path):
        ruta = Path(ruta)
        if str(ruta) != ":memory:":
            ruta.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(ruta))
        self.con.row_factory = sqlite3.Row
        self.con.executescript(ESQUEMA)

    # --- clientes ---
    def agregar_cliente(self, nombre, doc_tipo, doc_nro, condicion_iva, email=None, domicilio=None) -> Cliente:
        cur = self.con.execute(
            "INSERT INTO clientes (nombre, doc_tipo, doc_nro, condicion_iva, email, domicilio) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (nombre.strip(), doc_tipo, int(doc_nro), condicion_iva, email, domicilio),
        )
        self.con.commit()
        return self.cliente(cur.lastrowid)

    def editar_cliente(self, cliente_id: int, **campos) -> Cliente:
        permitidos = {"nombre", "doc_tipo", "doc_nro", "condicion_iva", "email", "domicilio"}
        campos = {k: v for k, v in campos.items() if k in permitidos and v is not None}
        if campos:
            sets = ", ".join(f"{k} = ?" for k in campos)
            self.con.execute(f"UPDATE clientes SET {sets} WHERE id = ?", (*campos.values(), cliente_id))
            self.con.commit()
        return self.cliente(cliente_id)

    def borrar_cliente(self, cliente_id: int) -> None:
        if self.con.execute("SELECT 1 FROM facturas WHERE cliente_id = ?", (cliente_id,)).fetchone():
            raise ValueError("El cliente tiene facturas emitidas; no se puede borrar.")
        self.con.execute("DELETE FROM clientes WHERE id = ?", (cliente_id,))
        self.con.commit()

    def cliente(self, cliente_id: int) -> Cliente:
        fila = self.con.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
        if not fila:
            raise LookupError(f"No existe el cliente #{cliente_id}.")
        return _cliente(fila)

    def clientes(self) -> list[Cliente]:
        return [_cliente(f) for f in self.con.execute("SELECT * FROM clientes ORDER BY nombre")]

    def buscar_cliente(self, texto: str) -> Cliente:
        """Busca por id, documento o nombre (sin importar mayúsculas ni acentos)."""
        texto = texto.strip()
        if texto.startswith("#") and texto[1:].isdigit():
            return self.cliente(int(texto[1:]))
        todos = self.clientes()
        digitos = texto.replace("-", "").replace(".", "")
        if digitos.isdigit():
            por_doc = [c for c in todos if str(c.doc_nro) == digitos]
            if len(por_doc) == 1:
                return por_doc[0]
        q = _normalizar(texto)
        exactos = [c for c in todos if _normalizar(c.nombre) == q]
        if len(exactos) == 1:
            return exactos[0]
        parciales = [c for c in todos if all(p in _normalizar(c.nombre) for p in q.split())]
        if len(parciales) == 1:
            return parciales[0]
        if not parciales:
            raise LookupError(f"No encontré ningún cliente que coincida con '{texto}'.")
        nombres = "; ".join(f"#{c.id} {c.nombre}" for c in parciales)
        raise LookupError(f"Hay varios clientes que coinciden con '{texto}': {nombres}. Usá #id.")

    # --- facturas ---
    def registrar_factura(self, **f) -> int:
        cols = ", ".join(f)
        marcas = ", ".join("?" for _ in f)
        cur = self.con.execute(f"INSERT INTO facturas ({cols}) VALUES ({marcas})", tuple(f.values()))
        self.con.commit()
        return cur.lastrowid

    def facturas(self, limite: int = 20) -> list[sqlite3.Row]:
        return list(
            self.con.execute(
                "SELECT f.*, c.nombre AS cliente FROM facturas f JOIN clientes c ON c.id = f.cliente_id "
                "ORDER BY f.id DESC LIMIT ?",
                (limite,),
            )
        )


def _cliente(fila: sqlite3.Row) -> Cliente:
    return Cliente(
        id=fila["id"],
        nombre=fila["nombre"],
        doc_tipo=fila["doc_tipo"],
        doc_nro=fila["doc_nro"],
        condicion_iva=fila["condicion_iva"],
        email=fila["email"],
        domicilio=fila["domicilio"],
    )
