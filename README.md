# AgroPort Ica

Sistema de información para la planificación agroexportadora de la región Ica.
Proyecto del curso **Base de Datos II**.

## Descripción

AgroPort Ica integra información agrícola y portuaria almacenada en bases de datos
SQL y NoSQL para apoyar la planificación logística de la agroexportación: consulta
de lugares de producción, infraestructura portuaria, evaluación de certificaciones,
estimación de producción y generación de recomendaciones logísticas preliminares.

## Problemática

Deficiente integración de la información agrícola y portuaria para la planificación
logística de la agroexportación en la región Ica. Los datos de producción y los de
infraestructura portuaria se encuentran dispersos y en formatos distintos, lo que
dificulta su análisis conjunto.

## Solución propuesta

Un backend que integra tres bases de datos independientes en la nube y expone una
API REST para consultar la información, evaluar certificaciones, estimar la
producción y generar recomendaciones logísticas preliminares.

## Arquitectura general

| Componente | Tecnología | Responsabilidad |
|---|---|---|
| Base de datos agrícola | MongoDB Atlas (1) | Certificaciones de lugares de producción (SENASA), colecciones mensuales 2026 y fragmentos por provincia |
| Base de datos portuaria | MongoDB Atlas (2) | Dataset de infraestructura portuaria del Perú (2022-2026) |
| Base de datos relacional | PostgreSQL 17 (Supabase, Session Pooler) | Información generada por el sistema; fragmentación horizontal (rango y lista) y vertical |
| Backend | Python + FastAPI | Integración de las tres fuentes y lógica de negocio |
| Frontend | Pendiente | Pendiente de definición |

Detalle completo en [docs/architecture.md](docs/architecture.md).

## Tecnologías

- Python 3.14
- FastAPI 0.165
- Uvicorn (servidor ASGI)
- Pydantic / pydantic-settings (validación y configuración)
- PyMongo 4.20 (MongoDB Atlas)
- Psycopg 3.3 (PostgreSQL / Supabase, sin ORM)
- pytest + FastAPI TestClient (pruebas)

## Estructura de carpetas

```text
Proyecto_BD2/
├── backend/
│   ├── __init__.py
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py              # Fábrica create_app() e instancia `app`
│   │   ├── core/
│   │   │   ├── __init__.py
│   │   │   └── config.py        # Configuración desde variables de entorno
│   │   ├── database/
│   │   │   ├── __init__.py
│   │   │   ├── mongo_agricola.py   # Conexión a MongoDB Atlas agrícola (multicolección)
│   │   │   ├── mongo_portuario.py  # Conexión a MongoDB Atlas portuario
│   │   │   └── postgresql.py       # Cliente PostgreSQL (Supabase), psycopg 3
│   │   ├── adapters/            # Traducción de esquemas externos (pendiente)
│   │   ├── repositories/        # Acceso a datos (pendiente)
│   │   ├── models/              # Modelos de dominio (pendiente)
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   ├── health.py        # Esquemas de respuesta de / y /health
│   │   │   └── database_status.py  # Contrato de /database/status
│   │   ├── services/
│   │   │   └── database_status.py  # Ping concurrente de las tres bases
│   │   └── routers/
│   │       ├── __init__.py
│   │       ├── root.py          # GET /
│   │       ├── health.py        # GET /api/v1/health
│   │       └── database.py      # GET /api/v1/database/status
│   ├── scripts/
│   │   ├── __init__.py
│   │   ├── inspect_mongo_agricola.py   # Inspección y validación de fragmentos agrícolas
│   │   ├── inspect_mongo_portuario.py  # Inspección de solo lectura del dataset
│   │   ├── validate_portuario_adapter.py  # Revalidación del adaptador con datos reales
│   │   └── inspect_postgresql.py       # Inspección de solo lectura de PostgreSQL
│   ├── tests/
│   │   ├── __init__.py
│   │   ├── conftest.py                 # Opción --run-integration
│   │   ├── test_health.py
│   │   ├── test_database_status.py     # Unitarias (clientes falsos)
│   │   ├── test_database_status_integration.py  # Real: las tres bases a la vez
│   │   ├── test_mongo_portuario.py     # Unitarias con mocks
│   │   ├── test_inspect_mongo_portuario.py
│   │   ├── test_mongo_portuario_integration.py  # Reales (explícitas)
│   │   ├── test_mongo_agricola.py      # Unitarias con mocks
│   │   ├── test_inspect_mongo_agricola.py
│   │   ├── test_mongo_agricola_integration.py   # Reales (explícitas)
│   │   ├── test_validate_portuario_adapter.py
│   │   ├── test_postgresql.py          # Unitarias (connect falso)
│   │   ├── test_inspect_postgresql.py
│   │   └── test_postgresql_integration.py  # Reales (explícitas, solo lectura)
│   └── requirements.txt
├── docs/
│   ├── architecture.md
│   └── database/
│       ├── mongodb-agricola.md         # Colecciones, esquema y fragmentación
│       ├── mongodb-portuario.md        # Esquema real y calidad de datos
│       └── postgresql-supabase.md      # Esquema real, fragmentación y seguridad
├── .env.example
├── .gitignore
├── pytest.ini
└── README.md
```

