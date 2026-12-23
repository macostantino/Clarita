"""Hora de Argentina (UTC-3, sin horario de verano), para que fechas y avisos coincidan con lo que ves vos.

El servidor de Vercel corre en UTC: entre las 21 y las 24 de acá ya es «mañana» para él. Se usa un desfase fijo y no
`zoneinfo` porque el entorno de Vercel puede no traer la base de zonas horarias.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

AR = timezone(timedelta(hours=-3))


def ahora() -> datetime:
    return datetime.now(AR).replace(tzinfo=None)


def hoy() -> date:
    return ahora().date()
