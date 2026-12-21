"""Códigos de ARCA usados por WSFE."""
from __future__ import annotations

FACTURA_C = 11

TIPOS_DOC = {
    "CUIT": 80,
    "CUIL": 86,
    "DNI": 96,
    "SIN_IDENTIFICAR": 99,  # Consumidor final sin identificar (DocNro 0)
}
TIPOS_DOC_NOMBRE = {v: k for k, v in TIPOS_DOC.items()}

# CondicionIVAReceptorId (obligatorio, RG 5616). Clave corta -> (código, descripción)
CONDICIONES_IVA = {
    "ri": (1, "IVA Responsable Inscripto"),
    "exento": (4, "IVA Sujeto Exento"),
    "consumidor_final": (5, "Consumidor Final"),
    "monotributo": (6, "Responsable Monotributo"),
    "no_categorizado": (7, "Sujeto No Categorizado"),
    "proveedor_exterior": (8, "Proveedor del Exterior"),
    "cliente_exterior": (9, "Cliente del Exterior"),
    "iva_liberado": (10, "IVA Liberado - Ley N° 19.640"),
    "monotributo_social": (13, "Monotributista Social"),
    "iva_no_alcanzado": (15, "IVA No Alcanzado"),
    "monotributo_promovido": (16, "Monotributo Trabajador Independiente Promovido"),
}
CONDICION_POR_CODIGO = {cod: desc for cod, desc in CONDICIONES_IVA.values()}

CONCEPTOS = {1: "Productos", 2: "Servicios", 3: "Productos y Servicios"}


def condicion(clave: str) -> tuple[int, str]:
    clave = clave.strip().lower().replace(" ", "_").replace("-", "_")
    if clave not in CONDICIONES_IVA:
        opciones = ", ".join(CONDICIONES_IVA)
        raise ValueError(f"Condición IVA '{clave}' desconocida. Opciones: {opciones}")
    return CONDICIONES_IVA[clave]


def validar_cuit(cuit: str | int) -> bool:
    s = str(cuit).replace("-", "").strip()
    if len(s) != 11 or not s.isdigit():
        return False
    pesos = [5, 4, 3, 2, 7, 6, 5, 4, 3, 2]
    total = sum(int(d) * p for d, p in zip(s[:10], pesos))
    dv = 11 - total % 11
    dv = {11: 0, 10: 9}.get(dv, dv)
    return dv == int(s[10])
