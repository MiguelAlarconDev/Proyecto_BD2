"""Modelo de dominio de un registro portuario en una fecha de corte.

Cada instancia corresponde a UN documento de la colección
``infraestructura_portuaria``: un terminal tal como fue reportado en una
``fecha_corte``. No representa una identidad permanente del terminal entre
periodos (ver docs/database/mongodb-portuario.md, Q1-Q5).

Se usa Pydantic (ya presente en el proyecto vía FastAPI) en lugar de dataclasses
porque aporta validación declarativa (rangos, patrones, enumeraciones), errores
estructurados por campo y serialización directa para los futuros esquemas de la API.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Ambito(StrEnum):
    MARITIMO = "Marítimo"
    FLUVIAL = "Fluvial"
    LACUSTRE = "Lacustre"


class TipoUso(StrEnum):
    PUBLICO = "Público"
    PRIVADO = "Privado"


class Alcance(StrEnum):
    REGIONAL = "Regional"
    NACIONAL = "Nacional"


class Titularidad(StrEnum):
    PRIVADO = "Privado"
    PUBLICO = "Público"
    PUBLICO_CONCESIONADO = "Público (Concesionado)"


class EstadoConservacion(StrEnum):
    BUENO = "Bueno"
    REGULAR = "Regular"
    MALO = "Malo"
    EN_PROYECTO = "En proyecto"


class TerminalPortuario(BaseModel):
    """Registro portuario normalizado, independiente del esquema de MongoDB.

    Convenciones:
    - ``None`` significa **desconocido o no reportado**; nunca equivale a ``False``.
    - ``valores_originales`` guarda el valor crudo de cada campo cuyo valor
      normalizado difiere del original (trazabilidad).
    - ``advertencias`` lista problemas de calidad no bloqueantes del registro.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    # --- Identificación del registro (no del terminal) ---
    id: str = Field(min_length=1, description="_id de MongoDB como texto; identificador único del registro")
    correlativo_origen: int = Field(ge=0, description="ID_TERMINAL: correlativo por fila, NO identifica al terminal")
    fecha_corte: date = Field(description="FECHA_CORTE convertida desde AAAAMMDD")
    codigo_puerto: str = Field(min_length=1, description="CODIGO_PUERTO; no es único ni estable entre periodos")
    nombre_terminal: str = Field(min_length=1)
    etiqueta_terminal: str | None = Field(default=None, description="LABEL_TERMINAL")
    tipo_terminal: str = Field(min_length=1, description="TIPO_TERMINAL con mayúsculas normalizadas")

    # --- Ubicación administrativa (códigos con ceros iniciales preservados) ---
    codigo_departamento: str = Field(pattern=r"^\d{2}$")
    departamento: str | None = Field(
        default=None, description="Nombre derivado del catálogo de ubigeo INEI; None si el código no figura"
    )
    codigo_provincia: str | None = Field(default=None, pattern=r"^\d{4}$")
    codigo_distrito: str | None = Field(default=None, pattern=r"^\d{6}$")
    localidad: str | None = None

    # --- Ubicación geográfica (WGS84, rangos globales: no se asume Perú) ---
    latitud: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitud: float = Field(ge=-180, le=180, allow_inf_nan=False)

    # --- Clasificación ---
    ambito: Ambito
    uso: TipoUso
    alcance: Alcance | None = None
    trafico: list[str] = Field(min_length=1, description="Categorías de TRAFICO, sin duplicados")
    actividad: str | None = None
    subactividad: str | None = None

    # --- Estado operativo ---
    estado_base: str = Field(min_length=1, description="Parte principal de ESTADO, p. ej. 'Operativo'")
    estado_observaciones: list[str] = Field(default_factory=list, description="Matices entre paréntesis de ESTADO")
    estado_conservacion: EstadoConservacion | None = None

    # --- Titularidad y gestión ---
    titularidad: Titularidad | None = None
    administrador: str | None = None
    es_concesionado: bool | None = Field(
        default=None, description="ES_CONCES: '1'→True, '0'→False, '-1'→None (no aplica)"
    )

    # --- Indicadores regulatorios (solo reportados desde el corte 2026-06-30) ---
    transporte_cabotaje: bool | None = None
    infraestructura_basica: bool | None = None
    autorizado: bool | None = None
    spn: bool | None = Field(default=None, description="Parte Si/No de SPN")
    spn_observaciones: list[str] = Field(default_factory=list)

    # --- Trazabilidad y calidad ---
    valores_originales: dict[str, Any] = Field(default_factory=dict)
    advertencias: list[str] = Field(default_factory=list)

    @property
    def coordenadas(self) -> tuple[float, float]:
        """(latitud, longitud)."""
        return (self.latitud, self.longitud)
