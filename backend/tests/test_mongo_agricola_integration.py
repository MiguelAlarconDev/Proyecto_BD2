"""Pruebas de integración REALES contra MongoDB Atlas agrícola (solo lectura).

Se omiten por defecto. Ejecución explícita (requiere .env e Internet):

    python -m pytest --run-integration -m integration
"""

import pytest

from backend.app.core.config import Settings
from backend.app.database.mongo_agricola import MongoAgricolaClient, group_collections
from backend.scripts.inspect_mongo_agricola import union_pipeline, validate_fragmentation

pytestmark = pytest.mark.integration

MESES_REPORTADOS = [
    "enero_2026", "febrero_2026", "marzo_2026", "abril_2026", "mayo_2026", "junio_2026",
    "julio_2026", "agosto_2026", "setiembre_2026", "octubre_2026",
]


@pytest.fixture(scope="module")
def client():
    client = MongoAgricolaClient.from_settings(Settings())
    if not client.is_configured:
        pytest.skip(f"Variables no configuradas: {', '.join(client.missing_settings)}")
    yield client
    client.close()


@pytest.fixture(scope="module")
def grupos(client: MongoAgricolaClient) -> dict:
    return group_collections(client.list_collection_names())


def test_ping_real(client: MongoAgricolaClient) -> None:
    assert client.ping().get("ok") == 1


def test_colecciones_mensuales_reportadas_existen(grupos: dict) -> None:
    mensuales = [i.name for i in grupos["mensuales"]]
    assert set(MESES_REPORTADOS) <= set(mensuales)


def test_conteo_y_lectura(client: MongoAgricolaClient) -> None:
    assert client.count_documents("enero_2026") > 0
    doc = client.find("enero_2026", projection={"_id": 0, "PROVINCIA": 1}, limit=1)
    assert doc and "PROVINCIA" in doc[0]


@pytest.mark.parametrize("periodo", ["enero_2026", "febrero_2026", "marzo_2026"])
def test_fragmentacion_horizontal_real(client: MongoAgricolaClient, grupos: dict, periodo: str) -> None:
    infos = grupos["provinciales"].get(periodo)
    if not infos:
        pytest.skip(f"{periodo} no tiene fragmentos provinciales")
    nombres = [i.name for i in infos]
    fragmentos = {i.province: client.find(i.name) for i in infos}
    reconstruida = client.aggregate(nombres[0], union_pipeline(nombres))
    r = validate_fragmentation(client.find(periodo), fragmentos, reconstruida)
    assert r["conteo_coincide"], r["conteo_por_fragmento"]
    assert r["exclusividad"], r["documentos_ajenos_por_fragmento"]
    assert r["disyuncion"]
    assert r["completitud"], r["ejemplos_faltantes"]
    assert r["reconstruccion_equivalente"], r["ejemplos_sobrantes"]
