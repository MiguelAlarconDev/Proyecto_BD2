"""Configuración compartida de pytest.

Las pruebas marcadas con ``@pytest.mark.integration`` usan servicios reales
(MongoDB Atlas) y solo se ejecutan de forma explícita:

    python -m pytest --run-integration -m integration
"""

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-integration",
        action="store_true",
        default=False,
        help="ejecutar pruebas de integración contra bases de datos reales",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-integration"):
        return
    skip = pytest.mark.skip(reason="prueba de integración: usar --run-integration")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)
