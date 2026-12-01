# MongoDB Atlas portuario: esquema real e inspección

> **Fuente de verdad:** la colección desplegada en MongoDB Atlas, inspeccionada en
> modo de solo lectura el **2026-11-25** con `backend/scripts/inspect_mongo_portuario.py`.
> Se analizaron **todos** los documentos. No se usó el CSV original como referencia.
>
> Convención de este documento:
> - ✅ **Hallazgo comprobado:** dato observado en la colección real.
> - 💡 **Propuesta:** recomendación técnica, todavía no implementada.

## 1. Identificación

| Elemento | Valor |
|---|---|
| Clúster | `proyecto-db2.coqwhao.mongodb.net` (réplica de 3 nodos) |
| Base de datos | `sample_mflix` |
| Colección | `infraestructura_portuaria` |
| Usuario de la aplicación | `<usuario_portuario>`, rol `readAnyDatabase` (sin privilegios de escritura) |
| Documentos | **661** (`count_documents`) |
| Variables de entorno | `MONGODB_PORTUARIO_URI`, `MONGODB_PORTUARIO_DATABASE`, `MONGODB_PORTUARIO_COLLECTION` |

✅ La base `sample_mflix` es la base de ejemplo de Atlas. La colección del proyecto
convive con colecciones de ejemplo ajenas a AgroPort Ica, que no se consultaron.

Para repetir la inspección:

```powershell
python -m backend.scripts.inspect_mongo_portuario --samples 5
python -m backend.scripts.inspect_mongo_portuario --json reporte.json   # solo resumen
```

## 2. Estructura general ✅

- **Documentos planos:** 28 campos de primer nivel, sin subdocumentos ni arreglos.
- **Todos los documentos tienen los 28 campos.** Ningún campo está ausente; los
  datos faltantes se representan con `null` o con textos como "Información no disponible".
- **Tipos consistentes:** cada campo tiene un único tipo BSON, aparte de `null`.
  Los tipos se verificaron en el servidor con `$type`.
- **Instantáneas por periodo:** la colección **no** tiene un documento por terminal,
  sino **un documento por terminal y fecha de corte** (`FECHA_CORTE`).

| `FECHA_CORTE` | Documentos | Rango de `ID_TERMINAL` |
|---|---:|---|
| `20221231` | 108 | 1–108 |
| `20231231` | 97 | 109–205 |
| `20241231` | 151 | 206–356 |
| `20251231` | 151 | 357–507 |
| `20260630` | 154 | 508–661 |

Años disponibles: **2022, 2023, 2024, 2025 y 2026** (este último con corte a junio).

## 3. Diccionario de datos ✅

"Oblig." indica si el campo es obligatorio de facto: presente en todos los
documentos, sin `null` y sin cadenas vacías.

| # | Campo | Tipo BSON | Oblig. | Nulos | Distintos | Descripción observada / ejemplo |
|---|---|---|:-:|--:|--:|---|
| 1 | `_id` | objectId | sí | 0 | 661 | Identificador interno de MongoDB |
| 2 | `ID_TERMINAL` | int | sí | 0 | 661 | Correlativo 1–661 por **fila**; no identifica al terminal entre periodos |
| 3 | `ID_DEPARTAMENTO` | string | sí | 0 | 16 | Ubigeo de departamento con 2 dígitos (`"11"` = Ica); `"99"` en 3 casos |
| 4 | `ID_PROVINCIA` | string | sí | 0 | 34 | Ubigeo de 4 dígitos (`"1101"`); `"-"` en 2 casos |
| 5 | `ID_DISTRITO` | string | sí | 0 | 59 | Ubigeo de 6 dígitos (`"110101"`); `"-"` en 2 casos |
| 6 | `LOCALIDAD` | string | sí | 0 | 72 | Localidad (`"Pisco"`, `"Paracas"`) |
| 7 | `NOMBRE_TERMINAL` | string | sí | 0 | 267 | Nombre del terminal; en 2022 suele estar en MAYÚSCULAS |
| 8 | `LABEL_TERMINAL` | string | sí | 0 | 273 | Nombre con prefijo de tipo (`"TP …"`, `"Embarcadero …"`) |
| 9 | `AMBITO` | string | sí | 0 | 4 | `Fluvial` 327, `Marítimo` 317, `Lacustre` 15, `Maritimo` 2 |
| 10 | `TIPO_TERMINAL` | string | sí | 0 | 14 | `Embarcadero`, `Terminal Portuario (Multiboyas)`, `Terminal Portuario (Muelle)`, … |
| 11 | `CODIGO_PUERTO` | string | sí | 0 | 163 | Código del terminal (`"111PCO1"`); formato `DDA` + siglas + correlativo |
| 12 | `ALCANCE` | string | no | 1 | 2 | `Regional` 386, `Nacional` 274 |
| 13 | `USO` | string | sí | 0 | 3 | `Privado` 346, `Público` 300, `Publico` 15 |
| 14 | `TRAFICO` | string | sí | 0 | 81 | Lista de tipos de carga **separada por comas** dentro de un solo texto |
| 15 | `ACTIVIDAD` | string | sí | 0 | 6 | `Especializado` 356, `Multipropósito` 296, marcadores de "sin dato" 7 |
| 16 | `SUBACTIVIDAD` | string | sí | 0 | 5 | `Comercial` 508, `Minero` 25, `Minero-Industrial` 5, "sin dato" 123 |
| 17 | `ESTADO` | string | sí | 0 | 7 | `Operativo` 498 y variantes `Operativo (…)` |
| 18 | `ESTADO_CONSERVACION` | string | sí | 0 | 5 | `Bueno` 161, `Regular` 114, `Malo` 16, `En proyecto` 2, "sin dato" 368 |
| 19 | `TITULARIDAD` | string | sí | 0 | 3 | `Privado` 377, `Público` 244, `Público (Concesionado)` 40 |
| 20 | `ADMINISTRADOR` | string | sí | 0 | 125 | Entidad administradora (empresa, municipalidad, gobierno regional) |
| 21 | `ES_CONCES` | string | sí | 0 | 3 | `"-1"` 375, `"0"` 246, `"1"` 40 (número guardado como texto) |
| 22 | `TR_CABOTAJE` | string | no | 507 | 3 | `No`, `Si`, "Información no disponible" (solo en 2026) |
| 23 | `INFRA_BASICA` | string | no | 507 | 3 | `Si`, `No`, "Información no disponible" (solo en 2026) |
| 24 | `AUTORIZADO` | string | no | 507 | 5 | `Si`, `SI`, `No`, `Realiza actividad`, "Información no disponible" (solo en 2026) |
| 25 | `SPN` | string | no | 507 | 9 | `Si`, `No`, `No (en proceso de adecuación)`, … (solo en 2026) |
| 26 | `LATITUD` | double | sí | 0 | 282 | Grados decimales WGS84, de −18.474 a −0.095 |
| 27 | `LONGITUD` | double | sí | 0 | 290 | Grados decimales WGS84, de −81.325 a −69.173 |
| 28 | `FECHA_CORTE` | string | sí | 0 | 5 | Fecha de corte en formato `AAAAMMDD` como **texto** |

