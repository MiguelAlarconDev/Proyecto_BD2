# Arquitectura de AgroPort Ica

Este documento describe la arquitectura del backend y cómo se integrarán las tres
bases de datos. Las secciones marcadas como **futuro** describen el diseño previsto.
Esas partes no se han implementado todavía.

## 1. Visión general

```mermaid
flowchart LR
    FE["Frontend<br/>(pendiente)"] -->|HTTP / JSON| API

    subgraph Backend["Backend - FastAPI"]
        API["Routers<br/>(APIRouter /api/v1)"] --> SVC["Services<br/>(lógica de negocio)"]
        SVC --> RA["Repositorio agrícola"]
        SVC --> RP["Repositorio portuario"]
        SVC --> RS["Repositorio relacional"]
        RA --> AA["Adaptador agrícola"]
        RP --> AP["Adaptador portuario"]
        AA --> M["Models<br/>(dominio interno)"]
        AP --> M
        CFG["core/config<br/>(variables de entorno)"] -.-> DB["database<br/>(conexiones)"]
    end

    RA --> MA[("MongoDB Atlas 1<br/>CultivoIca_BD<br/>colecciones mensuales + fragmentos")]
    RP --> MP[("MongoDB Atlas 2<br/>Infraestructura portuaria 2022-2026")]
    RS --> PG[("PostgreSQL 17 - Supabase<br/>Session Pooler (IPv4)<br/>Datos generados")]
```

## 2. Responsabilidad de cada base de datos

| Base de datos | Tipo | Responsabilidad | Uso por el backend |
|---|---|---|---|
| MongoDB Atlas 1 | NoSQL (documentos) | Certificaciones de lugares de producción 2026 (`CultivoIca_BD`): una colección por mes y fragmentos horizontales por provincia | Solo lectura (fuente externa) |
| MongoDB Atlas 2 | NoSQL (documentos) | Dataset de infraestructura portuaria del Perú, periodo 2022-2026 | Solo lectura (fuente externa) |
| PostgreSQL (Supabase) | SQL (relacional) | Información generada por el sistema: evaluaciones, estimaciones, recomendaciones | Lectura y escritura |

Otros integrantes del equipo despliegan y administran las tres bases de datos.
El backend no crea colecciones ni importa datasets. Tampoco define el esquema de
las fuentes MongoDB, sino que se adapta a los esquemas reales que reciba.

**Decisión de arquitectura (Fase 2.6):** los esquemas y su administración quedan **fuera
del alcance del backend**. Esto incluye tablas, colecciones, fragmentaciones,
restricciones, triggers, roles, permisos y políticas RLS. El backend se adapta a lo
existente y no lo modifica. Los problemas de integridad y seguridad detectados (ver
`database/*.md`) se comunican a los responsables de cada base.

## 3. Capas del backend y separación de responsabilidades

| Capa | Carpeta | Responsabilidad | Prohibido |
|---|---|---|---|
| Configuración | `core/` | Leer variables de entorno y exponer `Settings` | Lógica de negocio |
| Routers | `routers/` | Definir endpoints HTTP, validar la entrada y serializar la salida | Acceder directamente a la BD |
| Schemas | `schemas/` | Definir los contratos Pydantic de la API (request/response) | Lógica de negocio |
| Services | `services/` | Contener la lógica de negocio y orquestar los repositorios | Depender de drivers concretos |
| Repositories | `repositories/` | Ejecutar consultas y persistencia por fuente de datos | Reglas de negocio |
| Adapters | `adapters/` | Traducir documentos externos a modelos internos | Acceso a red / BD |
| Models | `models/` | Definir entidades del dominio independientes de la BD | Detalles de almacenamiento |
| Database | `database/` | Crear y cerrar conexiones (clientes Mongo y cliente PostgreSQL con psycopg) | Consultas de negocio |

El flujo de dependencias es unidireccional:
`routers → services → repositories → (adapters) → database`.

## 4. Capa de negocio (services)