## Configuración del entorno virtual

Desde la raíz del repositorio, en PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Si PowerShell bloquea la activación por la política de ejecución:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

## Instalación de dependencias

```powershell
python -m pip install -r backend\requirements.txt
```

## Variables de entorno

Copiar la plantilla y completar los valores cuando el equipo proporcione las credenciales:

```powershell
Copy-Item .env.example .env
```

El archivo `.env` está excluido de Git. **Nunca** se deben versionar credenciales.
La aplicación inicia correctamente aunque las variables de conexión estén vacías
o aunque `.env` no exista.

## Gestión segura de credenciales

Este repositorio es **público**. Ningún integrante del equipo debe subir al
repositorio contraseñas, tokens, claves de API ni cadenas de conexión completas,
en ningún archivo (código, documentación, notas, capturas o mensajes de commit).

- Las credenciales se guardan solo en el archivo `.env` local de cada integrante.
- `.env.example` contiene únicamente los **nombres** de las variables, con valores vacíos.
- Las credenciales se comparten por un canal privado del equipo, nunca mediante Git.
- En la documentación, usar marcadores como `mongodb+srv://<usuario>:<contraseña>@<host>/`.
- Antes de cada commit, revisar `git status` y `git diff --cached`.
- Si una credencial llega a publicarse, se debe **rotar de inmediato** en el servicio
  correspondiente (MongoDB Atlas, Supabase). Eliminar el archivo no basta, porque el
  valor permanece en el historial de Git.

## Ejecución local

Desde la raíz del repositorio, con el entorno virtual activo:

```powershell
uvicorn backend.app.main:app --reload
```

- API: http://127.0.0.1:8000/
- Swagger UI: http://127.0.0.1:8000/docs
- ReDoc: http://127.0.0.1:8000/redoc

## Endpoints disponibles

| Método | Ruta | Descripción | Respuesta |
|---|---|---|---|
| GET | `/` | Información básica de la API | `{"proyecto": "AgroPort Ica", "mensaje": "API funcionando correctamente"}` |
| GET | `/api/v1/health` | Estado de la aplicación | `{"status": "ok", "service": "agroport-backend"}` |
| GET | `/api/v1/database/status` | Disponibilidad real de las tres bases de datos | Ver abajo (200 o 503) |
| GET | `/docs` | Documentación Swagger UI | HTML |
| GET | `/redoc` | Documentación ReDoc | HTML |
| GET | `/openapi.json` | Esquema OpenAPI | JSON |

> El health check solo confirma que la aplicación está en ejecución. **No** verifica
> la conectividad con las bases de datos; para eso está `/api/v1/database/status`.

## Estado de las bases de datos

