"""Contrato de respuesta de ``GET {API_PREFIX}/database/status``.

La respuesta es pública: solo contiene estados, latencias y mensajes genéricos.
Nunca incluye URIs, usuarios, hosts, nombres de bases o colecciones ni excepciones.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

DatabaseState = Literal["connected", "unavailable", "not_configured"]
OverallState = Literal["healthy", "degraded", "unavailable"]


class DatabaseCheck(BaseModel):
    status: DatabaseState
    latency_ms: float | None = Field(
        default=None, ge=0,
        description="Duración del ping exitoso (reloj monotónico). null si no se pudo comprobar.",
    )
    message: str | None = Field(default=None, description="Mensaje genérico cuando no está conectada.")


class DatabaseSummary(BaseModel):
    total: int = Field(ge=0)
    connected: int = Field(ge=0)
    unavailable: int = Field(ge=0, description="Incluye unavailable y not_configured.")


class DatabaseStatusResponse(BaseModel):
    status: OverallState
    databases: dict[str, DatabaseCheck]
    summary: DatabaseSummary
    checked_at: datetime = Field(description="Instante de la comprobación, en UTC.")
