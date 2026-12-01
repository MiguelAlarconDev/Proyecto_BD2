"""Pruebas unitarias del cliente PostgreSQL (sin red: ``connect`` falso)."""

from __future__ import annotations

import logging
import subprocess
import sys
import traceback
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors

from backend.app.core.config import PROJECT_ROOT, Settings
from backend.app.database import postgresql as pgmod
from backend.app.database.postgresql import (
    PostgreSQLAuthError,
    PostgreSQLClient,
    PostgreSQLConfigError,
    PostgreSQLConnectionError,
    PostgreSQLError,
    PostgreSQLPermissionError,
    describe_uri,
)
from backend.app.main import create_app

REF = "abcdefghijklmnopqrst"
USER = f"postgres.{REF}"
SECRET = "Cl@ve/Secreta#2026"
SECRET_ENC = "Cl%40ve%2FSecreta%232026"
HOST = "aws-0-sa-east-1.pooler.supabase.com"
URI = f"postgresql://{USER}:{SECRET_ENC}@{HOST}:5432/postgres"
SENSITIVE = (SECRET, SECRET_ENC, USER, REF, HOST, URI)


class FakeCursor:
    def __init__(self, conn: FakeConnection, row_factory: Any) -> None:
        self.conn, self.row_factory = conn, row_factory
        self.closed = False

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed = True

    def execute(self, query: Any, params: Any = None) -> None:
        self.conn.log.append(("cursor.execute", query, params))
        if self.conn.fail_on_query:
            raise self.conn.fail_on_query

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self.conn.rows)


class FakeConnection:
    def __init__(self, rows: list[dict[str, Any]] | None = None,
                 fail_on_query: Exception | None = None) -> None:
        self.rows = rows if rows is not None else [{"ok": 1}]
        self.fail_on_query = fail_on_query
        self.log: list[tuple[Any, ...]] = []
        self.closed = False
        self._read_only: bool | None = None
        self.cursors: list[FakeCursor] = []

    @property
    def read_only(self) -> bool | None:
        return self._read_only

    @read_only.setter
    def read_only(self, value: bool) -> None:
        assert not self.log, "read_only debe fijarse antes de la primera sentencia"
        self._read_only = value
        self.log.append(("read_only", value))

    def execute(self, query: Any, params: Any = None) -> None:
        self.log.append(("execute", query, params))

    def cursor(self, row_factory: Any = None) -> FakeCursor:
        cur = FakeCursor(self, row_factory)
        self.cursors.append(cur)
        return cur

    def commit(self) -> None:
        self.log.append(("commit",))

    def rollback(self) -> None:
        self.log.append(("rollback",))

    def close(self) -> None:
        self.closed = True
        self.log.append(("close",))


class FakeConnect:
    def __init__(self, conn: FakeConnection | None = None, error: Exception | None = None) -> None:
        self.conn = conn or FakeConnection()
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, conninfo: str, **kwargs: Any) -> FakeConnection:
        self.calls.append((conninfo, kwargs))
        if self.error:
            raise self.error
        return self.conn


def make(uri: str = URI, **kwargs: Any) -> tuple[PostgreSQLClient, FakeConnect]:
    fake = FakeConnect(**kwargs)
    return PostgreSQLClient(uri, connect=fake), fake


def assert_safe(err: BaseException, *extra: str) -> None:
    assert err.__cause__ is None and err.__context__ is None
    rendered = "".join(traceback.format_exception(err))
    for text in (str(err), repr(err), repr(err.args), rendered, *extra):
        for value in SENSITIVE:
            assert value not in text, value


# ----------------------------------------------------------- configuración
def test_configuracion_valida_desde_settings() -> None:
    client = PostgreSQLClient.from_settings(Settings(_env_file=None, postgresql_uri=URI))
    assert client.is_configured and client.missing_settings == []


def test_configuracion_incompleta() -> None:
    client, fake = make("")
    assert not client.is_configured and client.missing_settings == ["POSTGRESQL_URI"]
    with pytest.raises(PostgreSQLConfigError, match="POSTGRESQL_URI"):
        client.ping()
    assert fake.calls == []


