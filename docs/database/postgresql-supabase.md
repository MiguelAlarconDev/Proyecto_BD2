# PostgreSQL (Supabase): conexión, esquema real y fragmentación

Fase 2.5. Este documento distingue **dos tipos de evidencia**:

| Marca | Origen | Uso |
|---|---|---|
| 🟢 **SUPABASE** | Ejecución **real y de solo lectura** contra el proyecto Supabase, el 2026-11-30 | Inventario, esquema, seguridad y validación estructural |
| 🧪 **LOCAL** | Clúster PostgreSQL 18 **desechable** creado en la máquina de desarrollo, con un esquema de prueba **propio** que imita el diseño esperado. Se eliminó al terminar | Probar el SQL del inspector y el cliente con datos y con errores reales de libpq. **No es evidencia del esquema de Supabase** |

Reproducir la parte 🟢 SUPABASE:

```powershell
python -m backend.scripts.inspect_postgresql --json reporte_postgresql.json
python -m pytest backend/tests/test_postgresql_integration.py --run-integration -v
```

No se ejecutó ningún `INSERT`, `UPDATE`, `DELETE`, `CREATE`, `ALTER`, `DROP` ni `TRUNCATE`
contra Supabase. Toda la inspección corre en **una transacción `READ ONLY`**, en la que el
servidor rechaza cualquier escritura. Además, el inspector valida cada sentencia
(solo `SELECT`, `WITH`, `SHOW` o `EXPLAIN` sin `ANALYZE`). No se leyeron filas de las tablas
de negocio, solo conteos y comparaciones calculadas en el servidor. Ninguna tabla tiene
columnas de contraseña o hash.

## 1. Arquitectura

```text
FastAPI (app.state.postgresql) ──► PostgreSQLClient (psycopg 3, sin ORM)
                                     │  una conexión corta por operación, TLS
                                     ▼
                          Supavisor (Session Pooler, IPv4, :5432)
                                     ▼
                          PostgreSQL 17.12 (Supabase)
```

- **Módulo:** [`backend/app/database/postgresql.py`](../../backend/app/database/postgresql.py).
- **Dependencia:** `psycopg[binary]==3.3.9`. Antes de instalarla se verificó que existe una
  wheel binaria para Python 3.14 en Windows; trae libpq 18.0.4 y, en Windows, `tzdata`. No se
  usa ORM ni SQLAlchemy.
- **Sin pool en el cliente.** Cada operación abre y cierra su conexión. El volumen académico no
  justifica un pool, y Supabase ya agrupa conexiones en Supavisor.
- **API del cliente:**
  - `ping()` (`SELECT 1`), `fetch_all()` y `fetch_one()`: lectura parametrizada.
  - `run(operacion, read_only=...)`: forma recomendada; ejecuta una función con la conexión.
  - `connection()` y `transaction()`: bloques `with` de nivel bajo; `transaction()` es de
    lectura y escritura, para el CRUD futuro.
- **Transacciones:** las lecturas se ejecutan en `READ ONLY`. La transacción confirma al
  terminar bien, deshace ante error y la conexión se cierra siempre.
- **Timeouts:** `connect_timeout=10 s` y `SET LOCAL statement_timeout = 15 s` en cada
  transacción.
- **Consultas parametrizadas:** valores con `%s` y parámetros; identificadores con
  `psycopg.sql.Identifier`. Nunca se concatena texto externo.
- **Compatibilidad con los dos modos del pooler:** `prepare_threshold=None` desactiva las
  sentencias preparadas, que el modo transacción de Supavisor no admite.
- **FastAPI:** `create_app()` registra `app.state.postgresql`. Crear el cliente no conecta y
  no hay nada que cerrar en el `lifespan`. `/api/v1/health` no consulta PostgreSQL.

### 1.1 Seguridad del cliente