Los servicios implementarán las funcionalidades del sistema (**futuro**):

- Consulta integrada de información agrícola y portuaria.
- Evaluación de certificaciones.
- Estimación de la producción.
- Generación de recomendaciones logísticas preliminares.

Los servicios trabajan solo con modelos de dominio. No saben si un dato proviene
de MongoDB o de PostgreSQL. Así se pueden probar con repositorios sustitutos y se
aíslan de los cambios de esquema.

## 5. Patrón adaptador (esquemas externos)

Los datasets de MongoDB tienen esquemas que define otro equipo y que pueden cambiar:
nombres de campos, tipos o anidamiento. Por eso no se deben usar tal cual dentro de
la lógica de negocio.

Cada fuente tendrá un **adaptador** que convierte el documento crudo en un modelo de
dominio interno:

```text
documento MongoDB (esquema externo)  →  Adaptador  →  Modelo de dominio (esquema interno)
```

- Si cambia un nombre de campo en el dataset, solo se modifica el adaptador.
- Los adaptadores son funciones puras, sin acceso a red, y fáciles de probar.
- **Pendiente:** se implementarán cuando se conozcan los esquemas reales. No se
  inventarán campos.

## 6. Patrón repositorio (acceso a datos)

Cada fuente tendrá un repositorio que encapsula cómo se consulta o persiste la
información:

- `RepositorioAgricola`: consultas a MongoDB Atlas 1 (lectura).
- `RepositorioPortuario`: consultas a MongoDB Atlas 2 (lectura).
- Repositorios relacionales: lectura y escritura en PostgreSQL (Supabase).

Los servicios dependen de los repositorios y no de PyMongo ni de psycopg (no se usa ORM). Los
nombres anteriores son **orientativos**. Se definirán junto con los esquemas reales.

## 7. Integración futura entre SQL y NoSQL

1. Los datos de origen (producción agrícola e infraestructura portuaria) se leen
   desde MongoDB a través de repositorios y adaptadores.
2. Los servicios combinan ambas fuentes en memoria, usando claves comunes que se
   acordarán con el equipo (por ejemplo, ubicación o región).
3. Los resultados generados por el sistema, como evaluaciones, estimaciones y
   recomendaciones, se guardan en PostgreSQL. Así se tiene integridad referencial
   y un historial consultable.
4. No existe una transacción distribuida entre motores. Las fuentes MongoDB se
   tratan como de solo lectura y la única escritura ocurre en PostgreSQL.

## 8. Configuración y tolerancia a fallos

- Toda la configuración de conexión se lee de variables de entorno (ver
  `.env.example`). Nunca se versionan credenciales.
- La aplicación debe iniciar aunque las variables estén vacías. Las conexiones se
  establecerán de forma diferida y cada integración informará su propio estado.
- El endpoint `/api/v1/health` solo indica que la aplicación está en ejecución.
- `GET /api/v1/database/status` (Fase 2.6) comprueba la disponibilidad **real** de las
  tres bases desde la misma instancia.

### 8.1 Diseño de `/database/status`

```text
routers/database.py ── asyncio.gather ──► run_in_threadpool(check_database, cliente) ×3
                                              │  (pool de hilos acotado de Starlette)
services/database_status.py                    ├─ app.state.mongo_agricola.ping()
  check_database(): not_configured | ping      ├─ app.state.mongo_portuario.ping()
  build_response(): estado general + resumen   └─ app.state.postgresql.ping()  (SELECT 1)
schemas/database_status.py: contrato Pydantic
```

- **Reutiliza los tres clientes de `app.state`.** No crea clientes ni duplica lógica de
  conexión, y mantiene sus timeouts y reintentos acotados.
- **Concurrencia sencilla.** Los clientes son síncronos, así que cada ping corre en el pool de
  hilos de Starlette mediante `run_in_threadpool`: no se bloquea el event loop y hay
  exactamente tres tareas por petición. Una prueba con `threading.Barrier(3)` demuestra que
  corren a la vez.