def test_describe_uri_no_expone_valores() -> None:
    d = describe_uri(URI)
    assert d == {"esquema": "postgresql", "tipo_host": "supabase-pooler-session", "puerto": 5432,
                 "usuario": True, "contrasena": True, "base_de_datos": True, "sslmode": None}
    assert describe_uri("postgresql://u:p@db.abcdefghijkl.supabase.co:5432/postgres")["tipo_host"] == "supabase-directa"
    assert describe_uri(URI.replace(":5432", ":6543"))["tipo_host"] == "supabase-pooler-transaction"
    assert not any(v in str(d) for v in SENSITIVE)


def test_repr_no_expone_uri() -> None:
    assert not any(v in repr(make()[0]) for v in SENSITIVE)


@pytest.mark.parametrize("uri", ["mysql://u:p@h/db", "postgresql:///solo-ruta", "texto"])
def test_uri_invalida(uri: str) -> None:
    client, fake = make(uri)
    with pytest.raises(PostgreSQLConfigError, match="formato"):
        client.ping()
    assert fake.calls == []


# ------------------------------------------------------------------ TLS
@pytest.mark.parametrize("mode", ["disable", "allow", "prefer"])
def test_sslmode_inseguro_se_rechaza(mode: str) -> None:
    client, fake = make(f"{URI}?sslmode={mode}")
    with pytest.raises(PostgreSQLConfigError, match="TLS"):
        client.ping()
    assert fake.calls == []


@pytest.mark.parametrize(("uri", "esperado"), [
    (URI, "require"),
    (f"{URI}?sslmode=require", "require"),
    (f"{URI}?sslmode=verify-full", "verify-full"),
])
def test_tls_obligatorio_y_parametros(uri: str, esperado: str) -> None:
    client, fake = make(uri)
    assert client.ping()
    conninfo, kwargs = fake.calls[0]
    assert conninfo == uri
    assert kwargs["sslmode"] == esperado
    assert kwargs["connect_timeout"] == pgmod.CONNECT_TIMEOUT_S
    assert kwargs["prepare_threshold"] is None and kwargs["autocommit"] is False


# ------------------------------------------------- sin conexión al iniciar
def test_construir_no_conecta() -> None:
    _, fake = make()
    assert fake.calls == []


