"""Pruebas unitarias de GET {API_PREFIX}/database/status (sin red: clientes falsos)."""

from __future__ import annotations

import itertools
import threading
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.database.mongo_agricola import MongoAgricolaClient, MongoAgricolaConnectionError
from backend.app.database.mongo_portuario import MongoPortuarioAuthError, MongoPortuarioClient
from backend.app.database.postgresql import PostgreSQLClient, PostgreSQLConnectionError
from backend.app.main import create_app
from backend.app.schemas.database_status import DatabaseCheck
from backend.app.services.database_status import build_response, check_database

PATH = "/api/v1/database/status"
SECRET = "ClaveUltraSecreta77"
SENSITIVE = (SECRET, "usuario_secreto", "cluster-secreto.example.net", "10.20.30.40",
             "proyectoref123456", "CultivoIca_BD", "sample_mflix", "infraestructura_portuaria")
ERRORS = {
    "agricola": MongoAgricolaConnectionError("No se pudo conectar a MongoDB Atlas agrícola."),
    "portuario": MongoPortuarioAuthError("MongoDB Atlas portuario rechazó las credenciales."),
    "postgresql": PostgreSQLConnectionError("No se pudo conectar a PostgreSQL."),
}


class FakeClient:
    """Cliente falso con la misma interfaz mínima (is_configured, ping)."""

    def __init__(self, ping_result=None, error: Exception | None = None, configured: bool = True,
                 barrier: threading.Barrier | None = None) -> None:
        self.is_configured = configured
        self._result = ping_result
        self._error = error
        self._barrier = barrier
        self.calls = 0

    def ping(self):
        self.calls += 1
        if self._barrier is not None:
            self._barrier.wait(timeout=5)  # solo pasa si las tres comprobaciones corren a la vez
        if self._error is not None:
            raise self._error
        return self._result

    def close(self) -> None:  # el lifespan existente cierra los clientes Mongo
        self.closed = True


def ok(name: str, **kw) -> FakeClient:
    return FakeClient(ping_result=True if name == "postgresql" else {"ok": 1.0}, **kw)


def make_app(clients: dict[str, FakeClient], settings: Settings | None = None):
    app = create_app(settings or Settings(_env_file=None))
    app.state.mongo_agricola = clients["agricola"]
    app.state.mongo_portuario = clients["portuario"]
    app.state.postgresql = clients["postgresql"]
    return app


def get_status(app, path: str = PATH):
    with TestClient(app) as http:
        return http.get(path)


# --------------------------------------------- combinaciones de disponibilidad
NAMES = ("agricola", "portuario", "postgresql")


@pytest.mark.parametrize("up", list(itertools.product([True, False], repeat=3)))
def test_estado_general_resumen_y_http(up: tuple[bool, bool, bool]) -> None:
    clients = {n: ok(n) if u else FakeClient(error=ERRORS[n]) for n, u in zip(NAMES, up)}
    response = get_status(make_app(clients))
    body = response.json()
    connected = sum(up)
    expected = "healthy" if connected == 3 else "unavailable" if connected == 0 else "degraded"
    assert body["status"] == expected
    assert response.status_code == (503 if connected == 0 else 200)
    assert body["summary"] == {"total": 3, "connected": connected, "unavailable": 3 - connected}
    for name, u in zip(NAMES, up):
        db = body["databases"][name]
        assert db["status"] == ("connected" if u else "unavailable")
        if u:
            assert isinstance(db["latency_ms"], float) and db["latency_ms"] >= 0 and db["message"] is None
        else:
            assert db["latency_ms"] is None and db["message"] == "Conexión no disponible."


def test_respuesta_tiene_exactamente_el_contrato() -> None:
    body = get_status(make_app({n: ok(n) for n in NAMES})).json()
    assert set(body) == {"status", "databases", "summary", "checked_at"}
    assert set(body["databases"]) == set(NAMES)
    assert all(set(d) == {"status", "latency_ms", "message"} for d in body["databases"].values())


# --------------------------------------------------------- configuración ausente
def test_configuracion_ausente_con_clientes_reales_no_conecta_ni_da_500(monkeypatch) -> None:
    def boom(*a, **k):
        raise AssertionError("no debía intentar conectar")

    monkeypatch.setattr("backend.app.database.mongo_agricola.MongoClient", boom)
    monkeypatch.setattr("backend.app.database.mongo_portuario.MongoClient", boom)
    monkeypatch.setattr("psycopg.connect", boom)
    app = create_app(Settings(_env_file=None))  # sin ninguna variable de conexión
    response = get_status(app)
    body = response.json()
    assert response.status_code == 503 and body["status"] == "unavailable"
    assert all(d == {"status": "not_configured", "latency_ms": None, "message": "Configuración ausente."}
               for d in body["databases"].values())
    assert body["summary"] == {"total": 3, "connected": 0, "unavailable": 3}


def test_not_configured_cuenta_como_no_disponible_y_no_hace_ping() -> None:
    clients = {"agricola": ok("agricola"), "portuario": ok("portuario"),
               "postgresql": FakeClient(configured=False)}
    response = get_status(make_app(clients))
    assert response.status_code == 200 and response.json()["status"] == "degraded"
    assert response.json()["summary"]["unavailable"] == 1
    assert clients["postgresql"].calls == 0


