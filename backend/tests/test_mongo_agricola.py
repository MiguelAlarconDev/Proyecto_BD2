"""Pruebas unitarias (con mocks) de la conexión a MongoDB agrícola. Sin red."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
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

from backend.app.core.config import PROJECT_ROOT, Settings
from backend.app.database import mongo_agricola as ma
from backend.app.database.mongo_agricola import (
    MongoAgricolaAuthError,
    MongoAgricolaClient,
    MongoAgricolaConfigError,
    MongoAgricolaConnectionError,
    MongoAgricolaError,
    classify_collection,
    group_collections,
    validate_collection_name,
)
from backend.app.main import create_app
from backend.tests.test_mongo_portuario_concurrency import (
    SAFETY_TIMEOUT,
    FakeMongoClient,
    GatedFactory,
    SpyLock,
    run_thread,
)

SECRET = "ClaveAgricola987"
USER = "usuario_agricola"
URI = f"mongodb+srv://{USER}:{SECRET}@cluster-ficticio.example.net/"
DB = "CultivoIca_Prueba"


def make_client(factory: MagicMock | None = None, collection: str = "") -> MongoAgricolaClient:
    return MongoAgricolaClient(URI, DB, collection, client_factory=factory or MagicMock(),
                               sleep=lambda _: None)


def failing_factory(exc: Exception) -> MagicMock:
    factory = MagicMock()
    factory.return_value.admin.command.side_effect = exc
    return factory


# ----------------------------------------------------------- configuración
def test_from_settings_no_exige_coleccion() -> None:
    settings = Settings(_env_file=None, mongodb_agricola_uri=URI, mongodb_agricola_database=DB)
    client = MongoAgricolaClient.from_settings(settings)
    assert client.is_configured
    assert client.missing_settings == []
    assert client.database_name == DB
    assert client.default_collection == ""


def test_from_settings_conserva_coleccion_opcional() -> None:
    settings = Settings(_env_file=None, mongodb_agricola_uri=URI, mongodb_agricola_database=DB,
                        mongodb_agricola_collection="enero_2026")
    assert MongoAgricolaClient.from_settings(settings).default_collection == "enero_2026"


@pytest.mark.parametrize(
    ("uri", "db", "faltantes"),
    [
        ("", "", ["MONGODB_AGRICOLA_URI", "MONGODB_AGRICOLA_DATABASE"]),
        (URI, "  ", ["MONGODB_AGRICOLA_DATABASE"]),
        ("", DB, ["MONGODB_AGRICOLA_URI"]),
    ],
)
def test_configuracion_incompleta(uri: str, db: str, faltantes: list[str]) -> None:
    factory = MagicMock()
    client = MongoAgricolaClient(uri, db, client_factory=factory)
    assert not client.is_configured
    assert client.missing_settings == faltantes
    with pytest.raises(MongoAgricolaConfigError, match=faltantes[0]):
        client.ping()
    factory.assert_not_called()


# --------------------------------------------------------- creación diferida
def test_construir_no_crea_mongoclient() -> None:
    factory = MagicMock()
    client = make_client(factory)
    assert not client.is_open
    factory.assert_not_called()


def test_importar_main_no_crea_mongoclient() -> None:
    """En un proceso aparte, cualquier MongoClient creado al importar hace fallar."""
    code = (
        "import pymongo\n"
        "def boom(*a, **k): raise SystemExit('MongoClient creado al importar')\n"
        "pymongo.MongoClient.__init__ = boom\n"
        "import backend.app.database.mongo_agricola, backend.app.main\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-500:]


def test_cliente_con_timeouts_tls_por_defecto_y_sin_conexion_inmediata() -> None:
    factory = MagicMock()
    make_client(factory).get_database()
    factory.assert_called_once()
    kwargs = factory.call_args.kwargs
    assert kwargs["connect"] is False
    assert kwargs["serverSelectionTimeoutMS"] == ma.SERVER_SELECTION_TIMEOUT_MS
    assert kwargs["connectTimeoutMS"] == ma.CONNECT_TIMEOUT_MS
    assert kwargs["socketTimeoutMS"] == ma.SOCKET_TIMEOUT_MS
    assert kwargs["retryWrites"] is False
    # Nunca se debilita TLS
    for forbidden in ("tls", "ssl", "tlsInsecure", "tlsAllowInvalidCertificates",
                      "tlsAllowInvalidHostnames", "tlsDisableOCSPEndpointCheck"):
        assert forbidden not in kwargs


def test_cliente_se_reutiliza() -> None:
    factory = MagicMock()
    client = make_client(factory)
    client.get_database()
    client.get_collection("enero_2026")
    client.ping()
    factory.assert_called_once()


def test_close_es_idempotente_y_permite_reabrir() -> None:
    factory = MagicMock()
    client = make_client(factory)
    client.close()  # sin abrir: no falla
    client.get_database()
    first = factory.return_value
    client.close()
    client.close()
    first.close.assert_called_once()
    assert not client.is_open
    client.get_database()
    assert factory.call_count == 2


def test_context_manager_cierra() -> None:
    factory = MagicMock()
    with make_client(factory) as client:
        client.ping()
    factory.return_value.close.assert_called_once()


# ------------------------------------------------------------- colecciones
def test_acceso_a_multiples_colecciones() -> None:
    factory = MagicMock()
    client = make_client(factory)
    client.get_collection("enero_2026")
    client.get_collection("marzo_2026_PISCO")
    db = factory.return_value.__getitem__.return_value
    assert [c.args[0] for c in db.__getitem__.call_args_list] == ["enero_2026", "marzo_2026_PISCO"]


def test_sin_coleccion_por_defecto_exige_nombre() -> None:
    with pytest.raises(MongoAgricolaConfigError, match="varias"):
        make_client().get_collection()


def test_coleccion_por_defecto_opcional() -> None:
    factory = MagicMock()
    make_client(factory, collection="junio_2026").get_collection()
    db = factory.return_value.__getitem__.return_value
    db.__getitem__.assert_called_once_with("junio_2026")


@pytest.mark.parametrize(
    "name",
    ["", "system.users", "enero_2026;drop", "a.b", "$cmd", "_privada", "2026_enero",
     "enero 2026", "x" * 121, None, 42],
)
def test_nombres_de_coleccion_invalidos(name: object) -> None:
    with pytest.raises(MongoAgricolaConfigError):
        validate_collection_name(name)  # type: ignore[arg-type]


def test_nombre_invalido_no_crea_cliente() -> None:
    factory = MagicMock()
    with pytest.raises(MongoAgricolaConfigError):
        make_client(factory).count_documents("system.profile")
    factory.assert_not_called()


@pytest.mark.parametrize("name", ["enero_2026", "setiembre_2026", "marzo_2026_CHINCHA"])
def test_nombres_validos(name: str) -> None:
    assert validate_collection_name(name) == name


@pytest.mark.parametrize(
    ("name", "kind", "period", "province", "month_number"),
    [
        ("enero_2026", "mensual", "enero_2026", None, 1),
        ("setiembre_2026", "mensual", "setiembre_2026", None, 9),
        ("septiembre_2026", "mensual", "septiembre_2026", None, 9),
        ("febrero_2026_ICA", "provincial", "febrero_2026", "ICA", 2),
        ("marzo_2026_PISCO", "provincial", "marzo_2026", "PISCO", 3),
        ("marzo_2026_LIMA", "desconocida", None, None, None),
        ("marzo_2026_pisco", "desconocida", None, None, None),
        ("smarch_2026", "desconocida", None, None, None),
        ("temporal", "desconocida", None, None, None),
        ("Enero_2026", "desconocida", None, None, None),
    ],
)
def test_clasificacion_de_colecciones(name, kind, period, province, month_number) -> None:
    info = classify_collection(name)
    assert (info.kind, info.period, info.province, info.month_number) == (
        kind, period, province, month_number)


def test_agrupar_colecciones_ordena_por_mes() -> None:
    names = ["marzo_2026", "enero_2026_ICA", "enero_2026", "octubre_2026",
             "enero_2026_CHINCHA", "otra", "febrero_2026"]
    groups = group_collections(names)
    assert [i.name for i in groups["mensuales"]] == [
        "enero_2026", "febrero_2026", "marzo_2026", "octubre_2026"]
    assert [i.province for i in groups["provinciales"]["enero_2026"]] == ["CHINCHA", "ICA"]
    assert groups["desconocidas"] == ["otra"]


# ----------------------------------------------------------- solo lectura
@pytest.mark.parametrize("stage", [{"$out": "x"}, {"$merge": {"into": "x"}}])
def test_aggregate_rechaza_etapas_de_escritura(stage: dict) -> None:
    factory = MagicMock()
    with pytest.raises(MongoAgricolaError, match="solo lectura"):
        make_client(factory).aggregate("enero_2026", [{"$match": {}}, stage])
    factory.assert_not_called()


def test_helpers_de_lectura() -> None:
    factory = MagicMock()
    col = factory.return_value.__getitem__.return_value.__getitem__.return_value
    col.count_documents.return_value = 169
    col.aggregate.return_value = iter([{"n": 1}])
    col.find.return_value.sort.return_value = iter([{"a": 1}])
    client = make_client(factory)
    assert client.count_documents("enero_2026") == 169
    assert client.aggregate("enero_2026", [{"$count": "n"}]) == [{"n": 1}]
    assert client.find("enero_2026", sort=[("_id", 1)]) == [{"a": 1}]
    factory.return_value.__getitem__.return_value.list_collection_names.return_value = ["b", "a"]
    assert client.list_collection_names() == ["a", "b"]


# ------------------------------------------------------------------ errores
def test_ping_exitoso() -> None:
    factory = MagicMock()
    factory.return_value.admin.command.return_value = {"ok": 1}
    assert make_client(factory).ping() == {"ok": 1}


def test_timeout_es_error_de_conexion_sin_reintentos() -> None:
    factory = failing_factory(ServerSelectionTimeoutError("timeout"))
    with pytest.raises(MongoAgricolaConnectionError):
        make_client(factory).ping()
    assert factory.return_value.admin.command.call_count == 1


def test_error_transitorio_se_reintenta_y_recupera() -> None:
    factory = MagicMock()
    factory.return_value.admin.command.side_effect = [
        AutoReconnect("SSL handshake failed"), {"ok": 1}]
    sleeps: list[float] = []
    client = MongoAgricolaClient(URI, DB, client_factory=factory, sleep=sleeps.append)
    assert client.ping() == {"ok": 1}
    assert len(sleeps) == 1


def test_error_transitorio_persistente_agota_reintentos() -> None:
    factory = failing_factory(AutoReconnect("SSL handshake failed"))
    with pytest.raises(MongoAgricolaConnectionError):
        make_client(factory).ping()
    assert factory.return_value.admin.command.call_count == ma.TRANSIENT_RETRIES + 1


@pytest.mark.parametrize(
    "exc",
    [OperationFailure("Authentication failed.", code=18),
     OperationFailure("bad auth : authentication failed", code=8000)],
)
def test_error_de_autenticacion(exc: OperationFailure) -> None:
    with pytest.raises(MongoAgricolaAuthError):
        make_client(failing_factory(exc)).ping()


def test_atlas_error_8000_no_es_autenticacion() -> None:
    """Regresión: Atlas usa 8000 para errores generales (p. ej. $unionWith no soportado)."""
    exc = OperationFailure("Unable to find bson.D via coll field in $unionWith", code=8000)
    with pytest.raises(MongoAgricolaError) as info:
        make_client(failing_factory(exc)).ping()
    assert type(info.value) is MongoAgricolaError
    assert "8000" in str(info.value)


def test_uri_invalida_es_error_de_configuracion() -> None:
    factory = MagicMock(side_effect=InvalidURI(f"bad uri {URI}"))
    with pytest.raises(MongoAgricolaConfigError):
        make_client(factory).ping()


def test_error_dns_es_error_de_conexion() -> None:
    factory = MagicMock(side_effect=ConfigurationError("DNS SRV no resuelve"))
    with pytest.raises(MongoAgricolaConnectionError):
        make_client(factory).ping()


# --------------------------------------------------- exposición de secretos
@pytest.mark.parametrize(
    "exc",
    [
        ServerSelectionTimeoutError(f"no se alcanzó {URI}"),
        OperationFailure(f"bad auth para {URI}", code=8000),
        AutoReconnect(f"cerrado {USER}:{SECRET}@host"),
        OperationFailure(f"otro error {URI}", code=2),
    ],
)
def test_errores_no_exponen_credenciales(exc: Exception, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(MongoAgricolaError) as info:
        make_client(failing_factory(exc)).ping()
    assert_sin_secretos(info.value, caplog.text)


def assert_sin_secretos(error: BaseException, *extra: str) -> None:
    """Ningún canal del error (mensaje, args, repr, traceback, cadena) ni log contiene secretos."""
    assert error.__cause__ is None and error.__context__ is None
    rendered = "".join(traceback.format_exception(error))
    for text in (str(error), repr(error), repr(error.args), rendered, *extra):
        assert SECRET not in text and URI not in text and f"{USER}:" not in text


@pytest.mark.parametrize(
    "factory",
    [MagicMock(side_effect=InvalidURI(f"no válida: {URI}")),
     MagicMock(side_effect=ConfigurationError(f"SRV {USER}:{SECRET}@x")),
     failing_factory(AutoReconnect(f"tls {URI}"))],
)
def test_errores_de_creacion_y_reintento_sin_contexto(factory: MagicMock,
                                                       caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(MongoAgricolaError) as info:
        make_client(factory).ping()
    assert_sin_secretos(info.value, caplog.text)


def test_script_no_expone_credenciales_al_fallar(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from backend.scripts import inspect_mongo_agricola as ins

    settings = Settings(_env_file=None, mongodb_agricola_uri=URI, mongodb_agricola_database=DB)
    monkeypatch.setattr(ins, "Settings", lambda: settings)
    monkeypatch.setattr(ma, "MongoClient", failing_factory(OperationFailure(f"bad auth {URI}", code=8000)))
    assert ins.main([]) == 1
    out = capsys.readouterr()
    assert "MongoAgricolaAuthError" in out.err
    assert SECRET not in out.out + out.err and USER not in out.out + out.err


def test_contrasena_codificada_en_uri_no_se_expone(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    uri = "mongodb+srv://agro:p%40ss%2Fw0rd@cluster-ficticio.example.net/"
    exc = AutoReconnect("conexión cerrada para agro:p@ss/w0rd y p%40ss%2Fw0rd")
    client = MongoAgricolaClient(uri, DB, client_factory=failing_factory(exc), sleep=lambda _: None)
    with pytest.raises(MongoAgricolaError) as info:
        client.ping()
    for text in (str(info.value), caplog.text):
        assert "p@ss/w0rd" not in text and "p%40ss%2Fw0rd" not in text


def test_uri_invalida_no_expone_credenciales(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    factory = MagicMock(side_effect=InvalidURI(f"no válida: {URI}"))
    with pytest.raises(MongoAgricolaError) as info:
        make_client(factory).get_database()
    assert SECRET not in str(info.value) + caplog.text


def test_repr_no_expone_uri() -> None:
    text = repr(make_client()) + str(make_client())
    assert SECRET not in text and USER not in text


# -------------------------------------------------------------- concurrencia
def make_spied(factory) -> tuple[MongoAgricolaClient, SpyLock]:
    client = MongoAgricolaClient(URI, DB, client_factory=factory, sleep=lambda _: None)
    spy = SpyLock()
    client._lock = spy  # instrumentación de prueba
    return client, spy


def test_creacion_concurrente_crea_un_solo_cliente() -> None:
    factory = GatedFactory()
    client, spy = make_spied(factory)
    thread_a, res_a = run_thread(client._get_client)
    assert factory.inside.wait(SAFETY_TIMEOUT)
    assert spy.locked()
    thread_b, res_b = run_thread(client._get_client)
    assert spy.attempted(2).wait(SAFETY_TIMEOUT)  # B espera el lock
    factory.release.set()
    thread_a.join(SAFETY_TIMEOUT)
    thread_b.join(SAFETY_TIMEOUT)
    assert "error" not in res_a and "error" not in res_b
    assert len(factory.created) == 1
    assert res_a["value"] is res_b["value"]


def test_muchos_hilos_comparten_un_cliente_y_close_concurrente() -> None:
    n = 16
    barrier = threading.Barrier(n)
    created: list[FakeMongoClient] = []
    guard = threading.Lock()

    def factory(*args, **kwargs) -> FakeMongoClient:
        c = FakeMongoClient()
        with guard:
            created.append(c)
        return c

    client, _ = make_spied(factory)

    def use() -> object:
        barrier.wait(SAFETY_TIMEOUT)
        return client.get_collection("enero_2026")

    threads = [run_thread(use) for _ in range(n)]
    for t, _ in threads:
        t.join(SAFETY_TIMEOUT)
    assert all("error" not in r for _, r in threads)
    assert len(created) == 1

    closers = [run_thread(client.close) for _ in range(n)]
    for t, _ in closers:
        t.join(SAFETY_TIMEOUT)
    assert created[0].closed and not client.is_open


# ------------------------------------------------------------ FastAPI
def _settings() -> Settings:
    return Settings(_env_file=None, mongodb_agricola_uri=URI, mongodb_agricola_database=DB)


def test_app_registra_cliente_agricola_sin_conectar(monkeypatch: pytest.MonkeyPatch) -> None:
    created = MagicMock()
    monkeypatch.setattr(ma, "MongoClient", created)
    app = create_app(_settings())
    with TestClient(app) as http:
        assert isinstance(app.state.mongo_agricola, MongoAgricolaClient)
        assert http.get("/api/v1/health").status_code == 200
        assert http.get("/").status_code == 200
    created.assert_not_called()


def test_app_cierra_ambos_clientes_al_apagarse() -> None:
    app = create_app(_settings())
    with TestClient(app):
        app.state.mongo_agricola._client_factory = MagicMock()
        app.state.mongo_agricola.get_database()
        assert app.state.mongo_agricola.is_open
    assert not app.state.mongo_agricola.is_open


def test_app_cierra_agricola_aunque_falle_el_portuario() -> None:
    app = create_app(_settings())
    with pytest.raises(RuntimeError):
        with TestClient(app):
            app.state.mongo_agricola._client_factory = MagicMock()
            app.state.mongo_agricola.get_database()
            app.state.mongo_portuario.close = MagicMock(side_effect=RuntimeError("fallo"))
    assert not app.state.mongo_agricola.is_open