| Garantía | Implementación |
|---|---|
| TLS obligatorio | `sslmode=require` por defecto; se respeta `verify-ca`/`verify-full`; `disable`/`allow`/`prefer` se rechazan **antes** de conectar |
| Sin red al importar | Probado en un subproceso que reemplaza `psycopg.connect` por una función que falla |
| Errores seguros | `PostgreSQLConfigError`, `AuthError`, `ConnectionError`, `PermissionError` y la base `PostgreSQLError`, con mensajes fijos y SQLSTATE |
| Sanitización | Logs sin URI, usuario, contraseña (cruda y URL-codificada), host ni referencia del proyecto |
| Sin cadena de excepciones | `run()`, `fetch_*` y `ping()` relanzan el error seguro con `__cause__` y `__context__` en `None` |
| Autenticación sin SQLSTATE | Al conectar, psycopg no entrega SQLSTATE y libpq usa el idioma del servidor. Se reconocen mensajes en inglés, en español (incluso mal decodificados en Windows) y `Tenant or user not found` de Supavisor |
| URIs mal formadas (auditoría de cierre) | `describe_uri()` nunca lanza excepciones. Antes, una URI sin `@` hacía que `urlsplit` interpretara la contraseña como puerto y lanzara un `ValueError` **con la contraseña en el mensaje**. Ahora toda URI que no se puede analizar da `PostgreSQLConfigError`, sin valores y sin intentar conectar. La sanitización extrae usuario, contraseña y host sin `urlsplit`, incluso en formato `clave=valor` o con `@` sin codificar. Una opción inválida rechazada por libpq al conectar también da `PostgreSQLConfigError` |
| Clasificación de `OperationalError` | Solo se considera fallo de conexión si no hay SQLSTATE o si es de la clase `08`. Los errores del servidor como `40001` (serialización) o `40P01` (interbloqueo) conservan su SQLSTATE |

**Alcance de `sslmode=require`.** `require` **cifra** la conexión, pero **no verifica la
identidad del servidor**: no comprueba que el certificado esté firmado por una autoridad de
confianza ni que corresponda al host. Protege contra quien solo escucha el tráfico, no contra
un intermediario activo que suplante al servidor. Para verificar la identidad hay que usar
`sslmode=verify-full`, con el certificado raíz de Supabase en `sslrootcert`; el cliente ya lo
respeta si la URI lo indica. Se mantiene `require` por simplicidad académica, y `verify-full`
queda como mejora pendiente (Fase 03).

## 2. Conexión remota

| Paso | Resultado |
|---|---|
| URI inicial | Conexión **directa** `db.<ref>.supabase.co:5432`, con referencia de proyecto **distinta** a la anterior |
| DNS del host directo | Solo registro **IPv6** |
| Conectividad IPv6 local | **No funcional**: TCP sobre IPv6 agota el tiempo incluso con Google y Cloudflare |
| Diagnóstico | Bloqueo por **IPv6 de la red local**. No era un problema de credenciales ni de TLS. Se solicitó la URI del Session Pooler |
| URI actual | **Session Pooler** `*.pooler.supabase.com:5432`, usuario con formato `postgres.<ref>`, DNS **IPv4** |
| Conexión 🟢 | ✅ `SELECT 1` correcto; TLS en la conexión del cliente (`ssl_in_use = true`) |

La URI actual no incluye `sslmode`, así que el cliente impone `require`. En el servidor,
`pg_stat_ssl` muestra `ssl = false` para el backend. Eso describe el tramo interno
**Supavisor → PostgreSQL** dentro de Supabase, no la conexión desde el backend, que sí usa TLS.

## 3. Datos del servidor 🟢

| Elemento | Valor |
|---|---|
| Versión | PostgreSQL **17.12** (aarch64) |
| Base de datos | `postgres` |
| Zona horaria por defecto | `UTC` |
| Esquemas | `auth`, `extensions`, `graphql`, `graphql_public`, `pgbouncer`, `public`, `realtime`, `storage`, `vault` |
| Rol de la URI | Rol administrativo del proyecto. No es superusuario, pero tiene **`BYPASSRLS`**, `CREATEROLE`, `CREATEDB` y `REPLICATION`, y es **dueño de las 17 relaciones** de `public` |
| Miembro de | `agroport_app`, `agroport_lectura`, `anon`, `authenticated`, `authenticator`, `service_role`, `supabase_privileged_role`, `pg_read_all_data`, `pg_monitor`, entre otros |

## 4. Inventario real 🟢

Coincide **exactamente** con lo reportado: **16 tablas** (incluidas las tablas padre y las
particiones) y **1 vista**.