# ------------------------------------------------------- fallos independientes
@pytest.mark.parametrize("failing", NAMES)
@pytest.mark.parametrize("error", ["safe", "unexpected"])
def test_fallo_de_un_cliente_no_impide_comprobar_los_demas(failing: str, error: str) -> None:
    exc = ERRORS[failing] if error == "safe" else RuntimeError(f"fallo raro {SECRET}")
    clients = {n: FakeClient(error=exc) if n == failing else ok(n) for n in NAMES}
    body = get_status(make_app(clients)).json()
    assert body["status"] == "degraded" and body["databases"][failing]["status"] == "unavailable"
    assert all(clients[n].calls == 1 for n in NAMES)
    assert all(body["databases"][n]["status"] == "connected" for n in NAMES if n != failing)


@pytest.mark.parametrize("result", [{"ok": 0}, {}, False, None, "ok"])
def test_ping_sin_confirmacion_es_unavailable(result) -> None:
    check = check_database(FakeClient(ping_result=result))
    assert check.status == "unavailable" and check.latency_ms is None


# ------------------------------------------------------------- concurrencia
def test_las_tres_comprobaciones_corren_en_paralelo() -> None:
    barrier = threading.Barrier(3)
    clients = {n: ok(n, barrier=barrier) for n in NAMES}
    body = get_status(make_app(clients)).json()
    # Si se ejecutaran en serie, la barrera agotaría su tiempo y fallarían las tres
    assert body["status"] == "healthy"


# ----------------------------------------------------------- latencia y fecha
def test_latencia_con_reloj_monotonico() -> None:
    ticks = iter([10.0, 10.25])
    check = check_database(ok("agricola"), clock=lambda: next(ticks))
    assert check == DatabaseCheck(status="connected", latency_ms=250.0)


def test_checked_at_en_utc() -> None:
    before = datetime.now(UTC)
    body = get_status(make_app({n: ok(n) for n in NAMES})).json()
    after = datetime.now(UTC)
    assert body["checked_at"].endswith("Z")
    checked = datetime.fromisoformat(body["checked_at"].replace("Z", "+00:00"))
    assert checked.tzinfo is not None and checked.utcoffset().total_seconds() == 0
    assert before <= checked <= after


def test_build_response_sin_bases() -> None:
    r = build_response({}, datetime.now(UTC))
    assert r.status == "unavailable" and r.summary.total == 0


# ---------------------------------------------------------- datos sensibles
def test_respuesta_sin_credenciales_ni_datos_internos() -> None:
    leaky = RuntimeError(f"mongodb+srv://usuario_secreto:{SECRET}@cluster-secreto.example.net "
                         f"10.20.30.40 postgres.proyectoref123456 CultivoIca_BD sample_mflix")
    settings = Settings(
        _env_file=None,
        mongodb_agricola_uri=f"mongodb+srv://usuario_secreto:{SECRET}@cluster-secreto.example.net/",
        mongodb_agricola_database="CultivoIca_BD",
        mongodb_portuario_database="sample_mflix",
        mongodb_portuario_collection="infraestructura_portuaria",
    )
    clients = {n: FakeClient(error=leaky) for n in NAMES}
    response = get_status(make_app(clients, settings))
    text = response.text
    assert response.status_code == 503
    for value in SENSITIVE:
        assert value not in text
    assert "Traceback" not in text and "RuntimeError" not in text


# ----------------------------------------------- prefijo, reutilización, compatibilidad
def test_respeta_api_prefix() -> None:
    app = make_app({n: ok(n) for n in NAMES}, Settings(_env_file=None, api_prefix="/api/v2"))
    with TestClient(app) as http:
        assert http.get("/api/v2/database/status").status_code == 200
        assert http.get(PATH).status_code == 404
        assert http.get("/api/v2/health").status_code == 200


def test_reutiliza_los_clientes_de_app_state(monkeypatch) -> None:
    clients = {n: ok(n) for n in NAMES}
    app = make_app(clients)

    def no_new_clients(*a, **k):
        raise AssertionError("no debe crear clientes nuevos")

    for cls in (MongoAgricolaClient, MongoPortuarioClient, PostgreSQLClient):
        monkeypatch.setattr(cls, "from_settings", classmethod(no_new_clients))
        monkeypatch.setattr(cls, "__init__", no_new_clients)
    with TestClient(app) as http:
        assert http.get(PATH).json()["status"] == "healthy"
        assert http.get(PATH).status_code == 200
    assert all(c.calls == 2 for c in clients.values())


def test_crear_app_registra_los_tres_clientes_sin_conectar(monkeypatch) -> None:
    def boom(*a, **k):
        raise AssertionError("no debía conectar al crear la app")

    monkeypatch.setattr("backend.app.database.mongo_agricola.MongoClient", boom)
    monkeypatch.setattr("backend.app.database.mongo_portuario.MongoClient", boom)
    monkeypatch.setattr("psycopg.connect", boom)
    app = create_app(Settings(_env_file=None, postgresql_uri="postgresql://u:p@h:5432/d"))
    assert isinstance(app.state.mongo_agricola, MongoAgricolaClient)
    assert isinstance(app.state.mongo_portuario, MongoPortuarioClient)
    assert isinstance(app.state.postgresql, PostgreSQLClient)


def test_root_y_health_sin_cambios_y_sin_consultar_bases() -> None:
    clients = {n: FakeClient(error=AssertionError("no debía consultarse")) for n in NAMES}
    with TestClient(make_app(clients)) as http:
        assert http.get("/").json() == {"proyecto": "AgroPort Ica", "mensaje": "API funcionando correctamente"}
        assert http.get("/api/v1/health").json() == {"status": "ok", "service": "agroport-backend"}
    assert all(c.calls == 0 for c in clients.values())


def test_endpoint_documentado_en_openapi() -> None:
    with TestClient(make_app({n: ok(n) for n in NAMES})) as http:
        spec = http.get("/openapi.json").json()
    op = spec["paths"][PATH]["get"]
    assert {"200", "503"} <= set(op["responses"])
