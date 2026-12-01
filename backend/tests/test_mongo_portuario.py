"""Pruebas unitarias (con mocks) de la conexión a MongoDB portuario.

Ninguna prueba de este archivo accede a la red.
"""

import logging
import traceback
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pymongo.errors import (
    AutoReconnect,
    ConfigurationError,
    InvalidURI,
    OperationFailure,
    ServerSelectionTimeoutError,
)

from backend.app.core.config import Settings
from backend.app.database import mongo_portuario as mp
from backend.app.database.mongo_portuario import (
    MongoPortuarioAuthError,
    MongoPortuarioClient,
    MongoPortuarioConfigError,
    MongoPortuarioConnectionError,
    MongoPortuarioError,
    redact_uri,
)
from backend.app.main import create_app

SECRET = "SuperSecreta123"
URI = f"mongodb+srv://usuario_prueba:{SECRET}@cluster-ficticio.example.net/"
DB = "base_prueba"
COLL = "coleccion_prueba"


def make_client(factory: MagicMock | None = None, **kwargs) -> MongoPortuarioClient:
    return MongoPortuarioClient(
        URI, DB, COLL, client_factory=factory or MagicMock(), sleep=lambda _: None, **kwargs
    )


def failing_factory(exc: Exception) -> MagicMock:
    """Fábrica cuyo cliente lanza ``exc`` al ejecutar ``ping``."""
    factory = MagicMock()
    factory.return_value.admin.command.side_effect = exc
    return factory


# ----------------------------------------------------------- configuración
def test_from_settings_lee_variables_portuarias() -> None:
    settings = Settings(
        _env_file=None,
        mongodb_portuario_uri=URI,
        mongodb_portuario_database=DB,
        mongodb_portuario_collection=COLL,
    )
    client = MongoPortuarioClient.from_settings(settings)
    assert client.is_configured
    assert client.database_name == DB
    assert client.collection_name == COLL
    assert client.missing_settings == []


def test_cliente_se_crea_con_timeouts_y_sin_conexion_inmediata() -> None:
    factory = MagicMock()
    client = make_client(factory)
    client.get_collection()

    args, kwargs = factory.call_args
    assert args == (URI,)
    assert kwargs["serverSelectionTimeoutMS"] == mp.SERVER_SELECTION_TIMEOUT_MS
    assert kwargs["connectTimeoutMS"] == mp.CONNECT_TIMEOUT_MS
    assert kwargs["socketTimeoutMS"] == mp.SOCKET_TIMEOUT_MS
    assert kwargs["readPreference"] == "primaryPreferred"
    assert kwargs["retryReads"] is True
    assert kwargs["connect"] is False
    factory.return_value.__getitem__.assert_called_with(DB)
    factory.return_value.__getitem__.return_value.__getitem__.assert_called_with(COLL)


def test_construir_el_componente_no_crea_mongoclient() -> None:
    factory = MagicMock()
    client = make_client(factory)
    assert not client.is_open
    factory.assert_not_called()