| Relación | Tipo | Padre | Registros |
|---|---|---|---:|
| `usuarios` | tabla | — | 0 |
| `productos_agricolas` | tabla (original de la fragmentación vertical) | — | 0 |
| `productos_basico` | tabla (fragmento vertical) | — | 0 |
| `productos_detalle` | tabla (fragmento vertical) | — | 0 |
| `productos_completo` | **vista** de reconstrucción | — | 0 |
| `planes_exportacion` | tabla | — | 0 |
| `evaluaciones_portuarias` | tabla | — | 0 |
| `simulaciones` | tabla | — | 0 |
| `recomendaciones` | tabla | — | 0 |
| `historial_planes` | tabla **particionada** (RANGE) | — | 0 |
| `historial_planes_2026_q4` | partición | `historial_planes` | 0 |
| `historial_planes_2027_q1` | partición | `historial_planes` | 0 |
| `historial_planes_default` | partición DEFAULT | `historial_planes` | 0 |
| `planes_log` | tabla **particionada** (LIST) | — | 0 |
| `planes_log_activos` | partición | `planes_log` | 0 |
| `planes_log_cerrados` | partición | `planes_log` | 0 |
| `planes_log_otros` | partición DEFAULT | `planes_log` | 0 |

**Las 16 tablas y la vista están vacías** (0 registros en las 17 relaciones). Los conteos son
reales: el rol omite RLS, así que las políticas no los filtran.

> **Cómo contar sin duplicar:**
> - `count(*)` sobre una tabla padre **incluye** sus particiones. El total lógico es el del
>   padre, o la suma de sus particiones, nunca ambos.
> - `productos_basico` y `productos_detalle` son **copias verticales** de
>   `productos_agricolas`, y `productos_completo` es una vista sobre ellas.
> - Total de entidades = tablas no particionadas + padres. Se excluyen particiones,
>   fragmentos verticales y la vista.

## 5. Diccionario de datos 🟢

Columnas reales (NN = `NOT NULL`). Las particiones heredan las columnas de su padre.

| Tabla | Columnas |
|---|---|
| `usuarios` | `id uuid NN = gen_random_uuid()`, `nombre varchar(150) NN`, `email varchar(254) NN`, `rol varchar(30) NN`, `activo boolean NN = true`, `created_at timestamptz NN = now()`, `updated_at timestamptz NN = now()` |
| `productos_agricolas` | `id uuid NN = gen_random_uuid()`, `nombre varchar(100) NN`, `nombre_cientifico varchar(150)`, `unidad_medida varchar(20) NN`, `requiere_refrigeracion boolean`, `descripcion text`, `activo boolean NN = true`, `created_at timestamptz NN = now()` |
| `planes_exportacion` | `id uuid NN`, `usuario_id uuid NN`, `producto_id uuid NN`, `mongo_lugar_id varchar(100) NN`, `nombre varchar(150) NN`, `cantidad_kg numeric(14,3) NN`, `pais_destino varchar(100) NN`, `fecha_exportacion date NN`, `estado varchar(30) NN`, `observaciones text`, `origen_snapshot jsonb NN`, `created_at`, `updated_at` |
| `evaluaciones_portuarias` | `id uuid NN`, `plan_id uuid NN`, `mongo_terminal_id varchar(100) NN`, `codigo_puerto varchar(30)`, `nombre_terminal varchar(200) NN`, `fecha_corte date NN`, `distancia_km numeric(10,3)`, `admite_contenedores`, `uso_publico`, `ambito_maritimo` (boolean), `es_candidato boolean NN`, `puntaje numeric(5,2) NN`, `criterios_evaluados jsonb NN`, `terminal_snapshot jsonb NN`, `created_at` |
| `simulaciones` | `id uuid NN`, `plan_id uuid NN`, `nombre varchar(150) NN`, `distancia_km`, `cantidad_kg numeric(14,3) NN`, `costo_por_km`, `costo_estimado`, `velocidad_promedio_kmh`, `tiempo_estimado_horas`, `moneda char(3) NN`, `parametros jsonb NN`, `created_at` |
| `recomendaciones` | `id uuid NN`, `evaluacion_id uuid NN`, `posicion integer NN`, `justificacion text NN`, `nivel_compatibilidad varchar(20) NN`, `version_algoritmo varchar(20) NN`, `seleccionada boolean NN = false`, `created_at` |
| `historial_planes` | `id uuid NN`, `plan_id uuid NN`, `usuario_id uuid NN`, `accion varchar(50) NN`, `estado_anterior varchar(30)`, `estado_nuevo varchar(30)`, `detalle text`, `created_at timestamptz NN = now()` |
| `planes_log` | `id uuid NN = gen_random_uuid()`, `plan_id uuid NN`, `estado varchar(30) NN`, `detalle text` |

