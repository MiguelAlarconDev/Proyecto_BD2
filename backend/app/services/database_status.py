"""Comprobación de disponibilidad de las tres bases de datos (solo lectura).

Reutiliza el ``ping()`` de cada cliente existente (MongoDB: comando ``ping``;
PostgreSQL: ``SELECT 1``) con sus timeouts y reintentos acotados. Las funciones
son síncronas y puras salvo el ping; el router las ejecuta en paralelo.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from backend.app.schemas.database_status import (
    DatabaseCheck,
    DatabaseStatusResponse,
    DatabaseSummary,
)

logger = logging.getLogger(__name__)

#: Nombre público (sin nombres internos de bases ni colecciones) -> atributo de app.state
DATABASES: dict[str, str] = {
    "agricola": "mongo_agricola",
    "portuario": "mongo_portuario",
    "postgresql": "postgresql",
}
MSG_NOT_CONFIGURED = "Configuración ausente."
MSG_UNAVAILABLE = "Conexión no disponible."


class PingableClient(Protocol):
    @property
    def is_configured(self) -> bool: ...

    def ping(self) -> Any: ...


def check_database(client: PingableClient, clock: Callable[[], float] = time.perf_counter) -> DatabaseCheck:
    """Comprueba una base de datos. Nunca lanza excepciones.

    - Sin configuración: ``not_configured``, sin intentar conectar ni medir latencia.
    - Ping correcto: ``connected`` con la latencia medida con reloj monotónico.
    - Cualquier error: ``unavailable`` con un mensaje genérico. Los clientes ya
      registran el detalle sanitizado; aquí solo se registra el tipo de excepción.
    """
    if not client.is_configured:
        return DatabaseCheck(status="not_configured", message=MSG_NOT_CONFIGURED)
    start = clock()
    try:
        result = client.ping()
    except Exception as exc:  # aislamiento: un fallo no debe afectar a las demás
        logger.warning("Comprobación de base de datos fallida (%s)", type(exc).__name__)
        return DatabaseCheck(status="unavailable", message=MSG_UNAVAILABLE)
    elapsed_ms = (clock() - start) * 1000
    if not _ping_ok(result):
        return DatabaseCheck(status="unavailable", message=MSG_UNAVAILABLE)
    return DatabaseCheck(status="connected", latency_ms=round(elapsed_ms, 1))


def _ping_ok(result: Any) -> bool:
    """MongoDB devuelve ``{"ok": 1}``; PostgreSQL devuelve ``True``."""
    if isinstance(result, Mapping):
        return result.get("ok") in (1, 1.0, True)
    return result is True


def build_response(checks: Mapping[str, DatabaseCheck], checked_at: Any) -> DatabaseStatusResponse:
    """Calcula el estado general y el resumen a partir de los resultados individuales."""
    connected = sum(c.status == "connected" for c in checks.values())
    total = len(checks)
    if connected == total and total > 0:
        overall = "healthy"
    elif connected == 0:
        overall = "unavailable"
    else:
        overall = "degraded"
    return DatabaseStatusResponse(
        status=overall,
        databases=dict(checks),
        summary=DatabaseSummary(total=total, connected=connected, unavailable=total - connected),
        checked_at=checked_at,
    )
