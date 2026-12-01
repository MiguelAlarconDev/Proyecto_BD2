"""Cliente PostgreSQL (Supabase) sencillo, sin ORM, basado en Psycopg 3.

Principios:
- Importar este módulo o crear la app NO abre conexiones.
- Conexiones bajo demanda: una conexión corta por operación, cerrada siempre al
  terminar. No hay pool: el volumen académico no lo justifica y Supabase ya ofrece
  un pooler (Supavisor) del lado del servidor.
- TLS obligatorio: ``sslmode=require`` salvo que la URI pida algo más estricto
  (``verify-ca``/``verify-full``). Se rechazan ``disable``, ``allow`` y ``prefer``.
- Lectura por defecto en transacciones ``READ ONLY``: el servidor rechaza cualquier
  escritura. Las escrituras futuras usarán ``transaction()`` de forma explícita.
- Consultas siempre parametrizadas (``%s`` + parámetros, o ``psycopg.sql`` para
  identificadores). Nunca se concatena texto del usuario en el SQL.
- Errores traducidos a excepciones propias con mensajes seguros, lanzadas fuera
  del ``except``: sin URI, usuario, contraseña ni host, y sin la excepción original
  en ``__cause__`` ni ``__context__``.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, TypeVar
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
from psycopg import errors as pg_errors
from psycopg import sql
from psycopg.rows import dict_row

from backend.app.core.config import Settings

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 10
STATEMENT_TIMEOUT_MS = 15_000
APPLICATION_NAME = "agroport-backend"
VALID_SCHEMES = frozenset({"postgres", "postgresql"})
STRONG_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
INSECURE_SSLMODES = frozenset({"disable", "allow", "prefer"})

Query = str | sql.Composable
Params = Sequence[Any] | Mapping[str, Any] | None
T = TypeVar("T")
# Fallos de autenticación al conectar (sin SQLSTATE; mensajes localizados, sin tildes)
_AUTH_PATTERNS = (
    re.compile(r"password authentication failed"),
    # Servidor en español. En Windows libpq puede entregar el texto con caracteres
    # mal decodificados (autentificaci?n ... fall?), por eso el patrón es tolerante.
    re.compile(r"autentic\w*\s+password\s+fall"),
    re.compile(r"autentific\w*\s+password\s+fall"),
    re.compile(r"autentic\w*\s+(por\s+)?contras\w*\s+fall"),
    re.compile(r"tenant or user not found"),            # Supavisor (pooler de Supabase)
)


class PostgreSQLError(Exception):
    """Error base del cliente PostgreSQL. Su mensaje es seguro para mostrar."""


class PostgreSQLConfigError(PostgreSQLError):
    """POSTGRESQL_URI ausente, mal formada o sin TLS."""


class PostgreSQLAuthError(PostgreSQLError):
    """Credenciales rechazadas por el servidor."""


class PostgreSQLConnectionError(PostgreSQLError):
    """No fue posible alcanzar el servidor (red, DNS, IPv6, TLS, timeout)."""


class PostgreSQLPermissionError(PostgreSQLError):
    """El rol no tiene privilegios para la operación (incluye escribir en solo lectura)."""


def describe_uri(uri: str) -> dict[str, Any]:
    """Estructura de la URI SIN valores sensibles (para diagnóstico).

    Nunca lanza excepciones: ``urlsplit`` y ``SplitResult.port`` pueden lanzar
    ``ValueError`` con fragmentos de la URI en el mensaje (p. ej. una URI sin ``@``
    hace que la contraseña se interprete como puerto). Una URI que no se puede
    analizar se informa como ``tipo_host = "invalida"``, sin valores.
    """
    try:
        parts = urlsplit((uri or "").strip())
        port = parts.port
        host = parts.hostname or ""
        query = parse_qs(parts.query)
    except ValueError:
        return {"esquema": None, "tipo_host": "invalida", "puerto": None, "usuario": False,
                "contrasena": False, "base_de_datos": False, "sslmode": None}
    if host.endswith(".pooler.supabase.com"):
        kind = "supabase-pooler-session" if port == 5432 else "supabase-pooler-transaction"
    elif re.fullmatch(r"db\.[a-z0-9]+\.supabase\.co", host):
        kind = "supabase-directa"
    else:
        kind = "otro" if host else "sin-host"
    return {
        "esquema": parts.scheme,
        "tipo_host": kind,
        "puerto": port,
        "usuario": bool(parts.username),
        "contrasena": bool(parts.password),
        "base_de_datos": bool(parts.path.strip("/")),
        "sslmode": (query.get("sslmode") or [None])[0],
    }


class PostgreSQLClient:
    """Abre conexiones cortas y seguras a PostgreSQL bajo demanda."""

    def __init__(
        self,
        uri: str,
        *,
        connect: Callable[..., psycopg.Connection] | None = None,
        connect_timeout: int = CONNECT_TIMEOUT_S,
        statement_timeout_ms: int = STATEMENT_TIMEOUT_MS,
    ) -> None:
        self._uri = (uri or "").strip()
        self._connect = connect or psycopg.connect
        self._connect_timeout = connect_timeout
        self._statement_timeout_ms = statement_timeout_ms

    @classmethod
    def from_settings(cls, settings: Settings) -> PostgreSQLClient:
        return cls(settings.postgresql_uri)

    def __repr__(self) -> str:  # Nunca exponer la URI
        return f"PostgreSQLClient(configured={self.is_configured})"

    # ------------------------------------------------------------------ estado
    @property
    def missing_settings(self) -> list[str]:
        return [] if self._uri else ["POSTGRESQL_URI"]

    @property
    def is_configured(self) -> bool:
        return not self.missing_settings

    def describe(self) -> dict[str, Any]:
        return describe_uri(self._uri)

    def _connection_kwargs(self) -> dict[str, Any]:
        """Valida la URI y devuelve los parámetros de conexión (TLS obligatorio)."""
        if not self.is_configured:
            raise PostgreSQLConfigError("PostgreSQL no configurado. Variable faltante: POSTGRESQL_URI")
        info = self.describe()
        if info["esquema"] not in VALID_SCHEMES or info["tipo_host"] in ("sin-host", "invalida"):
            raise PostgreSQLConfigError(
                "POSTGRESQL_URI no tiene un formato válido (postgresql://usuario:contraseña@host:puerto/base)."
            )
        sslmode = info["sslmode"]
        if sslmode in INSECURE_SSLMODES:
            raise PostgreSQLConfigError(
                f"POSTGRESQL_URI usa sslmode={sslmode}: se exige TLS (require, verify-ca o verify-full)."
            )
        return {
            "sslmode": sslmode if sslmode in STRONG_SSLMODES else "require",
            "connect_timeout": self._connect_timeout,
            "application_name": APPLICATION_NAME,
            # Compatible con el pooler en modo transacción (sin sentencias preparadas)
            "prepare_threshold": None,
            "autocommit": False,
        }

    # -------------------------------------------------------------- conexión
    @contextmanager
    def connection(self, *, read_only: bool = True) -> Iterator[psycopg.Connection]:
        """Conexión con una transacción: confirma al salir bien y deshace ante error.

        Con ``read_only=True`` (por defecto) la transacción es ``READ ONLY``.
        La conexión se cierra siempre. Nivel bajo: preferir ``run()``, que además
        garantiza que el error seguro no arrastre la excepción original.
        """
        kwargs = self._connection_kwargs()
        conn: psycopg.Connection | None = None
        error: PostgreSQLError | None = None
        try:
            conn = self._connect(self._uri, **kwargs)
            conn.read_only = read_only  # antes de la primera sentencia
            conn.execute(
                sql.SQL("SET LOCAL statement_timeout = {}").format(
                    sql.Literal(int(self._statement_timeout_ms))
                )
            )
        except psycopg.Error as exc:
            error = self._translate(exc, connecting=True)
        if error is not None:
            self._close_quietly(conn)
            raise error

        try:
            yield conn
            conn.commit()
        except psycopg.Error as exc:
            error = self._translate(exc)
            self._rollback_quietly(conn)
        except BaseException:
            self._rollback_quietly(conn)
            raise
        finally:
            self._close_quietly(conn)
        if error is not None:
            raise error

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection]:
        """Transacción de LECTURA/ESCRITURA para fases futuras (CRUD).

        Equivale a ``run(operacion, read_only=False)`` en forma de bloque ``with``.
        """
        with self.connection(read_only=False) as conn:
            yield conn

    # ----------------------------------------------------------- consultas
    def run(self, operation: Callable[[psycopg.Connection], T], *, read_only: bool = True) -> T:
        """Ejecuta ``operation(conn)`` en una transacción y devuelve su resultado.

        Es la forma recomendada de usar el cliente. Un error SQL dentro de un bloque
        ``with connection()`` se traduce mientras la excepción original sigue "en
        vuelo", y Python la enlaza en ``__context__``. Aquí el error seguro se
        captura cuando el gestor de contexto ya terminó y se relanza sin cadena.
        """
        error: PostgreSQLError | None = None
        try:
            with self.connection(read_only=read_only) as conn:
                return operation(conn)
        except PostgreSQLError as exc:
            error = exc
        error.__cause__ = None
        error.__context__ = None
        raise error

    def fetch_all(self, query: Query, params: Params = None) -> list[dict[str, Any]]:
        """Ejecuta una consulta parametrizada de solo lectura y devuelve filas como dict."""
        def operation(conn: psycopg.Connection) -> list[dict[str, Any]]:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(query, params)
                return cur.fetchall()

        return self.run(operation, read_only=True)

    def fetch_one(self, query: Query, params: Params = None) -> dict[str, Any] | None:
        rows = self.fetch_all(query, params)
        return rows[0] if rows else None

    def ping(self) -> bool:
        """Comprueba la conexión con ``SELECT 1``."""
        row = self.fetch_one("SELECT 1 AS ok")
        return bool(row and row["ok"] == 1)

    # -------------------------------------------------------------- errores
    @staticmethod
    def _close_quietly(conn: psycopg.Connection | None) -> None:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover - el cierre nunca debe enmascarar errores
                logger.debug("Error al cerrar la conexión PostgreSQL", exc_info=False)

    @staticmethod
    def _rollback_quietly(conn: psycopg.Connection | None) -> None:
        if conn is not None and not conn.closed:
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                logger.debug("Error al deshacer la transacción PostgreSQL", exc_info=False)

    def _secrets(self) -> list[str]:
        """URI, usuario, contraseña (crudos y decodificados), host y referencia del
        proyecto, de mayor a menor.

        Se extraen con operaciones de texto, sin ``urlsplit``, para que funcione
        también con URIs mal formadas (sin ``@``, IPv6 roto, formato ``clave=valor``).
        """
        values = {self._uri}
        match = re.match(r"^[a-z][a-z0-9+.-]*://([^/?#]*)", self._uri, re.IGNORECASE)
        if match:
            userinfo, at, hostport = match.group(1).rpartition("@")
            if at:
                user, _, password = userinfo.partition(":")
                # Fragmentos también: una contraseña con "@" sin codificar se parte
                values |= {user, password, *re.split(r"[:@]", userinfo)}
                values.add(re.sub(r":\d*$", "", hostport).strip("[]"))
            else:
                # Sin "@": la contraseña podría estar donde se esperaba el puerto
                values |= set(re.split(r"[:@]", match.group(1)))
        # Formato clave=valor de libpq (host=... user=... password=...)
        values |= set(re.findall(r"\b(?:password|user|host)\s*=\s*'?([^\s']+)", self._uri))
        # Referencia del proyecto Supabase (postgres.<ref> o db.<ref>.supabase.co)
        values |= set(re.findall(r"(?:postgres\.|db\.)([a-z0-9]{10,})", self._uri))
        values |= {unquote(v) for v in values}
        return sorted((v for v in values if v and len(v) >= 3), key=len, reverse=True)

    def sanitize(self, text: str) -> str:
        for secret in self._secrets():
            text = text.replace(secret, "***")
        return re.sub(r"(postgres(?:ql)?://)[^@\s/]+@", r"\1***@", text)

    def _translate(self, exc: Exception, *, connecting: bool = False) -> PostgreSQLError:
        sqlstate = getattr(exc, "sqlstate", None)
        if connecting and isinstance(exc, psycopg.ProgrammingError):
            # libpq rechazó la cadena de conexión (opción inválida, URI mal formada)
            logger.warning("Error PostgreSQL (%s): cadena de conexión no válida: %s",
                           type(exc).__name__, self.sanitize(str(exc)))
            return PostgreSQLConfigError(
                "POSTGRESQL_URI contiene parámetros de conexión no válidos.")
        logger.warning(
            "Error PostgreSQL (%s, SQLSTATE %s): %s",
            type(exc).__name__, sqlstate, self.sanitize(str(exc)),
        )
        message = str(exc).lower()
        # Al conectar no hay SQLSTATE y el texto llega en el idioma del servidor
        plain = unicodedata.normalize("NFKD", message).encode("ascii", "ignore").decode()
        if sqlstate == "28P01" or any(p.search(plain) for p in _AUTH_PATTERNS):
            return PostgreSQLAuthError("PostgreSQL rechazó las credenciales (usuario o contraseña).")
        if sqlstate in ("28000",) or "no pg_hba.conf entry" in message:
            return PostgreSQLAuthError("PostgreSQL rechazó la autenticación para este rol u origen.")
        if isinstance(exc, (pg_errors.InsufficientPrivilege, pg_errors.ReadOnlySqlTransaction)):
            return PostgreSQLPermissionError(
                f"Operación no permitida para el rol o en transacción de solo lectura (SQLSTATE {sqlstate})."
            )
        if isinstance(exc, pg_errors.QueryCanceled):
            return PostgreSQLError(f"La consulta superó el tiempo máximo (SQLSTATE {sqlstate}).")
        # Solo es un fallo de conexión si no hay SQLSTATE (error al conectar) o si es de la
        # clase 08. Otros OperationalError (40001 serialización, 40P01 interbloqueo, 53xxx
        # recursos) son errores del servidor y conservan su SQLSTATE.
        if isinstance(exc, psycopg.OperationalError) and (sqlstate is None or sqlstate.startswith("08")):
            hint = ""
            if "network is unreachable" in message or "timeout" in message or "timed out" in message:
                hint = " Si la URI es la conexión directa de Supabase (solo IPv6), use la del Session Pooler."
            return PostgreSQLConnectionError(
                "No se pudo conectar a PostgreSQL (red, DNS, IPv6, TLS o timeout)." + hint
            )
        if isinstance(exc, psycopg.ProgrammingError | psycopg.DataError | psycopg.IntegrityError):
            return PostgreSQLError(f"PostgreSQL rechazó la consulta (SQLSTATE {sqlstate}).")
        return PostgreSQLError(f"Error de PostgreSQL ({type(exc).__name__}, SQLSTATE {sqlstate}).")