`GET {API_PREFIX}/database/status` (por defecto `/api/v1/database/status`) hace un ping
real y de **solo lectura** a las tres bases desde la misma instancia de FastAPI:

- **MongoDB agrícola y portuario:** comando `ping`.
- **PostgreSQL:** `SELECT 1` en una transacción `READ ONLY`.

| | `/api/v1/health` | `/api/v1/database/status` |
|---|---|---|
| Qué comprueba | Que el proceso responde | Que cada base de datos responde |
| Consulta bases de datos | No | Sí (ping de lectura) |
| Código HTTP | Siempre 200 | 200 (`healthy`/`degraded`) o 503 (`unavailable`) |
| Duración típica | Milisegundos | ~2 s (domina PostgreSQL, ver limitaciones) |

**Estados por base:** `connected`, `unavailable` (el ping falló) o `not_configured` (faltan
variables; no se intenta conectar). Las dos últimas cuentan como no disponibles en el resumen.
`latency_ms` solo tiene valor si el ping fue exitoso; si no, es `null`.

**Estado general:** `healthy` (3/3 conectadas, HTTP 200), `degraded` (1 o 2, HTTP 200) o
`unavailable` (0, HTTP **503**).

Uso:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/database/status
curl -i http://127.0.0.1:8000/api/v1/database/status
```

Respuesta **real** (2026-11-30, primera llamada de una instancia nueva):

```json
{
  "status": "healthy",
  "databases": {
    "agricola":   {"status": "connected", "latency_ms": 1869.8, "message": null},
    "portuario":  {"status": "connected", "latency_ms": 2693.8, "message": null},
    "postgresql": {"status": "connected", "latency_ms": 2178.7, "message": null}
  },
  "summary": {"total": 3, "connected": 3, "unavailable": 0},
  "checked_at": "2026-12-01T01:02:03.443816Z"
}
```

**Resultados reales y pruebas (Fase 2.6):**

- Las tres conexiones se verificaron **simultáneamente** desde una misma instancia.
- **7 llamadas reales**, todas `healthy` (3/3, HTTP 200).
- **357 pruebas ordinarias aprobadas**, sin red y con 18 de integración omitidas por defecto.
- **18 pruebas de integración aprobadas en dos ejecuciones completas**: las 17 anteriores más
  la de este endpoint con las tres bases reales.

**Limitaciones:**

- Las llamadas siguientes tardan **~2 s**. Domina PostgreSQL, que abre una conexión TLS nueva
  en cada operación (sin pool en el cliente); MongoDB responde en ~100 ms al reutilizar su pool.
- La primera llamada de una instancia tarda más (2–6 s), porque incluye DNS, TLS y
  autenticación.
- En el peor caso, la duración la fijan los timeouts de cada cliente: 5 s de selección de
  servidor en MongoDB, con hasta 2 reintentos, y 10 s de conexión en PostgreSQL. No hay caché
  ni timeout global.
- El error TLS intermitente de MongoDB **no apareció** en estas ejecuciones, pero **no se
  considera resuelto**. Si reaparece, la base afectada se informa como `unavailable` y el
  estado general como `degraded`.

La respuesta nunca incluye URIs, usuarios, hosts, IP, referencias de proyecto, nombres de
bases o colecciones ni excepciones. Ante un fallo solo se devuelve
`"message": "Conexión no disponible."` o `"Configuración ausente."`. Más detalles en
[docs/architecture.md §8](docs/architecture.md).

> Los esquemas, colecciones, fragmentaciones, roles y permisos de las tres bases los
> administran los integrantes responsables de cada una. Quedan **fuera del alcance del
> backend**, que se adapta a los esquemas existentes y no los modifica.

## Ejecución de pruebas

Desde la raíz del repositorio:

```powershell
python -m pytest
```

La configuración (`pytest.ini`) define la ruta de las pruebas y el `pythonpath`.
La suite por defecto **no** accede a Internet ni requiere credenciales: usa mocks.

Las pruebas de integración contra MongoDB Atlas son explícitas y necesitan `.env`:

```powershell
python -m pytest --run-integration -m integration
```

## Inspección del dataset portuario

Script de **solo lectura** que resume campos, tipos BSON y calidad de datos de la
colección portuaria, sin imprimir credenciales ni exportar el dataset:

```powershell
python -m backend.scripts.inspect_mongo_portuario --samples 5
```

Los resultados están documentados en [docs/database/mongodb-portuario.md](docs/database/mongodb-portuario.md).

## Revalidación del adaptador portuario

Script de **solo lectura** que lee todos los documentos portuarios, los pasa por el
adaptador existente y resume: conteos por corte, documentos adaptados, errores,
advertencias, variantes de `TRAFICO`, terminales de Ica y terminales marítimos públicos con
contenedores. También verifica que el usuario no tenga permisos de escritura:

```powershell
python -m backend.scripts.validate_portuario_adapter --json revalidacion_portuaria.json
```

> La conexión con Atlas presenta errores TLS intermitentes, con causa raíz no confirmada.
> Si el script termina con `MongoPortuarioConnectionError`, vuelva a ejecutarlo.
> Resultados: [docs/database/mongodb-portuario.md §13](docs/database/mongodb-portuario.md).

## Inspección de PostgreSQL (Supabase)

`POSTGRESQL_URI` debe ser la URI del **Session Pooler** de Supabase (IPv4). La conexión
directa `db.<ref>.supabase.co` solo tiene IPv6 y falla en redes sin IPv6. El cliente
exige TLS (`sslmode=require` o superior).

Script de **solo lectura** (una transacción `READ ONLY`) que inventaría tablas, columnas,
restricciones, índices, triggers, RLS y privilegios, y valida las fragmentaciones:

```powershell
python -m backend.scripts.inspect_postgresql --json reporte_postgresql.json
python -m pytest backend/tests/test_postgresql_integration.py --run-integration -v
```

Resultados: [docs/database/postgresql-supabase.md](docs/database/postgresql-supabase.md).

## Inspección de la base agrícola

Script de **solo lectura** que lista y clasifica las colecciones, cuenta documentos,
perfila el esquema y valida la fragmentación horizontal por provincia:

```powershell
python -m backend.scripts.inspect_mongo_agricola --samples 1 --json reporte_agricola.json
```

Los resultados están documentados en [docs/database/mongodb-agricola.md](docs/database/mongodb-agricola.md).

## Estado actual del desarrollo

**Fase 1 — Inicialización y estructura base del backend: completada.**
**Fase 2.1 — Conexión e inspección de MongoDB Atlas portuario: completada.**
**Fase 2.3 — Conexión e inspección de MongoDB Atlas agrícola: completada.**
**Fase 2.4 — Revalidación de MongoDB Atlas portuario: completada.**
**Fase 2.5 — Conexión e inspección de PostgreSQL (Supabase): completada (tablas vacías).**
**Fase 2.6 — Verificación conjunta de las tres bases (`/api/v1/database/status`): completada.**

- [x] Estructura modular del backend
- [x] Aplicación FastAPI con Swagger y ReDoc
- [x] Endpoints `/` y `/api/v1/health`
- [x] Configuración por variables de entorno (`.env.example`)
- [x] Pruebas automatizadas
- [x] Conexión a MongoDB Atlas portuario (solo lectura) y documentación del esquema real
- [ ] Modelos, adaptador y repositorio portuarios (Fase 2.2)
- [x] Conexión a MongoDB Atlas agrícola (solo lectura), inspección del esquema y validación de la fragmentación horizontal
- [ ] Modelo, adaptador y repositorio agrícolas
- [x] Conexión a PostgreSQL en Supabase (solo lectura), inspección del esquema y validación estructural de las fragmentaciones
- [ ] Demostración de las fragmentaciones PostgreSQL con registros (tablas vacías)
- [ ] CRUD sobre PostgreSQL
- [ ] Lógica de negocio agroexportadora
- [ ] Frontend