## 4. Documentos representativos ✅

Son documentos reales, uno por periodo. El dataset es público y no contiene datos personales.

```json
{ "ID_TERMINAL": 1, "ID_DEPARTAMENTO": "02", "ID_PROVINCIA": "0211", "ID_DISTRITO": "021101",
  "LOCALIDAD": "Huarmey", "NOMBRE_TERMINAL": "Punta Lobitos - Antamina",
  "LABEL_TERMINAL": "TP Punta Lobitos - Antamina", "AMBITO": "Marítimo",
  "TIPO_TERMINAL": "Terminal Portuario (Muelle)", "CODIGO_PUERTO": "021HUY1",
  "ALCANCE": "Regional", "USO": "Privado", "TRAFICO": "Minerales", "ACTIVIDAD": "Especializado",
  "SUBACTIVIDAD": "Minero", "ESTADO": "Operativo", "ESTADO_CONSERVACION": "Información no disponible",
  "TITULARIDAD": "Privado", "ADMINISTRADOR": "CIA. MINERA ANTAMINA S.A.", "ES_CONCES": "-1",
  "TR_CABOTAJE": null, "INFRA_BASICA": null, "AUTORIZADO": null, "SPN": null,
  "LATITUD": -10.099826, "LONGITUD": -78.180808, "FECHA_CORTE": "20221231" }
```

```json
{ "ID_TERMINAL": 116, "ID_DEPARTAMENTO": "16", "LOCALIDAD": "Nueva Angusilla",
  "NOMBRE_TERMINAL": "Nueva Angusilla", "AMBITO": "Fluvial", "TIPO_TERMINAL": "Embarcadero",
  "CODIGO_PUERTO": "162NAG1", "USO": "Público", "TRAFICO": "General", "ESTADO": "Operativo",
  "TITULARIDAD": "Público", "ES_CONCES": "0", "SPN": null,
  "LATITUD": -0.8984, "LONGITUD": -74.310492, "FECHA_CORTE": "20231231" }
```

```json
{ "ID_TERMINAL": 220, "ID_DEPARTAMENTO": "13", "LOCALIDAD": "Salaverry",
  "NOMBRE_TERMINAL": "Multipropósito de Salaverry", "AMBITO": "Marítimo",
  "TIPO_TERMINAL": "Terminal Portuario (Muelle)", "CODIGO_PUERTO": "131SVY1", "ALCANCE": "Nacional",
  "USO": "Público", "TRAFICO": "Granel sólido Fraccionada,Granel líquido,Pasajeros",
  "ESTADO_CONSERVACION": "Bueno", "TITULARIDAD": "Público (Concesionado)", "ES_CONCES": "1",
  "ADMINISTRADOR": "SALAVERRY TERMINAL INTERNACIONAL S.A.",
  "LATITUD": -8.227368334, "LONGITUD": -78.98310972, "FECHA_CORTE": "20241231" }
```

