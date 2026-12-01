"""Estado de las dependencias remotas (MongoDB agrícola, MongoDB portuario, PostgreSQL).

A diferencia de ``/health`` (solo indica que el proceso responde), este endpoint
hace un ping real de solo lectura a cada base de datos.
"""

import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response, status
from starlette.concurrency import run_in_threadpool

from backend.app.schemas.database_status import DatabaseStatusResponse
from backend.app.services.database_status import DATABASES, build_response, check_database

router = APIRouter(prefix="/database", tags=["database"])


@router.get(
    "/status",
    response_model=DatabaseStatusResponse,
    summary="Estado de las tres bases de datos",
    responses={503: {"model": DatabaseStatusResponse, "description": "Ninguna base de datos disponible"}},
)
async def database_status(request: Request, response: Response) -> DatabaseStatusResponse:
    """Comprueba las tres bases en paralelo, reutilizando los clientes de ``app.state``.

    Los clientes son síncronos: cada ping se ejecuta en el pool de hilos acotado de
    Starlette (el mismo que usa FastAPI para rutas síncronas), así que el event loop
    no se bloquea y se crean exactamente tres tareas por petición.
    """
    state = request.app.state
    clients = {name: getattr(state, attr) for name, attr in DATABASES.items()}
    checked_at = datetime.now(UTC)
    results = await asyncio.gather(
        *(run_in_threadpool(check_database, client) for client in clients.values())
    )
    body = build_response(dict(zip(clients, results)), checked_at)
    if body.status == "unavailable":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return body