def test_importar_y_crear_app_no_conecta() -> None:
    code = (
        "import psycopg\n"
        "def boom(*a, **k): raise SystemExit('conexión al importar')\n"
        "psycopg.connect = boom\n"
        "from backend.app.core.config import Settings\n"
        "from backend.app.main import create_app\n"
        "app = create_app(Settings(_env_file=None, postgresql_uri='postgresql://u:p@h:5432/d'))\n"
        "assert app.state.postgresql.is_configured\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-500:]


def test_app_registra_cliente_y_health_no_usa_postgresql() -> None:
    app = create_app(Settings(_env_file=None, postgresql_uri=URI))
    with TestClient(app) as http:
        assert isinstance(app.state.postgresql, PostgreSQLClient)
        assert http.get("/api/v1/health").status_code == 200


# ------------------------------------------- conexiones, cursores, transacciones
def test_lectura_en_transaccion_read_only_con_timeout_y_cierre() -> None:
    client, fake = make()
    rows = client.fetch_all("SELECT %s::int AS n", (7,))
    log = fake.conn.log
    assert log[0] == ("read_only", True)
    assert "statement_timeout" in log[1][1].as_string(None)
    assert log[2] == ("cursor.execute", "SELECT %s::int AS n", (7,))  # parámetros intactos
    assert log[-2:] == [("commit",), ("close",)]
    assert rows == [{"ok": 1}]
    assert fake.conn.cursors[0].closed
    assert fake.conn.cursors[0].row_factory is pgmod.dict_row


def test_transaction_es_de_escritura() -> None:
    client, fake = make()
    with client.transaction() as conn:
        conn.execute("-- futura escritura")
    assert fake.conn.log[0] == ("read_only", False)
    assert fake.conn.log[-2:] == [("commit",), ("close",)]


def test_error_en_consulta_deshace_y_cierra() -> None:
    conn = FakeConnection(fail_on_query=pg_errors.UndefinedTable("no existe la tabla x"))
    client, _ = make(conn=conn)
    with pytest.raises(PostgreSQLError, match="42P01"):
        client.fetch_all("SELECT * FROM x")
    assert ("commit",) not in conn.log
    assert conn.log[-2:] == [("rollback",), ("close",)] and conn.closed


def test_excepcion_ajena_deshace_cierra_y_se_propaga() -> None:
    client, fake = make()
    with pytest.raises(KeyError):
        with client.connection():
            raise KeyError("fallo de la aplicación")
    assert fake.conn.log[-2:] == [("rollback",), ("close",)]


def test_run_ejecuta_operacion_y_error_sin_cadena() -> None:
    client, fake = make()
    assert client.run(lambda conn: "resultado") == "resultado"
    assert fake.conn.log[0] == ("read_only", True)
    conn = FakeConnection(fail_on_query=pg_errors.UniqueViolation(f"Key (email)=(x@{HOST}) ya existe"))
    client2, _ = make(conn=conn)

    def write(c: FakeConnection) -> None:
        with c.cursor() as cur:
            cur.execute("INSERT INTO t VALUES (%s)", ("x",))

    with pytest.raises(PostgreSQLError, match="23505") as info:
        client2.run(write, read_only=False)
    assert conn.log[0] == ("read_only", False)
    assert_safe(info.value)


def test_ping_select_1() -> None:
    client, fake = make()
    assert client.ping() is True
    assert fake.conn.log[2][1] == "SELECT 1 AS ok"
    client2, _ = make(conn=FakeConnection(rows=[]))
    assert client2.ping() is False


def test_fetch_one() -> None:
    client, _ = make(conn=FakeConnection(rows=[{"a": 1}, {"a": 2}]))
    assert client.fetch_one("SELECT a FROM t WHERE b = %s", ("x",)) == {"a": 1}


def test_fallo_al_conectar_no_deja_conexion_abierta() -> None:
    client, fake = make(error=psycopg.OperationalError("connection timeout expired"))
    with pytest.raises(PostgreSQLConnectionError, match="Session Pooler"):
        client.ping()
    assert len(fake.calls) == 1


# ------------------------------------------------------------- errores
@pytest.mark.parametrize(("exc", "tipo"), [
    (psycopg.OperationalError(
        f'connection to server at "{HOST}" (1.2.3.4), port 5432 failed: FATAL:  '
        f'password authentication failed for user "{USER}"'), PostgreSQLAuthError),
    (pg_errors.InvalidPassword(f"password authentication failed for user {USER}"), PostgreSQLAuthError),
    # Mensajes reales observados: servidor en español (sin SQLSTATE) y Supavisor
    (psycopg.OperationalError(f'connection to server at "{HOST}", port 5432 failed: FATAL:  '
                              f'la autentificación password falló para el usuario «{USER}»'),
     PostgreSQLAuthError),
    (psycopg.OperationalError(f'connection to server at "{HOST}" failed: FATAL:  Tenant or user not found'),
     PostgreSQLAuthError),
    # Mismo mensaje con caracteres mal decodificados (observado con libpq en Windows)
    (psycopg.OperationalError(f'connection failed: FATAL:  la autentificaci�n password fall� '
                              f'para el usuario �{USER}�'), PostgreSQLAuthError),
    (psycopg.OperationalError(f'connection to server at "{HOST}" failed: Network is unreachable'),
     PostgreSQLConnectionError),
    (pg_errors.ReadOnlySqlTransaction("cannot execute INSERT in a read-only transaction"),
     PostgreSQLPermissionError),
    (pg_errors.InsufficientPrivilege("permission denied for table usuarios"), PostgreSQLPermissionError),
    (pg_errors.QueryCanceled("canceling statement due to statement timeout"), PostgreSQLError),
])
def test_traduccion_de_errores(exc: Exception, tipo: type, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    if isinstance(exc, psycopg.OperationalError) and not isinstance(exc, pg_errors.InvalidPassword):
        client, _ = make(error=exc)
    else:
        client, _ = make(conn=FakeConnection(fail_on_query=exc))
    with pytest.raises(tipo) as info:
        client.fetch_all("SELECT 1")
    assert_safe(info.value, caplog.text)


def test_atlas_style_errores_genericos_conservan_sqlstate() -> None:
    client, _ = make(conn=FakeConnection(fail_on_query=pg_errors.UniqueViolation("duplicado")))
    with pytest.raises(PostgreSQLError, match="23505"):
        client.fetch_all("SELECT 1")


def test_sanitize_oculta_credenciales_host_y_referencia() -> None:
    client, _ = make()
    text = (f"fallo {URI} usuario {USER} clave {SECRET} y {SECRET_ENC} host {HOST} "
            f"ref {REF} otra postgresql://x:y@z/w")
    clean = client.sanitize(text)
    for value in SENSITIVE:
        assert value not in clean
    assert "postgresql://***@z/w" in clean


def test_log_de_error_no_expone_credenciales(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    exc = psycopg.OperationalError(f"FATAL: password authentication failed for user \"{USER}\" "
                                   f"con clave {SECRET} en {HOST}")
    client, _ = make(error=exc)
    with pytest.raises(PostgreSQLAuthError) as info:
        client.ping()
    assert "SQLSTATE" in caplog.text
    assert_safe(info.value, caplog.text)


# ----------------------------------- auditoría final: URIs mal formadas (Fase 2.5)
MAL_SECRET = "SecretoFalso123"


@pytest.mark.parametrize("uri", [
    f"postgresql://usuario:{MAL_SECRET}",                 # sin "@": la clave parecía el puerto
    f"postgresql://usuario:{MAL_SECRET}@[host/db",        # IPv6 roto: urlsplit lanza ValueError
    f"postgresql://usuario:{MAL_SECRET}@host:puerto/db",  # puerto no numérico
    f"host=h user=usuario password={MAL_SECRET}",         # formato clave=valor (no es URI)
])
def test_uri_mal_formada_da_error_de_configuracion_seguro(uri: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    client, fake = make(uri)
    d = client.describe()  # nunca lanza
    assert MAL_SECRET not in str(d)
    with pytest.raises(PostgreSQLConfigError) as info:
        client.ping()
    assert fake.calls == []  # no se intenta conectar
    err = info.value
    assert err.__cause__ is None and err.__context__ is None
    rendered = "".join(traceback.format_exception(err))
    for text in (str(err), repr(err), rendered, caplog.text, repr(client)):
        assert MAL_SECRET not in text


def test_describe_uri_invalida_no_lanza() -> None:
    d = describe_uri(f"postgresql://usuario:{MAL_SECRET}")
    assert d["tipo_host"] == "invalida" and d["puerto"] is None and not d["contrasena"]


@pytest.mark.parametrize("uri", [
    f"postgresql://usuario:{MAL_SECRET}",
    f"postgresql://usuario:{MAL_SECRET}@[host/db",
    f"host=h user=usuario password={MAL_SECRET}",
    f"postgresql://usuario:{MAL_SECRET}@extra@host:5432/db",
])
def test_sanitize_funciona_con_uri_mal_formada(uri: str) -> None:
    client, _ = make(uri)
    clean = client.sanitize(f"fallo con {uri} y la clave {MAL_SECRET}")
    assert MAL_SECRET not in clean and uri not in clean


def test_opcion_invalida_rechazada_por_psycopg_real_es_error_de_configuracion(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """psycopg real (sin red: libpq analiza la cadena antes de conectar)."""
    caplog.set_level(logging.DEBUG)
    uri = f"postgresql://usuario:{MAL_SECRET}@host-inexistente.invalid:5432/db?opcion_falsa=1"
    client = PostgreSQLClient(uri)
    with pytest.raises(PostgreSQLConfigError, match="no válidos") as info:
        client.ping()
    err = info.value
    assert err.__cause__ is None and err.__context__ is None
    assert MAL_SECRET not in str(err) + caplog.text + "".join(traceback.format_exception(err))


def test_cursor_y_conexion_se_cierran_tambien_si_falla_commit() -> None:
    class CommitFails(FakeConnection):
        def commit(self) -> None:
            raise pg_errors.SerializationFailure("could not serialize access")

    conn = CommitFails()
    client, _ = make(conn=conn)
    with pytest.raises(PostgreSQLError, match="40001"):
        client.fetch_all("SELECT 1")
    assert conn.cursors[0].closed and conn.closed
    assert conn.log[-2:] == [("rollback",), ("close",)]


@pytest.mark.parametrize(("exc", "codigo"), [
    (pg_errors.SerializationFailure("could not serialize access"), "40001"),
    (pg_errors.DeadlockDetected("deadlock detected"), "40P01"),
])
def test_operational_error_del_servidor_no_es_error_de_conexion(exc: Exception, codigo: str) -> None:
    client, _ = make(conn=FakeConnection(fail_on_query=exc))
    with pytest.raises(PostgreSQLError, match=codigo) as info:
        client.fetch_all("SELECT 1")
    assert not isinstance(info.value, PostgreSQLConnectionError)
