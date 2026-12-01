"""Punto de entrada de la API de AgroPort Ica.

Ejecución local (desde la raíz del repositorio):
    uvicorn backend.app.main:app --reload
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.core.config import Settings, get_settings
from backend.app.database.mongo_agricola import MongoAgricolaClient
from backend.app.database.mongo_portuario import MongoPortuarioClient
from backend.app.database.postgresql import PostgreSQLClient
from backend.app.routers import database, health, root

DESCRIPTION = (
    "API del sistema **AgroPort Ica** para la planificación agroexportadora de la "
    "región Ica. Integra información agrícola y portuaria (MongoDB Atlas) con la "
    "información generada por el sistema (PostgreSQL en Supabase)."
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # No se conecta al iniciar: los clientes MongoDB son diferidos y la API debe
    # arrancar aunque MongoDB no esté configurado o disponible.
    yield
    try:
        app.state.mongo_portuario.close()
    finally:
        app.state.mongo_agricola.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construye y configura la aplicación FastAPI."""
    settings = settings or get_settings()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=DESCRIPTION,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.mongo_portuario = MongoPortuarioClient.from_settings(settings)
    app.state.mongo_agricola = MongoAgricolaClient.from_settings(settings)
    # Conexiones PostgreSQL bajo demanda (una por operación): no hay nada que cerrar
    # en el lifespan y crear el cliente no abre conexiones.
    app.state.postgresql = PostgreSQLClient.from_settings(settings)

    app.include_router(root.router)
    app.include_router(health.router, prefix=settings.api_prefix)
    app.include_router(database.router, prefix=settings.api_prefix)

    return app


app = create_app()
