"""Conexión de SOLO LECTURA a MongoDB Atlas agrícola (``CultivoIca_BD``).

La base agrícola contiene varias colecciones: una por mes (``enero_2026``) y,
para algunos meses, fragmentos horizontales por provincia
(``enero_2026_CHINCHA``). Por eso la conexión se establece contra la BASE DE
DATOS; la colección se elige en cada operación. ``MONGODB_AGRICOLA_COLLECTION``
se conserva solo como colección por defecto opcional (compatibilidad).

Principios (los mismos del componente portuario):
- Importar este módulo NO abre conexiones de red.
- El ``MongoClient`` se crea de forma diferida, protegido por un lock, y se
  reutiliza (pool interno). ``close()`` es idempotente.
- Los errores se traducen a excepciones propias con mensajes seguros: nunca
  incluyen la URI ni la contraseña.
- TLS y la validación de certificados quedan con los valores por defecto de
  PyMongo para ``mongodb+srv://`` (TLS activo, certificados verificados).
- Solo se exponen helpers de lectura; ``aggregate`` rechaza ``$out``/``$merge``.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import (
    AutoReconnect,
    ConfigurationError,
    ConnectionFailure,
    InvalidURI,
    OperationFailure,
    PyMongoError,
    ServerSelectionTimeoutError,
)

from backend.app.core.config import Settings
from backend.app.database.mongo_portuario import redact_uri

logger = logging.getLogger(__name__)

SERVER_SELECTION_TIMEOUT_MS = 5_000
CONNECT_TIMEOUT_MS = 5_000
SOCKET_TIMEOUT_MS = 20_000
MAX_POOL_SIZE = 20
APP_NAME = "agroport-backend-agricola"
READ_PREFERENCE = "primaryPreferred"
# El clúster rechaza de forma intermitente el handshake TLS con algunos nodos
# (AutoReconnect): se reintenta un número acotado de veces.
TRANSIENT_RETRIES = 2
RETRY_BACKOFF_SECONDS = 0.5

# Nombres aceptados: letras ASCII, dígitos y guion bajo; empiezan con letra.
# Excluye por construcción "system.*", "$", "." y caracteres de inyección.
COLLECTION_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,119}$")
WRITE_STAGES = frozenset({"$out", "$merge"})
AUTH_FAILED_CODE = 18  # AuthenticationFailed (MongoDB)
_USERINFO_RE = re.compile(r"://([^:@/\s]+)(?::([^@/\s]*))?@")

MONTHS: dict[str, int] = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "setiembre": 9, "septiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}
PROVINCES: tuple[str, ...] = ("CHINCHA", "ICA", "NAZCA", "PALPA", "PISCO")
_COLLECTION_PATTERN = re.compile(r"^(?P<month>[a-z]+)_(?P<year>\d{4})(?:_(?P<province>[A-Z]+))?$")


class MongoAgricolaError(Exception):
    """Error base de la conexión agrícola. Su mensaje es seguro para mostrar."""


class MongoAgricolaConfigError(MongoAgricolaError):
    """Faltan variables de entorno, la URI no es válida o el nombre de colección no es válido."""


class MongoAgricolaAuthError(MongoAgricolaError):
    """Credenciales rechazadas por MongoDB Atlas."""


class MongoAgricolaConnectionError(MongoAgricolaError):
    """No fue posible alcanzar el clúster (red, DNS, TLS, IP no autorizada, timeout)."""


# ------------------------------------------------------------ colecciones
@dataclass(frozen=True)
class CollectionInfo:
    """Clasificación de una colección según su nombre."""

    name: str
    kind: str  # "mensual" | "provincial" | "desconocida"
    month: str | None = None
    month_number: int | None = None
    year: int | None = None
    province: str | None = None

    @property
    def period(self) -> str | None:
        """Nombre de la colección mensual a la que pertenece (``enero_2026``)."""
        return f"{self.month}_{self.year}" if self.month else None


def validate_collection_name(name: str) -> str:
    """Devuelve ``name`` si es un nombre de colección permitido; si no, lanza error."""
    if not isinstance(name, str) or not COLLECTION_NAME_RE.fullmatch(name):
        raise MongoAgricolaConfigError(f"Nombre de colección no válido: {name!r}")
    return name


def classify_collection(name: str) -> CollectionInfo:
    """Clasifica ``mes_año`` como mensual y ``mes_año_PROVINCIA`` como provincial."""
    match = _COLLECTION_PATTERN.fullmatch(name or "")
    if not match or match["month"] not in MONTHS:
        return CollectionInfo(name=name, kind="desconocida")
    province = match["province"]
    if province is not None and province not in PROVINCES:
        return CollectionInfo(name=name, kind="desconocida")
    return CollectionInfo(
        name=name,
        kind="provincial" if province else "mensual",
        month=match["month"],
        month_number=MONTHS[match["month"]],
        year=int(match["year"]),
        province=province,
    )


def group_collections(names: Sequence[str]) -> dict[str, Any]:
    """Agrupa nombres en mensuales (ordenadas por año/mes), fragmentos y desconocidas."""
    infos = [classify_collection(n) for n in names]
    monthly = sorted(
        (i for i in infos if i.kind == "mensual"), key=lambda i: (i.year, i.month_number)
    )
    fragments: dict[str, list[CollectionInfo]] = {}
    for info in sorted((i for i in infos if i.kind == "provincial"), key=lambda i: i.name):
        fragments.setdefault(info.period, []).append(info)
    return {
        "mensuales": monthly,
        "provinciales": fragments,
        "desconocidas": sorted(i.name for i in infos if i.kind == "desconocida"),
    }


# ----------------------------------------------------------------- cliente
class MongoAgricolaClient:
    """Gestiona un ``MongoClient`` reutilizable hacia la base agrícola (multicolección)."""

    def __init__(
        self,
        uri: str,
        database: str,
        default_collection: str = "",
        *,
        client_factory: Callable[..., MongoClient] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._uri = (uri or "").strip()
        self._database_name = (database or "").strip()
        self._default_collection = (default_collection or "").strip()
        self._client_factory = client_factory
        self._sleep = sleep
        self._client: MongoClient | None = None
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings) -> MongoAgricolaClient:
        return cls(
            uri=settings.mongodb_agricola_uri,
            database=settings.mongodb_agricola_database,
            default_collection=settings.mongodb_agricola_collection,
        )

    def __repr__(self) -> str:  # Nunca exponer la URI
        return (
            f"MongoAgricolaClient(database={self._database_name!r}, "
            f"default_collection={self._default_collection!r}, "
            f"configured={self.is_configured})"
        )

    # ------------------------------------------------------------------ estado
    @property
    def database_name(self) -> str:
        return self._database_name

    @property
    def default_collection(self) -> str:
        return self._default_collection

    @property
    def missing_settings(self) -> list[str]:
        """Variables obligatorias vacías. La colección NO es obligatoria."""
        values = {
            "MONGODB_AGRICOLA_URI": self._uri,
            "MONGODB_AGRICOLA_DATABASE": self._database_name,
        }
        return [name for name, value in values.items() if not value]

    @property
    def is_configured(self) -> bool:
        return not self.missing_settings

    @property
    def is_open(self) -> bool:
        return self._client is not None

    # -------------------------------------------------------------- conexión
    def _get_client(self) -> MongoClient:
        client = self._client
        if client is not None:
            return client
        if not self.is_configured:
            raise MongoAgricolaConfigError(
                "MongoDB agrícola no configurado. Variables faltantes: "
                + ", ".join(self.missing_settings)
            )
        error: MongoAgricolaError | None = None
        with self._lock:
            if self._client is not None:
                return self._client
            factory = self._client_factory or MongoClient
            try:
                self._client = factory(
                    self._uri,
                    serverSelectionTimeoutMS=SERVER_SELECTION_TIMEOUT_MS,
                    connectTimeoutMS=CONNECT_TIMEOUT_MS,
                    socketTimeoutMS=SOCKET_TIMEOUT_MS,
                    maxPoolSize=MAX_POOL_SIZE,
                    appname=APP_NAME,
                    retryReads=True,
                    retryWrites=False,  # componente de solo lectura
                    readPreference=READ_PREFERENCE,
                    connect=False,
                )
            except (InvalidURI, ConfigurationError, ValueError) as exc:
                error = self._translate(exc)
            else:
                return self._client
        # Se lanza fuera del ``except``: así el error seguro no conserva la excepción
        # original (con la URI) ni en ``__cause__`` ni en ``__context__``.
        raise error

    def get_database(self) -> Database:
        return self._get_client()[self._database_name]

    def get_collection(self, name: str | None = None) -> Collection:
        """Colección ``name`` (validada) o la colección por defecto opcional."""
        name = name if name is not None else self._default_collection
        if not name:
            raise MongoAgricolaConfigError(
                "Indique una colección: la base agrícola tiene varias y "
                "MONGODB_AGRICOLA_COLLECTION está vacía."
            )
        validate_collection_name(name)  # antes de crear el cliente
        return self.get_database()[name]

    # ----------------------------------------------------------- lecturas
    def ping(self) -> dict[str, Any]:
        return self.run(lambda: self._get_client().admin.command("ping"))

    def list_collection_names(self) -> list[str]:
        db = self.get_database()
        return sorted(self.run(lambda: db.list_collection_names()))

    def count_documents(self, collection: str, filter: Mapping[str, Any] | None = None) -> int:
        col = self.get_collection(collection)
        return self.run(lambda: col.count_documents(dict(filter or {})))

    def find(
        self,
        collection: str,
        filter: Mapping[str, Any] | None = None,
        projection: Mapping[str, Any] | None = None,
        *,
        sort: Sequence[tuple[str, int]] | None = None,
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        col = self.get_collection(collection)

        def op() -> list[dict[str, Any]]:
            cursor = col.find(dict(filter or {}), projection, limit=limit)
            if sort:
                cursor = cursor.sort(list(sort))
            return list(cursor)

        return self.run(op)

    def aggregate(self, collection: str, pipeline: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Ejecuta un pipeline de lectura. Rechaza etapas de escritura ($out, $merge)."""
        for stage in pipeline:
            if WRITE_STAGES & set(stage):
                raise MongoAgricolaError("Pipeline rechazado: el componente es de solo lectura.")
        col = self.get_collection(collection)
        return self.run(lambda: list(col.aggregate(list(pipeline))))

    def run(self, operation: Callable[[], Any]) -> Any:
        """Ejecuta una operación de LECTURA con reintentos acotados y errores seguros."""
        error: MongoAgricolaError | None = None
        for attempt in range(TRANSIENT_RETRIES + 1):
            try:
                return operation()
            except MongoAgricolaError:
                raise
            except PyMongoError as exc:
                transient = isinstance(exc, AutoReconnect) and not isinstance(
                    exc, ServerSelectionTimeoutError
                )
                if not (transient and attempt < TRANSIENT_RETRIES):
                    error = self._translate(exc)
                    break
                logger.info(
                    "Error transitorio MongoDB agrícola (%s); reintento %d/%d",
                    type(exc).__name__, attempt + 1, TRANSIENT_RETRIES,
                )
            self._sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
        # Fuera del ``except``: sin __cause__ ni __context__ con la excepción original.
        assert error is not None
        raise error

    def close(self) -> None:
        """Cierra el cliente y su pool. Idempotente y seguro entre hilos."""
        with self._lock:
            client, self._client = self._client, None
            if client is not None:
                client.close()

    def __enter__(self) -> MongoAgricolaClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -------------------------------------------------------------- errores
    def _secrets(self) -> list[str]:
        """Usuario y contraseña de la URI (crudos y decodificados), de mayor a menor."""
        match = _USERINFO_RE.search(self._uri)
        if not match:
            return []
        values = {v for part in match.groups() if part for v in (part, unquote(part))}
        return sorted((v for v in values if len(v) >= 3), key=len, reverse=True)

    def _translate(self, exc: Exception) -> MongoAgricolaError:
        detail = redact_uri(str(exc))
        if self._uri:
            detail = detail.replace(self._uri, "<MONGODB_AGRICOLA_URI>")
        # Además, credenciales sueltas (sin esquema mongodb://) en el mensaje
        for secret in self._secrets():
            detail = detail.replace(secret, "***")
        logger.warning("Error MongoDB agrícola (%s): %s", type(exc).__name__, detail)

        message = str(exc).lower()
        # Atlas usa el código 8000 (AtlasError) para CUALQUIER error propio (p. ej. un
        # $unionWith no soportado), así que solo se considera autenticación si el
        # mensaje lo indica. El código 18 sí es exclusivo de autenticación.
        if isinstance(exc, OperationFailure) and (
            exc.code == AUTH_FAILED_CODE
            or "authentication failed" in message
            or "bad auth" in message
        ):
            return MongoAgricolaAuthError(
                "MongoDB Atlas agrícola rechazó las credenciales (usuario o contraseña)."
            )
        if isinstance(exc, (InvalidURI, ValueError)):
            return MongoAgricolaConfigError(
                "MONGODB_AGRICOLA_URI no tiene un formato válido (mongodb:// o mongodb+srv://)."
            )
        if isinstance(exc, ConfigurationError):
            return MongoAgricolaConnectionError(
                "No se pudo resolver o configurar el clúster MongoDB agrícola "
                "(DNS/SRV o parámetros de la URI)."
            )
        if isinstance(exc, ConnectionFailure):
            return MongoAgricolaConnectionError(
                "No se pudo conectar a MongoDB Atlas agrícola (red, TLS, timeout o IP "
                "no autorizada en Network Access)."
            )
        if isinstance(exc, OperationFailure):
            return MongoAgricolaError(f"MongoDB agrícola rechazó la operación (código {exc.code}).")
        return MongoAgricolaError(f"Error de MongoDB agrícola ({type(exc).__name__}).")
