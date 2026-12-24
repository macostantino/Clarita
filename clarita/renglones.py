"""Los renglones del detalle de una factura: descripción, cantidad y precio unitario.

A ARCA una Factura C le informa solo el importe total; los renglones se guardan y se imprimen en el PDF. El total de la
factura es SIEMPRE la suma de los renglones: no se puede cargar aparte.
"""
from __future__ import annotations

import json
from decimal import Decimal

from clarita.facturador import parsear_monto

MAXIMO = 10                # lo que entra cómodo en una hoja
LARGO_DESCRIPCION = 500


def validar(crudos) -> list[dict]:
    """Revisa lo que llegó de la página y devuelve los renglones con los números normalizados (como texto)."""
    if not isinstance(crudos, list) or not crudos:
        raise ValueError("La factura necesita al menos un renglón de detalle.")
    if len(crudos) > MAXIMO:
        raise ValueError(f"Se pueden cargar hasta {MAXIMO} renglones por factura.")
    salida = []
    for i, r in enumerate(crudos, 1):
        r = r if isinstance(r, dict) else {}
        descripcion = " ".join(str(r.get("descripcion") or "").split())
        if not descripcion:
            raise ValueError(f"Falta la descripción del renglón {i}.")
        if len(descripcion) > LARGO_DESCRIPCION:
            raise ValueError(f"La descripción del renglón {i} es demasiado larga.")
        try:
            cantidad = parsear_monto(str(r.get("cantidad") or ""))
            precio = parsear_monto(str(r.get("precio") or ""))
        except ArithmeticError as exc:   # números disparatados («1e999»)
            raise ValueError(f"Revisá la cantidad y el precio del renglón {i}.") from exc
        except ValueError as exc:
            raise ValueError(f"Renglón {i}: la cantidad y el precio tienen que ser números mayores a cero.") from exc
        salida.append({"descripcion": descripcion, "cantidad": str(cantidad), "precio": str(precio)})
    return salida


def subtotal(r: dict) -> Decimal:
    return (Decimal(r["cantidad"]) * Decimal(r["precio"])).quantize(Decimal("0.01"))


def total(lista: list[dict]) -> Decimal:
    return sum((subtotal(r) for r in lista), Decimal("0.00"))


def descripcion(lista: list[dict]) -> str:
    """En una sola línea, para el resumen y la lista de facturas."""
    return "; ".join(r["descripcion"] for r in lista)


def a_json(lista: list[dict] | None) -> str | None:
    return json.dumps(lista, ensure_ascii=False) if lista else None


def de_json(texto) -> list[dict] | None:
    return json.loads(texto) if texto else None