# ------------------------------------------------------- variables ausentes
def test_sin_variables_no_esta_configurado(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("MONGODB_PORTUARIO_URI", "MONGODB_PORTUARIO_DATABASE", "MONGODB_PORTUARIO_COLLECTION"):
        monkeypatch.delenv(var, raising=False)
    client = MongoPortuarioClient.from_settings(Settings(_env_file=None))
    assert not client.is_configured
    assert client.missing_settings == [
        "MONGODB_PORTUARIO_URI",
        "MONGODB_PORTUARIO_DATABASE",
        "MONGODB_PORTUARIO_COLLECTION",
    ]


@pytest.mark.parametrize("operacion", ["ping", "get_collection", "get_database"])
def test_sin_variables_lanza_error_de_configuracion(operacion: str) -> None:
    factory = MagicMock()
    client = MongoPortuarioClient("", "", "", client_factory=factory)
    with pytest.raises(MongoPortuarioConfigError, match="MONGODB_PORTUARIO_URI"):
        getattr(client, operacion)()
    factory.assert_not_called()


def test_variable_parcial_indica_cual_falta() -> None:
    client = MongoPortuarioClient(URI, DB, "  ", client_factory=MagicMock())
    assert client.missing_settings == ["MONGODB_PORTUARIO_COLLECTION"]
    with pytest.raises(MongoPortuarioConfigError, match="MONGODB_PORTUARIO_COLLECTION"):
        client.ping()


# ---------------------------------------------------- manejo de errores
def test_ping_exitoso() -> None:
    factory = MagicMock()
    factory.return_value.admin.command.return_value = {"ok": 1}
    assert make_client(factory).ping() == {"ok": 1}
    factory.return_value.admin.command.assert_called_once_with("ping")


def test_timeout_de_seleccion_se_traduce_a_error_de_conexion() -> None:
    factory = failing_factory(ServerSelectionTimeoutError("timed out"))
    client = make_client(factory)
    with pytest.raises(MongoPortuarioConnectionError):
        client.ping()
    # No se reintenta: el driver ya esperó serverSelectionTimeoutMS
    assert factory.return_value.admin.command.call_count == 1


@pytest.mark.parametrize("code", [18, 8000])
def test_error_de_autenticacion(code: int) -> None:
    client = make_client(failing_factory(OperationFailure("bad auth : authentication failed", code=code)))
    with pytest.raises(MongoPortuarioAuthError):
        client.ping()


def test_otro_operation_failure_es_error_generico() -> None:
    client = make_client(failing_factory(OperationFailure("not authorized on db", code=13)))
    with pytest.raises(MongoPortuarioError, match="código 13") as info:
        client.ping()
    assert not isinstance(info.value, MongoPortuarioAuthError)


def test_error_dns_srv_es_error_de_conexion() -> None:
    client = make_client(failing_factory(ConfigurationError("The DNS query name does not exist")))
    with pytest.raises(MongoPortuarioConnectionError, match="DNS"):
        client.ping()


def test_uri_invalida_es_error_de_configuracion() -> None:
    factory = MagicMock(side_effect=InvalidURI(f"Invalid URI {URI}"))
    with pytest.raises(MongoPortuarioConfigError, match="formato"):
        make_client(factory).get_collection()


def test_error_transitorio_se_reintenta_y_recupera() -> None:
    factory = MagicMock()
    factory.return_value.admin.command.side_effect = [
        AutoReconnect("SSL handshake failed"),
        {"ok": 1},
    ]
    sleeps: list[float] = []
    client = MongoPortuarioClient(URI, DB, COLL, client_factory=factory, sleep=sleeps.append)
    assert client.ping() == {"ok": 1}
    assert len(sleeps) == 1


def test_error_transitorio_persistente_agota_reintentos() -> None:
    factory = failing_factory(AutoReconnect("SSL handshake failed"))
    with pytest.raises(MongoPortuarioConnectionError):
        make_client(factory).ping()
    assert factory.return_value.admin.command.call_count == mp.TRANSIENT_RETRIES + 1


# ------------------------------------------------- reutilización y cierre
def test_cliente_se_reutiliza() -> None:
    factory = MagicMock()
    client = make_client(factory)
    client.ping()
    client.get_collection()
    client.get_database()
    factory.assert_called_once()
    assert client.is_open


def test_close_cierra_y_es_idempotente() -> None:
    factory = MagicMock()
    client = make_client(factory)
    client.ping()
    mongo = factory.return_value

    client.close()
    client.close()
    mongo.close.assert_called_once()
    assert not client.is_open


def test_close_sin_abrir_no_falla() -> None:
    factory = MagicMock()
    make_client(factory).close()
    factory.assert_not_called()


def test_tras_close_se_crea_un_cliente_nuevo() -> None:
    factory = MagicMock()
    client = make_client(factory)
    client.ping()
    client.close()
    client.ping()
    assert factory.call_count == 2


def test_context_manager_cierra_el_cliente() -> None:
    factory = MagicMock()
    with make_client(factory) as client:
        client.ping()
    factory.return_value.close.assert_called_once()


# ------------------------------------------------- protección de credenciales
def test_redact_uri_oculta_usuario_y_contrasena() -> None:
    text = f"fallo conectando a {URI} y mongodb://u:p@host:27017/db"
    redacted = redact_uri(text)
    assert SECRET not in redacted
    assert "usuario_prueba" not in redacted
    assert ":p@" not in redacted
    assert "mongodb+srv://***:***@cluster-ficticio.example.net/" in redacted


@pytest.mark.parametrize(
    "exc",
    [
        ServerSelectionTimeoutError(f"no se pudo conectar a {URI}"),
        OperationFailure(f"bad auth para {URI}", code=8000),
        ConfigurationError(f"configuración inválida {URI}"),
        AutoReconnect(f"SSL handshake failed {URI}"),
    ],
)
def test_errores_no_exponen_credenciales(exc: Exception, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(MongoPortuarioError) as info:
        make_client(failing_factory(exc)).ping()

    err = info.value
    assert SECRET not in str(err)
    assert SECRET not in repr(err)
    assert err.__cause__ is None and err.__context__ is None  # sin excepción original encadenada
    assert SECRET not in caplog.text


def test_uri_invalida_no_expone_credenciales(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    factory = MagicMock(side_effect=InvalidURI(f"Invalid URI {URI}"))
    with pytest.raises(MongoPortuarioConfigError) as info:
        make_client(factory).get_collection()
    assert SECRET not in str(info.value)
    assert SECRET not in caplog.text


def test_repr_no_expone_uri() -> None:
    text = repr(make_client())
    assert SECRET not in text
    assert "usuario_prueba" not in text


# ------------------------------------- independencia de la aplicación
def _settings_con_mongo() -> Settings:
    return Settings(
        _env_file=None,
        mongodb_portuario_uri=URI,
        mongodb_portuario_database=DB,
        mongodb_portuario_collection=COLL,
    )


def test_app_arranca_sin_crear_mongoclient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Con MongoDB configurado pero inalcanzable, la API arranca y /health responde."""
    factory = MagicMock(side_effect=AssertionError("no debe conectarse al iniciar"))
    monkeypatch.setattr(mp, "MongoClient", factory)

    app = create_app(_settings_con_mongo())
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "service": "agroport-backend"}
    factory.assert_not_called()


def test_health_no_depende_de_mongodb_caido(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = failing_factory(ServerSelectionTimeoutError("cluster caído"))
    monkeypatch.setattr(mp, "MongoClient", factory)

    app = create_app(_settings_con_mongo())
    with TestClient(app) as client:
        with pytest.raises(MongoPortuarioConnectionError):
            app.state.mongo_portuario.ping()
        assert client.get("/api/v1/health").json()["status"] == "ok"


def test_app_cierra_el_cliente_al_apagarse(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock()
    monkeypatch.setattr(mp, "MongoClient", factory)

    app = create_app(_settings_con_mongo())
    with TestClient(app):
        app.state.mongo_portuario.ping()
    factory.return_value.close.assert_called_once()
    assert not app.state.mongo_portuario.is_open


def test_app_sin_configuracion_mongo_expone_componente_no_configurado() -> None:
    app = create_app(Settings(_env_file=None))
    assert isinstance(app.state.mongo_portuario, MongoPortuarioClient)
    assert not app.state.mongo_portuario.is_configured


# ------------------------- regresiones Fase 2.4 (patrones de mongo_agricola)
def test_atlas_error_8000_generico_no_es_autenticacion() -> None:
    """Atlas usa 8000 para cualquier error propio (p. ej. $unionWith no soportado)."""
    exc = OperationFailure("Unable to find bson.D via coll field in $unionWith", code=8000)
    with pytest.raises(MongoPortuarioError, match="código 8000") as info:
        make_client(failing_factory(exc)).ping()
    assert type(info.value) is MongoPortuarioError


def test_atlas_8000_con_mensaje_de_autenticacion_si_es_autenticacion() -> None:
    exc = OperationFailure("bad auth : authentication failed", code=8000)
    with pytest.raises(MongoPortuarioAuthError):
        make_client(failing_factory(exc)).ping()


def _assert_sin_secretos(err: BaseException, *extra: str, secretos: tuple[str, ...]) -> None:
    assert err.__cause__ is None and err.__context__ is None
    rendered = "".join(traceback.format_exception(err))
    for text in (str(err), repr(err), repr(err.args), rendered, *extra):
        for secreto in secretos:
            assert secreto not in text


@pytest.mark.parametrize(
    "factory",
    [
        MagicMock(side_effect=InvalidURI(f"no válida: {URI}")),
        MagicMock(side_effect=ConfigurationError(f"SRV usuario_prueba:{SECRET}@x")),
        failing_factory(AutoReconnect(f"tls usuario_prueba:{SECRET}@host")),
        failing_factory(OperationFailure(f"rechazado {SECRET}", code=2)),
    ],
)
def test_errores_sin_contexto_ni_credenciales_sueltas(
    factory: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(MongoPortuarioError) as info:
        make_client(factory).ping()
    _assert_sin_secretos(info.value, caplog.text, secretos=(SECRET, URI, "usuario_prueba:"))


def test_contrasena_codificada_en_url_no_se_expone(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    uri = "mongodb+srv://puerto:p%40ss%2Fw0rd@cluster-ficticio.example.net/"
    exc = AutoReconnect("cerrado para puerto:p@ss/w0rd y p%40ss%2Fw0rd")
    client = MongoPortuarioClient(uri, DB, COLL, client_factory=failing_factory(exc),
                                  sleep=lambda _: None)
    with pytest.raises(MongoPortuarioError) as info:
        client.ping()
    _assert_sin_secretos(info.value, caplog.text, secretos=("p@ss/w0rd", "p%40ss%2Fw0rd"))


def test_reintentos_siguen_acotados_y_con_espera() -> None:
    factory = failing_factory(AutoReconnect("SSL handshake failed"))
    sleeps: list[float] = []
    client = MongoPortuarioClient(URI, DB, COLL, client_factory=factory, sleep=sleeps.append)
    with pytest.raises(MongoPortuarioConnectionError):
        client.ping()
    assert factory.return_value.admin.command.call_count == mp.TRANSIENT_RETRIES + 1
    assert sleeps == [mp.RETRY_BACKOFF_SECONDS * (i + 1) for i in range(mp.TRANSIENT_RETRIES)]


def test_tls_no_se_debilita() -> None:
    factory = MagicMock()
    make_client(factory).get_database()
    kwargs = factory.call_args.kwargs
    for prohibido in ("tls", "ssl", "tlsInsecure", "tlsAllowInvalidCertificates",
                      "tlsAllowInvalidHostnames", "tlsDisableOCSPEndpointCheck"):
        assert prohibido not in kwargs