Las columnas `mongo_lugar_id`, `mongo_terminal_id`, `origen_snapshot` y `terminal_snapshot`
son el **punto de integración con MongoDB**. PostgreSQL guarda una referencia y una
instantánea del documento agrícola o portuario usado en cada plan o evaluación.

**Índices 🟢:** 31. Son las claves primarias y únicas, más índices sobre las FK (`plan_id`,
`usuario_id`, `producto_id`) y sobre `planes_exportacion.estado`. Los índices de
`historial_planes` se replican en cada partición.

**Triggers 🟢:** 2, `trg_usuarios_updated_at` y `trg_planes_updated_at`. Ambos son
`BEFORE UPDATE … EXECUTE FUNCTION set_updated_at()`.

## 6. Relaciones y restricciones 🟢

```text
usuarios ◄── planes_exportacion ──► productos_agricolas
   ▲               ▲   ▲   ▲
   │               │   │   └── simulaciones          (ON DELETE CASCADE)
   │               │   └────── evaluaciones_portuarias (ON DELETE CASCADE) ◄── recomendaciones (CASCADE)
   └── historial_planes ┘                              (plan_id CASCADE; usuario_id sin acción)
planes_log  ─ ─ (plan_id SIN clave foránea) ─ ─►  planes_exportacion
productos_basico ◄── productos_detalle (id, ON DELETE CASCADE)
```

| Tipo | Detalle |
|---|---|
| PRIMARY KEY | En las 16 tablas. Las tablas particionadas incluyen la clave de partición: `historial_planes (id, created_at)` y `planes_log (id, estado)` |
| UNIQUE | `usuarios(email)`, `productos_agricolas(nombre)` |
| FOREIGN KEY | 8: las del diagrama (las particiones de `historial_planes` heredan las 2 del padre) |
| CHECK | **Ninguna** en todo el esquema `public` |

## 7. Fragmentación horizontal por rango — `historial_planes` 🟢

| Comprobación | Resultado |
|---|---|
| Clave de partición | `RANGE (created_at)`, columna `timestamp with time zone` |
| Clave primaria | `(id, created_at)` ✅, la esperada |
| Particiones | Las 3 esperadas; ninguna falta ni sobra |
| `historial_planes_2026_q4` | `FROM ('2026-10-01 00:00:00+00') TO ('2027-01-01 00:00:00+00')` ✅ |
| `historial_planes_2027_q1` | `FROM ('2027-01-01 00:00:00+00') TO ('2027-04-01 00:00:00+00')` ✅ |
| `historial_planes_default` | `DEFAULT` ✅ |
| Zona horaria | Los límites son **instantes absolutos en UTC** (`+00`). El servidor usa UTC por defecto y la inspección fija `SET LOCAL TIME ZONE 'UTC'` para mostrarlos sin ambigüedad. Un registro creado el 2026-09-30 a las 20:00 hora de Perú (UTC−5) es el 2026-10-01 01:00 UTC, así que va a **2026_q4** |
| Registros | 0 en el padre y 0 en cada partición |
| Exclusividad, disyunción, completitud y reconstrucción | ✅ se cumplen, pero **de forma trivial (0 filas)** |
| Partition pruning (`EXPLAIN`) | ✅ Para noviembre de 2026 el plan **solo lee `historial_planes_2026_q4`** |

**Estado: `ESTRUCTURA_CORRECTA_SIN_DATOS`.** La estructura existe y es correcta, pero la
**demostración con registros queda pendiente**. No se insertaron datos de prueba en Supabase.

🧪 **LOCAL:** con el mismo diseño y 4 registros (2026-11, 2027-02 y 2025-01, este último en
DEFAULT), el inspector dio `VALIDADA_CON_DATOS`: 2 + 1 + 1 = 4, sin filas fuera de límites, sin
solapamientos, reconstrucción equivalente y poda correcta.