```json
{ "ID_TERMINAL": 536, "ID_DEPARTAMENTO": "15", "LOCALIDAD": "Paramonga",
  "NOMBRE_TERMINAL": "Multiboyas Quimpac - Paramonga", "AMBITO": "Marítimo",
  "TIPO_TERMINAL": "Terminal Portuario (Multiboyas)", "CODIGO_PUERTO": "151SUP4",
  "TRAFICO": "Granel líquido (Químicos)", "TITULARIDAD": "Privado", "ES_CONCES": "-1",
  "TR_CABOTAJE": "No", "INFRA_BASICA": "Si", "AUTORIZADO": "Si", "SPN": "Si",
  "LATITUD": -10.68472, "LONGITUD": -77.84245, "FECHA_CORTE": "20260630" }
```

En los tres últimos ejemplos se omitieron algunos campos para abreviar. El script
muestra los documentos completos.

## 5. Terminales de la región Ica ✅

`ID_DEPARTAMENTO = "11"`: **5 terminales en cada periodo**. Datos del corte `20260630`:

| `CODIGO_PUERTO` | Terminal | Localidad | Tipo | Uso | Tráfico |
|---|---|---|---|---|---|
| `111PCO1` | General San Martín | Paracas | Terminal Portuario | Público | Granel sólido, fraccionada, contenedores, rodante, pasajeros |
| `111PCO2` | Pluspetrol - Pisco | Pisco | Terminal Portuario (Muelle Dolphin) | Privado | Granel líquido (hidrocarburos) |
| `111PCO3` | Multiboyas Pisco | Pisco | Terminal Portuario (Multiboyas) | Privado | Granel líquido (hidrocarburos) |
| `111SJA1` | Shougang Hierro Perú | San Nicolás | Terminal Portuario | Privado | Granel sólido (minerales) |
| `111MJU` | Multiboyas Mina Justa | Acari | Terminal Portuario (Multiboyas) | Privado | Granel líquido (ácido sulfúrico) |

Para la agroexportación, el terminal relevante es **General San Martín (`111PCO1`)**,
el único de uso público que admite contenedores. Los demás son terminales privados
especializados en hidrocarburos o minerales.

## 6. Calidad de datos ✅

| # | Problema | Evidencia |
|---|---|---|
| Q1 | **`ID_TERMINAL` no identifica terminales** | Es un correlativo por fila (1–661, consecutivo por periodo). El mismo terminal tiene un `ID_TERMINAL` distinto en cada periodo |
| Q2 | **`CODIGO_PUERTO` no es único dentro de un periodo** | En `20260630` se repiten `162IQT10`, `162IQT6` y `162YMS7`, cada uno compartido por 2 terminales distintos (p. ej. `Petroperú - Iquitos` y `COMANA S.A.C`) |
| Q3 | **`CODIGO_PUERTO` cambia entre periodos** | Mina Justa (Ica) es `111MJU0` en 2022 y `111MJU` desde 2023. Solo 82 de 163 códigos aparecen en los 5 periodos |
| Q4 | **El nombre del terminal cambia entre periodos** | 2022 en mayúsculas (`GENERAL SAN MARTÍN - PISCO`, `SHOUGAN HIERRO PERÚ`) frente a `General San Martín` y `Shougang Hierro Perú` |
| Q5 | **Coordenadas que varían entre periodos** | 87 de 273 pares (código, nombre) tienen coordenadas distintas: 37 con < 0,1 km, 37 con 0,1–1 km y 13 con ≥ 1 km (máximo 3,77 km). Mina Justa varía 2,44 km |
| Q6 | **Campos que solo existen en 2026** | `TR_CABOTAJE`, `INFRA_BASICA`, `AUTORIZADO` y `SPN` son `null` en los 507 documentos de 2022–2025 y tienen valor en los 154 de 2026 |
| Q7 | **Variantes por tildes y mayúsculas** | `Marítimo`/`Maritimo` (2, en 2022), `Público`/`Publico` (15), `Terminal Portuario`/`Terminal portuario` (12), `Si`/`SI`, `Por definir`/`POR DEFINIR` |
| Q8 | **Textos usados como "sin dato" en lugar de `null`** | "Información no disponible" 639 veces, "Sin Información" 40, `-` 4, "Por definir" 2, "POR DEFINIR" 1 |
| Q9 | **Valores categóricos con matices dentro del texto** | `ESTADO` combina el estado con observaciones (`Operativo (sin uso, inicio adecuación)`); `SPN` tiene la misma estructura |
| Q10 | **`TRAFICO` es una lista dentro de un texto** | 126 documentos contienen comas, con separadores y mayúsculas inconsistentes (`"Fraccionada, pasajeros"`, `"Fracionada Contenedores"` con errata). Hay 63 valores distintos tras separar |
| Q11 | **Números y fechas guardados como texto** | `ES_CONCES` (`"-1"`, `"0"`, `"1"`) y `FECHA_CORTE` (`"AAAAMMDD"`) son de tipo `string` |
| Q12 | **`ES_CONCES` no siempre concuerda con `TITULARIDAD`** | 2 documentos tienen `ES_CONCES = "0"` (público) con `TITULARIDAD = "Privado"` |
| Q13 | **Ubigeo especial para Arica (Chile)** | El terminal "al Servicio del Perú en Arica" usa `ID_DEPARTAMENTO` `"99"` (2023–2025) o `"23"` (2026), con provincia y distrito `"9999"`/`"-"` |
| Q14 | **`ALCANCE` nulo** | 1 documento (`GLP Amazónico`, 2026) |
| Q15 | **Precisión de coordenadas heterogénea** | Entre 4 y 9 decimales según el registro |