- **Aislamiento.** `check_database()` nunca lanza excepciones: cualquier fallo, sea una
  excepción segura del cliente o una inesperada, se convierte en `unavailable` con un mensaje
  genérico. En el log solo se registra el tipo de excepción, y los clientes ya registran el
  detalle sanitizado.
- **Latencia** con `time.perf_counter()` (monotónico), solo para pings exitosos.
  **`checked_at`** se genera en UTC.
- **Contrato:** `DatabaseStatusResponse` → `status` (`healthy` | `degraded` | `unavailable`),
  `databases.{agricola,portuario,postgresql}` → `{status, latency_ms, message}`,
  `summary {total, connected, unavailable}` y `checked_at`.
- **HTTP 200** para `healthy` y `degraded`; **503** para `unavailable`.
- **Respuesta pública sin datos sensibles.** Solo nombres lógicos (`agricola`, `portuario`,
  `postgresql`), nunca los nombres internos de bases o colecciones.

**Resultados reales (2026-11-30, una instancia, 7 llamadas):** las 7 fueron `healthy`
(3/3, HTTP 200).

| Medida | MongoDB agrícola | MongoDB portuario | PostgreSQL |
|---|---|---|---|
| Primera llamada (incluye DNS, TLS y autenticación) | 1,9–3,9 s | 2,7–5,6 s | 2,2–2,5 s |
| Llamadas siguientes (pool de PyMongo reutilizado) | ~100–130 ms | ~95–130 ms | ~1,8–2,1 s |

Tiempo total de cada llamada siguiente: ~1,8–2,1 s, el máximo de las tres y no su suma.
PostgreSQL domina porque el cliente abre una conexión TLS nueva al pooler en cada operación
(decisión de la Fase 2.5: sin pool en el cliente). En estas ejecuciones no apareció el error
TLS intermitente de MongoDB observado en fases anteriores, pero no se descarta que reaparezca.
En ese caso, la base afectada aparecería como `unavailable` y el estado general como
`degraded`.

**Pruebas (Fase 2.6):** 357 pruebas ordinarias aprobadas (32 nuevas para este endpoint, sin
red) y **18 pruebas de integración aprobadas en dos ejecuciones completas**: las 17 anteriores
más `test_database_status_integration.py`, que llama al endpoint con las tres bases reales.

**Peor caso de duración:** lo fijan los timeouts existentes de cada cliente. En MongoDB son
5 s de selección de servidor con hasta 2 reintentos ante errores transitorios; en PostgreSQL,
10 s de conexión. No se añadió una caché ni otro timeout global, porque un hilo en curso no
puede cancelarse.

## 9. Estado

| Elemento | Estado |
|---|---|
| Estructura de capas | Creada (Fase 1) |
| Configuración por entorno | Implementada |
| Endpoints `/` y `/api/v1/health` | Implementados |
| Conexión MongoDB portuario | Implementada en la Fase 2.1 (`database/mongo_portuario.py`, solo lectura) |
| Esquema portuario real | Documentado en [database/mongodb-portuario.md](database/mongodb-portuario.md) |
| Conexión MongoDB agrícola | Implementada en la Fase 2.3 (`database/mongo_agricola.py`, solo lectura, multicolección) |
| Esquema agrícola real y fragmentación | Documentados en [database/mongodb-agricola.md](database/mongodb-agricola.md) |
| Verificación conjunta (`GET /api/v1/database/status`) | Implementada en la Fase 2.6; 3/3 conectadas en la integración real |
| Conexión PostgreSQL | Implementada en la Fase 2.5 (`database/postgresql.py`, psycopg 3 sin ORM, TLS, transacciones `READ ONLY` por defecto) |
| Esquema PostgreSQL real y fragmentaciones | Documentados en [database/postgresql-supabase.md](database/postgresql-supabase.md) (estructura validada; tablas vacías) |
| Adaptadores / repositorios / modelos | Portuario: Fase 2.2. Agrícola: pendiente (esquema ya documentado) |
| Lógica de negocio | Pendiente |