## 8. Fragmentación horizontal por lista — `planes_log` 🟢

| Comprobación | Resultado |
|---|---|
| Clave de partición | `LIST (estado)`, `varchar(30)`; clave primaria `(id, estado)` |
| `planes_log_activos` | `IN ('BORRADOR', 'EN_PROCESO')` ✅ |
| `planes_log_cerrados` | `IN ('COMPLETADO', 'CANCELADO')` ✅ |
| `planes_log_otros` | `DEFAULT` ✅ (demás estados) |
| Registros | 0 en todas |
| Exclusividad, disyunción, completitud y reconstrucción | ✅ triviales (0 filas) |
| Partition pruning | ✅ `estado = 'BORRADOR'` **solo lee `planes_log_activos`** |
| FK `plan_id → planes_exportacion` | ❌ **No existe**. No se creó, como se indicó |

**Estado: `ESTRUCTURA_CORRECTA_SIN_DATOS`.** La demostración con registros queda pendiente.

## 9. Fragmentación vertical — `productos_agricolas` 🟢

| Comprobación | Resultado |
|---|---|
| Columnas de `productos_basico` | `id, nombre, unidad_medida, requiere_refrigeracion, activo, created_at` ✅ |
| Columnas de `productos_detalle` | `id, nombre_cientifico, descripcion` ✅ |
| Cobertura | Las 8 columnas de la original están en algún fragmento; `id` se repite en ambos |
| Claves primarias | `id` en la original y en ambos fragmentos ✅ |
| Clave foránea compartida | `productos_detalle(id) → productos_basico(id) ON DELETE CASCADE` ✅. **Ningún** fragmento referencia a `productos_agricolas` |
| Correspondencia de ids, faltantes, sobrantes y huérfanos | 0 en las 6 comparaciones (trivial: 0 filas) |
| Reconstrucción por JOIN frente a la original | Equivalente (trivial) |
| Vista `productos_completo` frente a la original | Equivalente (trivial). La vista usa **`LEFT JOIN`**: un producto sin detalle aparece con detalle nulo |
| Mecanismos de sincronización | ❌ **Ninguno**: no hay triggers en las tres tablas |

**Restricciones no preservadas en los fragmentos (`CREATE TABLE AS SELECT`):**

| Fragmento | Columna | Original | Fragmento |
|---|---|---|---|
| `productos_basico` | `id` | `DEFAULT gen_random_uuid()` | sin valor predeterminado |
| `productos_basico` | `nombre` | `NOT NULL` + **`UNIQUE`** | nulable, sin `UNIQUE` |
| `productos_basico` | `unidad_medida` | `NOT NULL` | nulable |
| `productos_basico` | `activo` | `NOT NULL DEFAULT true` | nulable, sin valor predeterminado |
| `productos_basico` | `created_at` | `NOT NULL DEFAULT now()` | nulable, sin valor predeterminado |
| `productos_detalle` | `id` | `DEFAULT gen_random_uuid()` | sin valor predeterminado |

**Estado: `ESTRUCTURA_CORRECTA_SIN_DATOS`**, con las pérdidas de restricciones anteriores.

🧪 **LOCAL:** con 3 productos copiados por CTAS y un `UPDATE` **posterior** a la original, el
inspector dio **`FALLA`**: reconstrucción con 1 faltante y 1 sobrante, y la vista tampoco era
equivalente. Esto demuestra el problema de consistencia que se describe a continuación.

### 9.1 Problema de consistencia y alternativas (no implementadas)

`CREATE TABLE AS SELECT` crea una **copia instantánea**. Si después cambia
`productos_agricolas` (alta, baja o modificación), los fragmentos quedan desactualizados sin
aviso, y además se pierden `NOT NULL`, `DEFAULT` y `UNIQUE`. **La fragmentación vertical
requiere garantizar la consistencia** entre la original y sus fragmentos.

**Restricción que condiciona la solución.** `planes_exportacion.producto_id` tiene una clave
foránea hacia **`productos_agricolas(id)`** (§6). Escribir **solo** en los fragmentos y
retirar o vaciar `productos_agricolas` **rompería esa relación**: los planes apuntarían a
productos que no existen en la tabla referenciada, o habría que redirigir la FK hacia
`productos_basico`, lo que cambiaría el modelo.