Sin problemas ✅:
- No hay duplicados exactos: 0, ignorando `_id`, y también 0 ignorando `_id` e `ID_TERMINAL`.
- Todas las coordenadas son `double`, distintas de 0 y dentro del rango geográfico del Perú.
- No hay cadenas vacías ni espacios sobrantes.
- No hay tipos inconsistentes.

## 7. Campos útiles para la lógica de negocio 💡

| Necesidad de AgroPort Ica | Campos |
|---|---|
| Ubicar terminales y calcular distancias desde los campos agrícolas | `LATITUD`, `LONGITUD` |
| Filtrar por región o cercanía administrativa | `ID_DEPARTAMENTO`, `ID_PROVINCIA`, `ID_DISTRITO`, `LOCALIDAD` |
| Descartar terminales no aptos para exportación marítima | `AMBITO` (Marítimo), `USO` (Público), `TIPO_TERMINAL`, `ALCANCE` |
| Evaluar la compatibilidad con la carga agroexportadora (contenedores, refrigerada, fraccionada) | `TRAFICO` |
| Evaluar la disponibilidad operativa | `ESTADO`, `ESTADO_CONSERVACION`, `SPN`, `AUTORIZADO` |
| Seleccionar los datos vigentes y ver la evolución histórica | `FECHA_CORTE` |
| Identificar terminales y mostrarlos | `CODIGO_PUERTO`, `NOMBRE_TERMINAL`, `LABEL_TERMINAL`, `ADMINISTRADOR`, `TITULARIDAD` |

## 8. Limitaciones ✅

- **Faltan datos operativos:** el dataset describe **infraestructura**, no operación.
  No incluye capacidad, calado, tarifas, tiempos de espera, volúmenes movidos ni
  disponibilidad de cadena de frío. Si la lógica logística los necesita, tendrán
  que venir de otra fuente.
- **Sin historial comparable:** no hay identificador estable de terminal entre
  periodos (Q1–Q4), así que comparar la evolución de un terminal requiere un
  emparejamiento aproximado.
- **Campos de 2026 sin equivalente previo:** los campos regulatorios (`SPN`,
  `AUTORIZADO`, etc.) no permiten comparar 2026 con años anteriores.
- **Base de datos compartida:** la colección está en `sample_mflix`, junto a datos
  de ejemplo de Atlas. No afecta a la lectura, pero conviene moverla a una base
  propia (decisión del administrador de la BD).
- **Conectividad intermitente:** durante la inspección, el handshake TLS con algunos
  nodos del clúster falló de forma intermitente (`TLSV1_ALERT_INTERNAL_ERROR`). El
  componente de conexión lo mitiga con `readPreference=primaryPreferred` y
  reintentos acotados (ver §10).

## 9. Propuesta preliminar de normalización mediante adaptadores 💡

Propuesta original de la Fase 2.1. La implementación de la Fase 2.2 se describe
en §12; donde difiere de esta propuesta, prevalece §12.

1. **Modelo interno `TerminalPortuario`** con nombres en `snake_case` y tipos nativos:
   - `fecha_corte` como `date`, convertida desde `"AAAAMMDD"`.
   - `es_concesionado` como `bool | None`, convertido desde `ES_CONCES`.
   - `coordenadas` como `(lat, lon)`.
2. **Normalizar las categorías:**
   - Quitar tildes y unificar mayúsculas al comparar (`Maritimo` → `Marítimo`, `Publico` → `Público`).
   - Agrupar `TIPO_TERMINAL` en tipos base: muelle, multiboyas, embarcadero, muelle flotante, dolphin.
3. **Convertir los marcadores de "sin dato" en `None`:** "Información no disponible",
   "Sin Información", "Por definir" y `-`.
4. **Separar `ESTADO`** en `estado_base` (`Operativo`) y `observaciones`
   (`sin uso`, `en adecuación`, …). Aplicar lo mismo a `SPN`.
5. **Convertir `TRAFICO` en una lista normalizada:** separar por comas, recortar
   espacios, corregir erratas conocidas (`Fracionada`) y mapear a un catálogo controlado.
6. **Definir una clave de terminal** para consultas actuales: `(CODIGO_PUERTO,
   NOMBRE_TERMINAL normalizado)` dentro de un mismo `FECHA_CORTE`. Por defecto,
   usar solo el **corte más reciente**.
7. **No exponer `ID_TERMINAL`** como identificador de negocio. Conservar `_id` solo
   para trazabilidad.
8. **Mantener un único adaptador** (`adapters/portuario.py`) que traduzca el documento
   externo al modelo interno. Si el equipo de BD cambia el esquema, solo habrá que
   tocar ese archivo.

## 10. Componente de conexión

`backend/app/database/mongo_portuario.py` → clase `MongoPortuarioClient`.

