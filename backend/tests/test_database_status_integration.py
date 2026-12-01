"""Integración REAL: GET {API_PREFIX}/database/status con las tres conexiones.

Se omite por defecto. Ejecución explícita (requiere .env e Internet):

    python -m pytest backend/tests/test_database_status_integration.py --run-integration -v

Solo hace pings de lectura (MongoDB ``ping`` y PostgreSQL ``SELECT 1``). No asume
que las tres bases responden a la vez: si una falla, la prueba falla e indica cuál.
"""

import re
from urllib.parse import unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.main import create_app

pytestmark = pytest.mark.integration


def _sensitive_values(settings: Settings) -> set[str]:
    values: set[str] = set()
    for uri in (settings.mongodb_agricola_uri, settings.mongodb_portuario_uri, settings.postgresql_uri):
        if not uri:
            continue
        parts = urlsplit(uri)
        values |= {uri, parts.hostname or ""}
        for raw in (parts.username, parts.password):
            if raw:
                values |= {raw, unquote(raw)}
        values |= set(re.findall(r"(?:postgres\.|db\.)([a-z0-9]{10,})", uri))
    values |= {settings.mongodb_agricola_database, settings.mongodb_portuario_database,
               settings.mongodb_portuario_collection}
    return {v for v in values if v and len(v) >= 4}


def test_tres_bases_conectadas_desde_una_instancia() -> None:
    settings = Settings()
    app = create_app(settings)
    with TestClient(app) as http:
        response = http.get(f"{settings.api_prefix}/database/status")
    body = response.json()
    estados = {name: db["status"] for name, db in body["databases"].items()}
    assert response.status_code == 200 and body["status"] == "healthy", estados
    assert body["summary"] == {"total": 3, "connected": 3, "unavailable": 0}
    assert all(db["latency_ms"] is not None and db["latency_ms"] > 0 for db in body["databases"].values())
    for value in _sensitive_values(settings):
        assert value not in response.text