**Alternativa a evaluar en la siguiente fase:** conservar `productos_agricolas` como **fuente
de verdad** y sincronizar los fragmentos con **triggers transaccionales**.

1. Un trigger `AFTER INSERT OR UPDATE OR DELETE … FOR EACH ROW` sobre `productos_agricolas`
   replica cada cambio en `productos_basico` y `productos_detalle`. Como se ejecuta **dentro
   de la misma transacción**, si falla la réplica se deshace también el cambio en la original:
   no puede quedar una mitad aplicada.
2. Restaurar en los fragmentos las restricciones perdidas (`NOT NULL`, `DEFAULT` y
   `UNIQUE (nombre)`) y añadir una FK de cada fragmento hacia `productos_agricolas(id)
   ON DELETE CASCADE`.
3. Revocar la escritura directa en los fragmentos para que solo cambien a través del trigger.
4. Mantener `productos_completo` como vista de reconstrucción, con `security_invoker = true`
   (§10), y validar la equivalencia con `inspect_postgresql`, que debe dar `VALIDADA_CON_DATOS`.

Ventaja: no rompe la FK existente ni el código que usa `productos_agricolas`. Costo: los datos
se almacenan dos veces, que es inherente a una fragmentación vertical materializada, y la
lógica queda en el trigger. **No se implementó ninguna modificación SQL en esta fase.**

## 10. Seguridad 🟢

### 10.1 RLS y políticas

- **RLS habilitado en las 16 tablas**, sin `FORCE`. El dueño (el rol de la URI) y `service_role`
  la omiten.
- **49 políticas:**

| Rol | Políticas | Efecto |
|---|---|---|
| `agroport_lectura` | 16 × `SELECT USING (true)` | Lee **todas** las tablas, incluida `usuarios` |
| `agroport_app` | 16 × `ALL USING (true) WITH CHECK (true)` | Acceso total a todas las filas, pero sujeto a RLS (no la omite) |
| `authenticated` | 14 políticas por propiedad (`usuario_id = auth.uid()` o vía `planes_exportacion`) | Cada usuario solo ve y modifica lo suyo |
| `anon`, `authenticated` | 3 × `SELECT USING (true)` en `productos_*` | Catálogo de productos público |

### 10.2 Roles y privilegios efectivos

| Rol | Existe | Login | Omite RLS | Privilegios efectivos en `public` |
|---|---|---|---|---|
| `agroport_app` | ✅ | sí | no | `SELECT/INSERT/UPDATE/DELETE` en las 17 relaciones |
| `agroport_lectura` | ✅ | sí | no | `SELECT` en las 17 |
| `anon` | ✅ | no | no | `SELECT` en `productos_agricolas`, `productos_basico` y `productos_detalle` |
| `authenticated` | ✅ | no | no | `SELECT/INSERT/UPDATE/DELETE/**TRUNCATE**` en las 17 (permisos por defecto de Supabase) |
| `service_role` | ✅ | no | **sí** | Todos |
| Rol de la URI | ✅ | sí | **sí** | Todos, y es dueño |

### 10.3 Hallazgos

| # | Hallazgo | Riesgo |
|---|---|---|
| S1 | **Autoescalada de rol en `usuarios`.** `authenticated` tiene `UPDATE` sobre todas las columnas, incluida `rol`. La política `usuarios_actualizar` solo exige `id = auth.uid()` en `USING` y en `WITH CHECK`, no hay `CHECK` sobre `rol`, y el trigger solo actualiza `updated_at`. Un usuario podría cambiar **su propio `rol`**, por ejemplo vía la API REST de Supabase. Es un análisis estructural: **no se intentó explotarlo** | **Alto** |
| S2 | **`TRUNCATE` para `authenticated`** en las 17 tablas. RLS **no se aplica** a `TRUNCATE`. La API REST no expone `TRUNCATE`, pero el privilegio sobra | Medio |
| S3 | **La vista `productos_completo` se ejecuta como su dueño**, sin `security_invoker`, y el dueño omite RLS. Quien tenga `SELECT` sobre la vista (`authenticated`, `agroport_*`) lee las tablas base **sin RLS**. Hoy el impacto es nulo, porque las tablas base ya permiten `SELECT` a todos, pero cualquier política más estricta futura quedaría eludida por la vista | Medio |
| S4 | **El backend usa el rol administrativo** (omite RLS, crea roles y es dueño de todo) | Alto |
| S5 | `agroport_lectura` lee **`usuarios`** completo (nombres y correos) | Bajo-medio |
| S6 | `usuarios.id` **no tiene FK** a `auth.users`, aunque las políticas comparan `id = auth.uid()`. La correspondencia depende de que la aplicación inserte el mismo UUID | Medio (integridad) |