| Aspecto | Implementación |
|---|---|
| Creación | Diferida: no hay red al importar ni al iniciar FastAPI (`connect=False`) |
| Reutilización | Un único `MongoClient` (con su pool) por instancia; se guarda en `app.state.mongo_portuario` |
| Concurrencia | `threading.Lock` con doble verificación en la creación diferida; `close()` desvincula el cliente bajo el mismo lock (un solo cierre, sin clientes huérfanos). Probado con barreras y un lock instrumentado (Fase 2.2) |
| Tiempos de espera | Selección de servidor 5 s, conexión 5 s, socket 20 s; `maxPoolSize=20` |
| Lecturas | `retryReads=True`, `readPreference=primaryPreferred`, y `run()` reintenta 2 veces los `AutoReconnect` |
| Errores | `MongoPortuarioConfigError`, `MongoPortuarioAuthError`, `MongoPortuarioConnectionError` y la base `MongoPortuarioError`. Desde la Fase 2.4, el código 8000 de Atlas solo es error de autenticación si el mensaje lo indica (§13.4) |
| Credenciales | Mensajes genéricos, logs con la URI ocultada y también el usuario y la contraseña sueltos o URL-codificados (Fase 2.4), sin excepción original en `__cause__` **ni en `__context__`** (Fase 2.4), y `repr` sin URI |
| Cierre | `close()` idempotente, gestor de contexto y cierre automático en el `lifespan` de FastAPI |
| Health check | `/api/v1/health` **no** consulta MongoDB |

## 11. Riesgo de seguridad conocido y aceptado temporalmente

La contraseña del usuario `<usuario_portuario>` quedó expuesta en el historial público
del repositorio (commit `544445a`, ya eliminado del árbol en `20508d8`). El
responsable del proyecto decidió **mantener temporalmente esa credencial** mientras
dure el desarrollo universitario. No es un bloqueo para el desarrollo.

Factores que reducen el riesgo:
- El usuario tiene solo el rol `readAnyDatabase`: no puede escribir, borrar ni crear.

Riesgo residual:
- Cualquiera puede **leer todas las bases** del clúster con esa credencial.
- Si Network Access permite cualquier IP, el acceso no tiene más restricciones.

Recomendación pendiente: rotar la contraseña y restringir el acceso de red al
cerrar el proyecto o antes de usar datos que no sean públicos.

## 12. Modelo y adaptador implementados (Fase 2.2)

- Modelo: `backend/app/models/terminal_portuario.py` → `TerminalPortuario` (Pydantic, inmutable, `extra="forbid"`).
- Adaptador: `backend/app/adapters/portuario_adapter.py` → `adaptar_documento()` y `adaptar_documentos()`.

Se eligió **Pydantic** (ya presente con FastAPI) frente a dataclasses por su
validación declarativa (rangos, patrones, enumeraciones), sus errores
estructurados por campo y su serialización directa hacia la API.

### 12.1 Mapeo de los 28 campos (ninguno descartado)

| Campo MongoDB | Atributo del modelo | Transformación |
|---|---|---|
| `_id` | `id` | `ObjectId` → `str`; identificador único del **registro** |
| `ID_TERMINAL` | `correlativo_origen` | Se conserva; **no** se usa como identidad |
| `FECHA_CORTE` | `fecha_corte` | `"AAAAMMDD"` → `date` (también acepta `date` BSON) |
| `CODIGO_PUERTO` | `codigo_puerto` | Texto limpio; no se asume único |
| `NOMBRE_TERMINAL` | `nombre_terminal` | Espacios recortados; **no** se cambia el uso de mayúsculas (riesgo con siglas) |
| `LABEL_TERMINAL` | `etiqueta_terminal` | Texto limpio, opcional |
| `TIPO_TERMINAL` | `tipo_terminal` | Catálogo de 13 formas; `Terminal portuario` → `Terminal Portuario` |
| `ID_DEPARTAMENTO` | `codigo_departamento` + `departamento` | Código de 2 dígitos con ceros; nombre según catálogo INEI (`None` para `99`) |
| `ID_PROVINCIA` | `codigo_provincia` | 4 dígitos o `None` (`-`) |
| `ID_DISTRITO` | `codigo_distrito` | 6 dígitos o `None` (`-`) |
| `LOCALIDAD` | `localidad` | Texto limpio |
| `LATITUD` / `LONGITUD` | `latitud` / `longitud` | Número finito en rango **global** (±90 / ±180); no se asume Perú |
| `AMBITO` | `ambito` | Enum `Marítimo`/`Fluvial`/`Lacustre` (`Maritimo` unificado) |
| `USO` | `uso` | Enum `Público`/`Privado` (`Publico` unificado) |
| `ALCANCE` | `alcance` | Enum o `None` |
| `TRAFICO` | `trafico` | Lista: separada por comas fuera de paréntesis, errata `Fracionada` corregida, primera letra en mayúscula, sin repetidos |
| `ACTIVIDAD` / `SUBACTIVIDAD` | `actividad` / `subactividad` | Catálogo observado; "sin dato" → `None` |
| `ESTADO` | `estado_base` + `estado_observaciones` | `Operativo (sin uso, inicio adecuación)` → `Operativo` + `["sin uso", "inicio adecuación"]` |
| `ESTADO_CONSERVACION` | `estado_conservacion` | Enum o `None` ("Información no disponible") |
| `TITULARIDAD` | `titularidad` | Enum de 3 valores |
| `ADMINISTRADOR` | `administrador` | Texto; `POR DEFINIR` → `None` |
| `ES_CONCES` | `es_concesionado` | `"1"`→`True`, `"0"`→`False`, `"-1"`→`None` (*no aplica*: los 375 casos son de titularidad Privado) |
| `TR_CABOTAJE` / `INFRA_BASICA` / `AUTORIZADO` | `transporte_cabotaje` / `infraestructura_basica` / `autorizado` | Solo `Si`/`SI`/`No` → booleano; `Realiza actividad` y "sin dato" → `None` |
| `SPN` | `spn` + `spn_observaciones` | Parte `Si`/`No` → booleano; paréntesis → observaciones |

