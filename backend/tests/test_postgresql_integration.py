"""Pruebas de integración REALES contra PostgreSQL (Supabase). Solo lectura.

Se omiten por defecto. Ejecución explícita (requiere .env con la URI del Session Pooler):

    python -m pytest backend/tests/test_postgresql_integration.py --run-integration -v

Todas las consultas se ejecutan en transacciones READ ONLY. Verifican propiedades
estructurales (no conteos fijos), para no depender de los datos que se carguen.
"""

import pytest

from backend.app.core.config import Settings
from backend.app.database.postgresql import PostgreSQLClient
from backend.scripts.inspect_postgresql import EXPECTED_TABLES, EXPECTED_VIEWS, inspect

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def client() -> PostgreSQLClient:
    client = PostgreSQLClient.from_settings(Settings())
    if not client.is_configured:
        pytest.skip("Variable no configurada: POSTGRESQL_URI")
    return client


@pytest.fixture(scope="module")
def report(client: PostgreSQLClient) -> dict:
    return client.run(inspect, read_only=True)


def test_select_1(client: PostgreSQLClient) -> None:
    assert client.ping() is True


def test_transaccion_solo_lectura_y_tls(client: PostgreSQLClient) -> None:
    row = client.fetch_one(
        "SELECT current_setting('transaction_read_only') AS ro, current_setting('server_version_num')::int AS v"
    )
    assert row["ro"] == "on" and row["v"] >= 150000
    assert client.run(lambda conn: conn.pgconn.ssl_in_use) is True


def test_consulta_parametrizada(client: PostgreSQLClient) -> None:
    row = client.fetch_one("SELECT %s::text AS eco, %s::int + 1 AS n", ("o'hara; DROP TABLE x", 41))
    assert row == {"eco": "o'hara; DROP TABLE x", "n": 42}


def test_inventario_esperado(report: dict) -> None:
    inv = report["inventario"]
    assert inv["coincide"], inv
    assert inv["tablas_reales"] == len(EXPECTED_TABLES) and inv["vistas_reales"] == len(EXPECTED_VIEWS)


@pytest.mark.parametrize("clave", ["fragmentacion_rango", "fragmentacion_lista"])
def test_fragmentacion_horizontal_estructura(report: dict, clave: str) -> None:
    f = report[clave]
    assert f["particionada"] and not f["particiones_faltantes"]
    assert all(p["limites_coinciden"] for p in f["particiones"]), f["particiones"]
    assert f["estado"] in ("ESTRUCTURA_CORRECTA_SIN_DATOS", "VALIDADA_CON_DATOS"), f
    assert f["explain"]["poda_correcta"], f["explain"]["plan"]


def test_clave_primaria_de_rango(report: dict) -> None:
    assert report["fragmentacion_rango"]["clave_primaria"] == ["id", "created_at"]


def test_fragmentacion_vertical_estructura(report: dict) -> None:
    v = report["fragmentacion_vertical"]
    assert v["existe"] and v["columnas_esperadas_correctas"]
    assert all(pk == [["id"]] for pk in v["claves_primarias"].values())
    assert v["correspondencia_ids"] and v["reconstruccion_equivalente"]
    assert v["vista"]["equivalente"]