### 10.4 Recomendaciones (pendientes para la Fase 03; no aplicadas)

**Los problemas de permisos y seguridad (S1–S6) quedan pendientes para la Fase 03.** En esta
fase no se modificó ningún rol, permiso, política ni objeto SQL.

1. **Usuario dedicado para el backend** con privilegios mínimos: conectar como
   **`agroport_app`** (ya existe, tiene login y no omite RLS) a través del pooler, con usuario
   `agroport_app.<ref>`. Si el backend solo necesita las tablas propias del sistema, retirar
   `DELETE` y el acceso a `usuarios` donde no haga falta. Para la inspección, usar
   `agroport_lectura`. Reservar el rol administrativo para migraciones.
2. **S1:** retirar a `authenticated` el `UPDATE` sobre la columna `rol`, o agregar a la política
   `WITH CHECK (id = auth.uid() AND rol = (SELECT rol FROM usuarios WHERE id = auth.uid()))`,
   además de un `CHECK (rol IN (...))`.
3. **S2:** `REVOKE TRUNCATE ON ALL TABLES IN SCHEMA public FROM authenticated, anon`.
4. **S3:** `ALTER VIEW productos_completo SET (security_invoker = true)`.
5. **S6:** `FOREIGN KEY (id) REFERENCES auth.users(id)`, si `usuarios` representa a usuarios
   de Supabase Auth.

## 11. Consultas de reconstrucción (evidencia para el informe)

Reconstrucción por rango (`UNION ALL`) y equivalencia con el padre, conservando multiplicidades:

```sql
-- Conteo por partición
SELECT 'q4' AS p, count(*) FROM ONLY historial_planes_2026_q4
UNION ALL SELECT 'q1', count(*) FROM ONLY historial_planes_2027_q1
UNION ALL SELECT 'default', count(*) FROM ONLY historial_planes_default;

-- Reconstrucción
SELECT * FROM ONLY historial_planes_2026_q4
UNION ALL SELECT * FROM ONLY historial_planes_2027_q1
UNION ALL SELECT * FROM ONLY historial_planes_default;

-- Equivalencia (debe dar 0 en ambos sentidos)
SELECT count(*) FROM (
  SELECT ROW(t.*)::text FROM historial_planes t
  EXCEPT ALL
  SELECT ROW(u.*)::text FROM (
    SELECT * FROM ONLY historial_planes_2026_q4
    UNION ALL SELECT * FROM ONLY historial_planes_2027_q1
    UNION ALL SELECT * FROM ONLY historial_planes_default) u
) d;

-- Exclusividad: filas fuera de los límites de su partición (debe ser 0)
SELECT count(*) FROM ONLY historial_planes_2026_q4
WHERE (created_at >= '2026-10-01 00:00:00+00' AND created_at < '2027-01-01 00:00:00+00') IS NOT TRUE;

-- Poda de particiones
EXPLAIN (COSTS OFF)
SELECT * FROM historial_planes WHERE created_at >= '2026-11-01' AND created_at < '2026-12-01';
-- 🟢 Index Scan using historial_planes_2026_q4_pkey on historial_planes_2026_q4 ...
```

Reconstrucción por lista:

```sql
SELECT * FROM ONLY planes_log_activos
UNION ALL SELECT * FROM ONLY planes_log_cerrados
UNION ALL SELECT * FROM ONLY planes_log_otros;

EXPLAIN (COSTS OFF) SELECT * FROM planes_log WHERE estado = 'BORRADOR';
-- 🟢 Bitmap Heap Scan on planes_log_activos ...
```

Reconstrucción vertical (`JOIN`) y comparación con la original:

