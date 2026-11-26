"""Pruebas de integración REALES contra MongoDB Atlas portuario.

Se omiten por defecto. Ejecución explícita (requiere .env e Internet):

    python -m pytest --run-integration -m integration

Solo realizan operaciones de lectura.
"""

import pytest

from backend.app.core.config import Settings
from backend.app.database.mongo_portuario import MongoPortuarioClient

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def client():
    client = MongoPortuarioClient.from_settings(Settings())
    if not client.is_configured:
        pytest.skip(f"Variables no configuradas: {', '.join(client.missing_settings)}")
    yield client
    client.close()


def test_ping_real(client: MongoPortuarioClient) -> None:
    assert client.ping().get("ok") == 1


def test_coleccion_existe(client: MongoPortuarioClient) -> None:
    db = client.get_database()
    names = client.run(lambda: db.list_collection_names(filter={"name": client.collection_name}))
    assert client.collection_name in names


def test_lectura_y_conteo(client: MongoPortuarioClient) -> None:
    collection = client.get_collection()
    assert client.run(lambda: collection.count_documents({})) > 0
    doc = client.run(lambda: collection.find_one({}, {"_id": 0, "ID_TERMINAL": 1, "FECHA_CORTE": 1}))
    assert doc is not None