Atributos adicionales de trazabilidad:
- `valores_originales`: valor crudo de cada campo cuya normalización lo cambió.
- `advertencias`: problemas no bloqueantes, como la inconsistencia `ES_CONCES`/`TITULARIDAD`, un código de departamento fuera del catálogo o una categoría abierta desconocida.

**No disponible en el dataset:** nombres de provincia y distrito. Solo hay
códigos, y no se derivan nombres sin un catálogo oficial completo incorporado.

### 12.2 Política de errores

| Situación | Resultado |
|---|---|
| Campo obligatorio ausente, nulo, vacío o "sin dato" | `PortuarioAdapterError` |
| Tipo inesperado (p. ej. `LATITUD` texto, `ID_TERMINAL` bool) | `PortuarioAdapterError` |
| Fecha inexistente o con otro formato | `PortuarioAdapterError` |
| Coordenada no finita o fuera de rango global | `PortuarioAdapterError` |
| Valor desconocido en categoría **cerrada** (ámbito, uso, alcance, titularidad, conservación, `ES_CONCES`) | `PortuarioAdapterError` |
| Valor desconocido en categoría **abierta** (tipo, actividad, subactividad, tráfico) | Se conserva el texto + advertencia |
| Indicador con texto no Sí/No | `None` + advertencia + valor original |

Campos obligatorios: `_id`, `ID_TERMINAL`, `FECHA_CORTE`, `CODIGO_PUERTO`,
`NOMBRE_TERMINAL`, `TIPO_TERMINAL`, `ID_DEPARTAMENTO`, `AMBITO`, `USO`,
`TRAFICO`, `ESTADO`, `LATITUD` y `LONGITUD`. El resto es opcional.

`adaptar_documentos()` devuelve los terminales válidos **y** la lista de
errores; ningún documento se descarta en silencio.

### 12.3 Validación pendiente (Fase 2.2) — resuelta en la Fase 2.4 (§13)

Se validó con los 5 documentos reales representativos y con variantes
construidas a partir de valores observados. **Falta ejecutarlo contra los 661
documentos**: Atlas rechazó el handshake TLS en los 3 nodos durante la Fase 2.2.
También falta completar el diccionario de erratas de `TRAFICO`, porque sus 81
valores originales no se conservaron en la inspección de la Fase 2.1.

## 13. Revalidación (Fase 2.4, 2026-11-30)

Esta sección recoge **hallazgos actuales**. Las secciones 1–12 conservan los hallazgos
anteriores (Fases 2.1 y 2.2), salvo donde se indica la actualización. Todo se ejecutó en
**solo lectura** con las credenciales existentes de `.env`, que no se modificaron.

Para repetirla:

```powershell
python -m pytest backend/tests/test_mongo_portuario_integration.py --run-integration -v
python -m backend.scripts.validate_portuario_adapter --json revalidacion.json
```

### 13.1 Conexión real

| Comprobación | Resultado actual |
|---|---|
| Ping, base de datos y colección | ✅ `sample_mflix.infraestructura_portuaria` existe (la base tiene 7 colecciones) |
| Lectura y conteo | ✅ `count_documents` = **661**, y se leyeron 661 documentos con `find` |
| Pruebas de integración portuarias | 6 ejecuciones: **4 con 3/3 aprobadas y 2 con 2/3** (falló `test_ping_real`) |
| Error observado en los fallos | `AutoReconnect: SSL handshake failed … shard-00-01 … TLSV1_ALERT_INTERNAL_ERROR`, que persiste tras los 2 reintentos del cliente |
| Script de revalidación | 3 intentos: los 2 primeros fallaron con el mismo error y el 3.º terminó correctamente (resultados de §13.2–§13.5) |

Registro de ejecuciones de la integración portuaria (2026-11-30), conservado como evidencia:

| # | Resultado | Prueba fallida |
|---|---|---|
| 1 | 1 fallida, 2 aprobadas | `test_ping_real` (TLS) |
| 2 | 3 aprobadas | — |
| 3 | 1 fallida, 2 aprobadas | `test_ping_real` (TLS) |
| 4 | 3 aprobadas | — |
| 5 | 3 aprobadas | — |
| 6 (validación final) | 3 aprobadas | — |