```sql
SELECT b.id, b.nombre, d.nombre_cientifico, b.unidad_medida, b.requiere_refrigeracion,
       d.descripcion, b.activo, b.created_at
FROM productos_basico b JOIN productos_detalle d USING (id);

-- Huérfanos (deben ser 0)
SELECT count(*) FROM productos_detalle d
WHERE NOT EXISTS (SELECT 1 FROM productos_basico b WHERE b.id = d.id);

-- Equivalencia con la original (0 en ambos sentidos)
SELECT count(*) FROM (
  SELECT ROW(o.id, o.nombre, o.nombre_cientifico, o.unidad_medida, o.requiere_refrigeracion,
             o.descripcion, o.activo, o.created_at)::text FROM productos_agricolas o
  EXCEPT ALL
  SELECT ROW(b.id, b.nombre, d.nombre_cientifico, b.unidad_medida, b.requiere_refrigeracion,
             d.descripcion, b.activo, b.created_at)::text
  FROM productos_basico b JOIN productos_detalle d USING (id)
) x;
```

El inspector obtiene la condición de cada partición de `pg_get_partition_constraintdef()`, así
que no depende de límites escritos a mano. La disyunción se comprueba evaluando cada fila de
cada partición contra la condición de **todas** las demás.

## 12. Problemas detectados

| # | Problema | Estado |
|---|---|---|
| P1 | Conexión directa solo IPv6 y red local sin IPv6 | Resuelto usando el Session Pooler (IPv4) |
| P2 | Todas las tablas vacías: las fragmentaciones solo se validan **estructuralmente** | Pendiente: cargar datos en la siguiente fase |
| P3 | Fragmentos verticales por CTAS: sin sincronización y con restricciones perdidas | Propuesta en §9.1 |
| P4 | `planes_log.plan_id` sin FK a `planes_exportacion` | Pendiente (no se creó) |
| P5 | Ninguna restricción `CHECK` (`rol`, `estado`, montos ≥ 0, `moneda`) | Recomendado |
| S1–S6 | Hallazgos de seguridad (§10.3) | Recomendaciones en §10.4 |

## 13. Recomendaciones para la siguiente fase

1. Conectar el backend como **`agroport_app`** (§10.4) en lugar del rol administrativo.
2. Corregir **S1** antes de exponer cualquier operación de usuarios.
3. Cargar un **conjunto mínimo de datos de prueba**, acordado con el administrador, para
   demostrar las fragmentaciones con registros. Por ejemplo, filas de `historial_planes` en
   2026-Q4, 2027-Q1 y fuera de rango, y filas de `planes_log` en cada estado. Después, repetir
   `inspect_postgresql`.
4. Evaluar y, si se aprueba, aplicar la alternativa de §9.1: `productos_agricolas` como fuente
   de verdad y triggers transaccionales.
5. Implementar el CRUD con `PostgreSQLClient.run(..., read_only=False)`, con consultas
   parametrizadas y transacciones.

## 14. Estado al cierre de la Fase 2.5

| Afirmación | Evidencia |
|---|---|
| Conexión real mediante el **Session Pooler** (IPv4) y TLS | 🟢 SUPABASE: 8/8 pruebas de integración |
| **Las 16 tablas y la vista están vacías** | 🟢 SUPABASE: conteos exactos, no filtrados por RLS |
| Fragmentaciones horizontales (rango y lista) **verificadas estructuralmente**: particiones, límites, claves primarias y poda | 🟢 SUPABASE |
| **Demostración remota con registros: pendiente** | 🟢 Las tablas están vacías; no se insertaron datos |
| Validación con registros del método de inspección (rango con datos; vertical desincronizada detectada) | 🧪 LOCAL, clúster desechable ya eliminado |
| La fragmentación vertical **requiere garantizar consistencia** | 🟢 Estructura y restricciones perdidas; 🧪 desincronización demostrada |
| Escribir solo en los fragmentos **rompería** la FK `planes_exportacion.producto_id → productos_agricolas` | 🟢 Clave foránea observada (§6) |
| Se evaluará conservar `productos_agricolas` como fuente de verdad, con triggers transaccionales | §9.1 (sin implementar) |
| Problemas de permisos y seguridad **pendientes para la Fase 03** | §10.3 y §10.4 |
| Ninguna escritura ni modificación SQL en Supabase | Transacciones `READ ONLY` y guardia del inspector |
