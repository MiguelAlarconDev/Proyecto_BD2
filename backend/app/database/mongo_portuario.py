"""Conexión a MongoDB Atlas portuario (infraestructura portuaria del Perú).

Principios:
- Importar este módulo NO abre conexiones de red.
- El ``MongoClient`` se crea de forma diferida (primer uso) y se reutiliza,
  aprovechando su pool de conexiones interno.
- Los errores se traducen a excepciones propias con mensajes seguros: nunca
  incluyen la URI ni la contraseña.
- Si la conexión no está configurada o Atlas no responde, la API sigue
  funcionando; solo fallan las operaciones que necesitan MongoDB.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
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

logger = logging.getLogger(__name__)

# Tiempos de espera (milisegundos)
SERVER_SELECTION_TIMEOUT_MS = 5_000
CONNECT_TIMEOUT_MS = 5_000
SOCKET_TIMEOUT_MS = 20_000
MAX_POOL_SIZE = 20
APP_NAME = "agroport-backend"
# Fuente externa de solo lectura: si el primario no responde se lee de un secundario.
READ_PREFERENCE = "primaryPreferred"
# Reintentos ante errores de red transitorios en lecturas (AutoReconnect)
TRANSIENT_RETRIES = 2
RETRY_BACKOFF_SECONDS = 0.5

# Código exclusivo de autenticación (AuthenticationFailed). Atlas usa 8000 (AtlasError)
# para CUALQUIER error propio, por lo que 8000 solo es autenticación si el mensaje lo dice.
AUTH_FAILED_CODE = 18
# Usuario autenticado sin permisos sobre la operación (p. ej. intento de escritura)
UNAUTHORIZED_CODE = 13

_CREDENTIALS_RE = re.compile(r"(mongodb(?:\+srv)?://)[^@/\s]+@", re.IGNORECASE)
_USERINFO_RE = re.compile(r"://([^:@/\s]+)(?::([^@/\s]*))?@")


def redact_uri(text: str) -> str:
    """Oculta usuario y contraseña de cualquier URI MongoDB presente en ``text``."""
    return _CREDENTIALS_RE.sub(r"\1***:***@", text)


class MongoPortuarioError(Exception):
    """Error base de la conexión portuaria. Su mensaje es seguro para mostrar."""


class MongoPortuarioConfigError(MongoPortuarioError):
    """Faltan variables de entorno o la URI no es válida."""


class MongoPortuarioAuthError(MongoPortuarioError):
    """Credenciales rechazadas por MongoDB Atlas."""


class MongoPortuarioConnectionError(MongoPortuarioError):
    """No fue posible alcanzar el clúster (red, DNS, IP no autorizada, timeout)."""


class MongoPortuarioClient:
    """Gestiona un ``MongoClient`` reutilizable hacia la colección portuaria."""

    def __init__(
        self,
        uri: str,
        database: str,
        collection: str,
        *,
        client_factory: Callable[..., MongoClient] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._uri = (uri or "").strip()
        self._database_name = (database or "").strip()
        self._collection_name = (collection or "").strip()
        self._client_factory = client_factory
        self._sleep = sleep
        self._client: MongoClient | None = None
        # Protege la creación diferida y el cierre del cliente. FastAPI ejecuta las
        # rutas síncronas en un pool de hilos: sin este lock, dos peticiones
        # simultáneas podrían crear dos MongoClient y dejar uno sin cerrar.
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings) -> MongoPortuarioClient:
        return cls(
            uri=settings.mongodb_portuario_uri,
            database=settings.mongodb_portuario_database,
            collection=settings.mongodb_portuario_collection,
        )

    def __repr__(self) -> str:  # Nunca exponer la URI
        return (
            f"MongoPortuarioClient(database={self._database_name!r}, "
            f"collection={self._collection_name!r}, configured={self.is_configured})"
        )

    # ------------------------------------------------------------------ estado
    @property
    def database_name(self) -> str:
        return self._database_name

    @property
    def collection_name(self) -> str:
        return self._collection_name

    @property
    def missing_settings(self) -> list[str]:
        values = {
            "MONGODB_PORTUARIO_URI": self._uri,
            "MONGODB_PORTUARIO_DATABASE": self._database_name,
            "MONGODB_PORTUARIO_COLLECTION": self._collection_name,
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
        # Lectura rápida sin lock: la asignación de atributos es atómica en CPython.
        client = self._client
        if client is not None:
            return client

        if not self.is_configured:
            raise MongoPortuarioConfigError(
                "MongoDB portuario no configurado. Variables faltantes: "
                + ", ".join(self.missing_settings)
            )

        error: MongoPortuarioError | None = None
        with self._lock:
            # Doble verificación: otro hilo pudo crearlo mientras esperábamos el lock.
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
                    readPreference=READ_PREFERENCE,
                    connect=False,  # sin red hasta la primera operación
                )
            except (InvalidURI, ConfigurationError, ValueError) as exc:
                error = self._translate(exc)
            else:
                return self._client
        # Se lanza fuera del ``except``: el error seguro no conserva la excepción
        # original (con la URI) ni en ``__cause__`` ni en ``__context__``.
        raise error

    def get_database(self) -> Database:
        return self._get_client()[self._database_name]

    def get_collection(self) -> Collection:
        return self.get_database()[self._collection_name]

    def ping(self) -> dict[str, Any]:
        """Ejecuta ``ping`` contra el clúster. Lanza ``MongoPortuarioError`` si falla."""
        return self.run(lambda: self._get_client().admin.command("ping"))

    def run(self, operation: Callable[[], Any]) -> Any:
        """Ejecuta una operación de LECTURA traduciendo sus errores a mensajes seguros.

        Reintenta errores de red transitorios (p. ej. handshake TLS rechazado de forma
        intermitente). No usar para escrituras: reintentarlas no es seguro.
        """
        error: MongoPortuarioError | None = None
        for attempt in range(TRANSIENT_RETRIES + 1):
            try:
                return operation()
            except MongoPortuarioError:
                raise
            except PyMongoError as exc:
                transient = isinstance(exc, AutoReconnect) and not isinstance(
                    exc, ServerSelectionTimeoutError
                )
                if not (transient and attempt < TRANSIENT_RETRIES):
                    error = self._translate(exc)
                    break
                logger.info(
                    "Error transitorio MongoDB portuario (%s); reintento %d/%d",
                    type(exc).__name__, attempt + 1, TRANSIENT_RETRIES,
                )
            self._sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
        # Fuera del ``except``: sin __cause__ ni __context__ con la excepción original.
        assert error is not None
        raise error

    def close(self) -> None:
        """Cierra el cliente y su pool. Es idempotente y seguro entre hilos.

        El cliente se desvincula bajo el lock, de modo que solo un hilo lo cierra
        y una creación concurrente no puede quedar huérfana. Una operación que
        esté en curso con el cliente cerrado fallará con un error traducido; el
        siguiente uso creará un cliente nuevo.
        """
        with self._lock:
            client, self._client = self._client, None
            if client is not None:
                client.close()

    def __enter__(self) -> MongoPortuarioClient:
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

    def _translate(self, exc: Exception) -> MongoPortuarioError:
        detail = redact_uri(str(exc))
        if self._uri:
            detail = detail.replace(self._uri, "<MONGODB_PORTUARIO_URI>")
        # Además, credenciales sueltas o codificadas (sin esquema mongodb://)
        for secret in self._secrets():
            detail = detail.replace(secret, "***")
        logger.warning("Error MongoDB portuario (%s): %s", type(exc).__name__, detail)

        message = str(exc).lower()
        if isinstance(exc, OperationFailure) and (
            exc.code == AUTH_FAILED_CODE
            or "authentication failed" in message
            or "bad auth" in message
        ):
            return MongoPortuarioAuthError(
                "Autenticación rechazada por MongoDB Atlas portuario. "
                "Verifique usuario y contraseña en MONGODB_PORTUARIO_URI."
            )
        if isinstance(exc, OperationFailure) and exc.code == UNAUTHORIZED_CODE:
            return MongoPortuarioError(
                "El usuario de MongoDB portuario no tiene permisos para esta operación "
                "(código 13)."
            )
        if isinstance(exc, (InvalidURI, ValueError)):
            return MongoPortuarioConfigError(
                "MONGODB_PORTUARIO_URI no tiene un formato válido."
            )
        if isinstance(exc, ConfigurationError):
            return MongoPortuarioConnectionError(
                "No se pudo resolver o configurar el clúster MongoDB portuario "
                "(DNS/SRV o parámetros de la URI)."
            )
        if isinstance(exc, ConnectionFailure):
            return MongoPortuarioConnectionError(
                "No se pudo conectar a MongoDB Atlas portuario (red, timeout o IP "
                "no autorizada en Network Access)."
            )
        if isinstance(exc, OperationFailure):
            return MongoPortuarioError(
                f"MongoDB portuario rechazó la operación (código {exc.code})."
            )
        return MongoPortuarioError(f"Error de MongoDB portuario ({type(exc).__name__}).")