**La conexión real funciona, pero presenta errores TLS intermitentes cuya causa raíz no
está confirmada.** Solo se observaron estos hechos: el error es intermitente, siempre se
nombra el nodo `shard-00-01` y ocurre durante el handshake TLS. Nunca fue un error de
autenticación ni de configuración. Entre las causas posibles, **no verificadas**, están el
estado de ese nodo en Atlas, la red local o el proveedor, o la negociación TLS entre
OpenSSL/Python 3.14 y el clúster. El mismo síntoma apareció en el clúster agrícola
(Fase 2.3). TLS y la validación de certificados **no se debilitaron**. Ver §13.6.

### 13.2 Inventario actual frente a la referencia histórica

| `FECHA_CORTE` | Referencia (Fase 2.1) | Actual |
|---|---:|---:|
| `20221231` | 108 | 108 |
| `20231231` | 97 | 97 |
| `20241231` | 151 | 151 |
| `20251231` | 151 | 151 |
| `20260630` | 154 | 154 |
| **Total** | **661** | **661** |

Sin cambios respecto a la referencia.

### 13.3 Permisos del usuario (verificado)

`connectionStatus` con `showPrivileges` (comando de lectura que no requiere privilegios
de administración) devuelve el rol **`readAnyDatabase@admin`**, sin ninguna acción de
escritura (`insert`, `update`, `remove`, `create*`, `drop*`, `createIndex`…). El usuario es
de **solo lectura**. Sigue vigente el riesgo de §11: puede leer todas las bases del clúster.

### 13.4 Correcciones de seguridad aplicadas al cliente

Se aplicaron al cliente portuario los patrones ya probados en `mongo_agricola.py`, sin
refactorizar ninguno de los dos clientes:

| Problema anterior | Corrección | Regresión |
|---|---|---|
| Cualquier `OperationFailure` con código 8000 se informaba como "credenciales rechazadas". Atlas usa 8000 (`AtlasError`) para **cualquier** error propio | Solo los códigos 18 o los mensajes `authentication failed`/`bad auth` cuentan como error de autenticación. Otro 8000 da `MongoPortuarioError` con su código | `test_atlas_error_8000_generico_no_es_autenticacion` |
| Solo se ocultaban credenciales dentro de una URI `mongodb://` | También se ocultan el usuario y la contraseña de la URI configurada cuando aparecen sueltos o URL-codificados (`p%40ss`) | `test_errores_sin_contexto_ni_credenciales_sueltas`, `test_contrasena_codificada_en_url_no_se_expone` |
| `raise … from None` ocultaba la excepción original en la traza, pero la **conservaba en `__context__`**, con la URI completa. Sentry o `logging.exception` pueden recorrer esa cadena | El error seguro se lanza **fuera** del `except`: `__cause__` y `__context__` quedan en `None` | Las anteriores y `test_errores_no_exponen_credenciales` (ahora exige `__context__ is None`) |

Se mantienen sin cambios: los reintentos acotados (2, con espera de 0,5 s y 1 s; probado en
`test_reintentos_siguen_acotados_y_con_espera`) y TLS con validación de certificados (no se
pasa ninguna opción `tls*`/`ssl*`; probado en `test_tls_no_se_debilita`).

Para verificar que las pruebas detectan los defectos, se ejecutaron contra la versión
anterior del cliente: **10 fallaron**, y con la versión corregida pasan todas.

### 13.5 Adaptador contra los 661 documentos reales

Esto resuelve la validación pendiente de §12.3.

| Métrica | Resultado |
|---|---:|
| Documentos leídos | 661 |
| Adaptados correctamente | **661** |
| Errores de adaptación | **0** |
| Sin pérdida (adaptados + errores = leídos) | ✅ |
| Terminales con advertencias | 11 |

Advertencias (no bloqueantes; el valor original se conserva en `valores_originales`):

| Campo | Casos | Advertencia |
|---|---:|---|
| `AUTORIZADO` | 6 | Valor `Realiza actividad`, no booleano, que se deja como desconocido (`None`) |
| `ID_DEPARTAMENTO` | 3 | Código `99` sin correspondencia en el catálogo INEI: es el malecón de **Arica (Chile)** en los cortes 2023–2025 (ver nota de Arica más abajo) |
| `ES_CONCES` | 2 | `ES_CONCES='0'` (público) inconsistente con `TITULARIDAD='Privado'` |

**Variantes de `TRAFICO` no contempladas por el adaptador.** El adaptador no falla con
ellas, porque es una categoría abierta, pero quedan **61 categorías distintas** sin
unificar:

| Tipo | Ejemplos reales (terminales) |
|---|---|
| Errata no incluida en `ERRATAS_TRAFICO` | `Cargra fraccionada` (2) |
| Mayúsculas no unificadas | `CONTENEDORES` (1) frente a `Contenedores` (32); `(Minerales)` frente a `(minerales)` |
| Listas separadas por **espacios** en lugar de comas (no se dividen) | `Fraccionada Contenedores` (6), `Granel sólido Fraccionada` (3), `Contenedores Fraccionada Pasajeros`, `Fraccionada Contenedores Pasajeros`, `Contenedores Fraccionada Granel líquido Rodante`, `Fraccionada Granel líquido` (1 c/u); **13 en total** |
| Lista dentro de paréntesis | `Fraccionada (Pasajeros, Contenedores, Rodante)` (1) |
| Conectores distintos | `Carga fraccionada y pasajeros` (14) frente a `Carga fraccionada - Pasajeros` (4) |
| Sinónimos o niveles distintos | `Fraccionada` (97) / `Carga fraccionada` (24); `Hidrocarburos` (82) / `Granel líquido (Hidrocarburos)` (80); `Gas Licuado de Petroleo` / `… (GLP)` / `Granel líquido (Gas Licuado de Petroleo)` |

Por eso, para clasificar tráfico (p. ej. contenedores) se usa la **búsqueda de la raíz**
en cada categoría normalizada (`"contenedor" in clave_comparacion(c)`), no la igualdad
exacta. El catálogo controlado de tráfico queda como mejora pendiente del adaptador.

**Terminales de Ica (`ID_DEPARTAMENTO = "11"`) por corte.** Son 5 en cada uno de los
5 cortes:

| Corte | Terminales |
|---|---|
| 2022-12-31 | `111MJU0` MINA JUSTA, `111PCO1` GENERAL SAN MARTÍN - PISCO, `111PCO2` PLUSPETROL - PISCO, `111PCO3` PISCO, `111SJA1` SHOUGAN HIERRO PERÚ |
| 2023-12-31 a 2026-06-30 | `111MJU` Multiboyas Mina Justa, `111PCO1` General San Martín, `111PCO2` Pluspetrol - Pisco, `111PCO3` Multiboyas Pisco, `111SJA1` Shougang Hierro Perú |

El corte de 2022 usa otro código (`111MJU0`), mayúsculas y una errata (`SHOUGAN`). Esto
confirma que `CODIGO_PUERTO` y `NOMBRE_TERMINAL` no son estables entre cortes (Q1–Q4).

**Terminales marítimos de uso público que admiten contenedores (corte 2026-06-30).**
Son 7:

| `CODIGO_PUERTO` | Terminal | Departamento | Tráfico (normalizado) |
|---|---|---|---|
| `041MRI1` | Matarani (Muelle 1A y 1B) | Arequipa | Granel sólido, Fraccionada, Granel líquido, Contenedores, Pasajeros |
| `071CLL1-1` | Callao (Terminal Multipropósito Muelle Norte) | Callao | Granel sólido, Fraccionada Contenedores, Rodante, Pasajeros |
| `071CLL1-2` | Callao (Terminal de Contenedores Muelle Sur) | Callao | Contenedores |
| `111PCO1` | **General San Martín** | **Ica** | Granel sólido, Fraccionada Contenedores, Rodante, Pasajeros |
| `181ILO1` | Ilo | Moquegua | Granel sólido, Fraccionada, Contenedores, Granel líquido |
| `201PAI1` | Paita | Piura | Contenedores, Granel sólido, Granel líquido, Fraccionada |
| `231ARIC1` | Malecón de Atraque al Servicio del Perú en Arica | Tacna ⚠️ | Contenedores |

> ⚠️ **Arica está en Chile.** El Malecón de Atraque al Servicio del Perú está en el puerto
> de **Arica (Chile)**: es una instalación al servicio del Perú, no un terminal en
> territorio peruano. Sus coordenadas están en Arica (−18.47, −70.32). El dataset le asigna
> `ID_DEPARTAMENTO = "99"` en los cortes 2023, 2024 y 2025 (las **3 advertencias
> "código 99"** de §13.5 son este terminal) y `"23"` (Tacna) en el corte 2026-06-30. En las
> estadísticas nacionales debe **diferenciarse** (p. ej. "terminales en el
> Perú: 6 + 1 instalación al servicio del Perú en el extranjero") y no contarse como
> terminal de Tacna. El adaptador no lo marca, y el criterio debe aplicarse en la lógica de
> negocio.

General San Martín (`111PCO1`) sigue siendo el **único terminal de Ica** de uso público
con contenedores, lo que coincide con §5. Solo se detectan los terminales que declaran
contenedores en `TRAFICO`: si un terminal `General` o `Multipropósito` también los
moviera sin declararlo, el dataset no lo refleja.

### 13.6 Limitaciones y deuda técnica actuales

- **TLS intermitente con `shard-00-01`, causa raíz no confirmada.** Con 2 reintentos,
  `ping` todavía falla en algunas ejecuciones (2 de 6). No se debilitó TLS. Para acotar la
  causa, el administrador debería revisar el estado y los logs de ese nodo en Atlas, y
  conviene repetir la prueba desde otra red.
- **Arica (Chile)** aparece como terminal de Tacna (§13.5). Debe diferenciarse en las
  estadísticas nacionales.
- **`TRAFICO` sin catálogo controlado** (§13.5): erratas, listas separadas por espacios y
  sinónimos. Queda pendiente para cuando se implemente la lógica de negocio.
- **Advertencias de `AUTORIZADO`, `ID_DEPARTAMENTO=99` y `ES_CONCES`**: son datos de la
  fuente y se conservan como advertencias. No se corrigen.
- **Credencial expuesta en el historial (§11)**: el riesgo aceptado sigue vigente. El
  usuario es de solo lectura, pero con `readAnyDatabase`.
