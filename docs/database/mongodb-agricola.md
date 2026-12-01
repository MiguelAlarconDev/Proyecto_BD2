# MongoDB Atlas agrícola: colecciones, esquema y fragmentación

Fase 2.3. Todas las cifras de este documento salen de una ejecución **real y de solo
lectura** contra Atlas, el 2026-11-30, con:

```powershell
python -m backend.scripts.inspect_mongo_agricola --samples 1 --json reporte_agricola.json
python -m pytest --run-integration -m integration backend/tests/test_mongo_agricola_integration.py
```

Las cifras del administrador se usaron solo como referencia y se contrastaron con Atlas.
No se creó, modificó, movió ni eliminó ningún documento.

## 1. Identificación

| Elemento | Valor |
|---|---|
| Clúster | `cluster0.sv6ngm8.mongodb.net` (MongoDB 8.0) |
| Base de datos | `CultivoIca_BD` |
| Variables | `MONGODB_AGRICOLA_URI`, `MONGODB_AGRICOLA_DATABASE`; `MONGODB_AGRICOLA_COLLECTION` es **opcional** |
| Contenido | Certificaciones de lugares de producción emitidas por SENASA en 2026 (un documento = una línea de certificado) |
| Acceso del backend | Solo lectura |

## 2. Arquitectura y conexión

Módulo: [`backend/app/database/mongo_agricola.py`](../../backend/app/database/mongo_agricola.py).

- **Conexión a la base, no a una colección.** La base tiene 25 colecciones. La colección se
  indica en cada operación (`count_documents("enero_2026")`). `MONGODB_AGRICOLA_COLLECTION`
  se conserva por compatibilidad como colección por defecto opcional. Si está vacía, la
  configuración sigue siendo válida.
- **Inicialización diferida y segura entre hilos.** Importar el módulo o crear la app no abre
  conexiones (`connect=False`). El `MongoClient` se crea en el primer uso, con doble
  verificación bajo `threading.Lock`, y se reutiliza (pool interno).
- **Timeouts y reintentos acotados.** Selección de servidor y conexión en 5 s, socket en 20 s,
  y 2 reintentos con espera creciente solo ante `AutoReconnect`. El clúster rechaza de forma
  intermitente el handshake TLS con algunos nodos (`TLSV1_ALERT_INTERNAL_ERROR`, observado
  también en esta fase). `ServerSelectionTimeoutError` no se reintenta.
- **TLS intacto.** No se pasa ninguna opción `tls*`/`ssl*`. Con `mongodb+srv://` PyMongo
  activa TLS y verifica certificados.
- **Solo lectura.** Solo hay helpers de lectura (`ping`, `list_collection_names`,
  `count_documents`, `find`, `aggregate`), `retryWrites=False`, y `aggregate` rechaza `$out`
  y `$merge` antes de contactar al servidor.
- **Nombres de colección validados.** Solo se aceptan `^[A-Za-z][A-Za-z0-9_]{0,119}$`. Así se
  excluyen `system.*`, `$cmd`, puntos y espacios. La validación ocurre antes de crear el cliente.
- **Errores seguros.** Las excepciones se traducen a `MongoAgricolaConfigError`, `AuthError`,
  `ConnectionError` o `MongoAgricolaError`, sin la URI, el usuario ni la contraseña (también
  en sus formas URL-decodificadas) y sin encadenar la excepción original.
- **Sin rastro de la excepción original.** El error seguro se lanza fuera del bloque `except`,
  así que no conserva la excepción de PyMongo ni en `__cause__` ni en `__context__`. Esto
  importa porque herramientas de registro como Sentry o `logging.exception` recorren esa
  cadena. Las pruebas verifican el mensaje, `args`, `repr`, la traza formateada, los logs y la
  salida del script.
- **Código 8000 de Atlas.** Atlas usa el código 8000 (`AtlasError`) para cualquier error propio,
  no solo de autenticación. Solo se clasifica como error de credenciales si el mensaje lo indica.
  En esta fase, un `$unionWith` abreviado devolvió 8000 y se reportó erróneamente como
  "credenciales rechazadas". Ver §11.
- **FastAPI.** `create_app()` registra `app.state.mongo_agricola`. El `lifespan` cierra el
  cliente portuario y el agrícola, y el agrícola se cierra aunque falle el cierre del portuario.
  Los endpoints existentes no cambian.

## 3. Inventario real de colecciones

Hay 25 colecciones: 10 mensuales, 15 fragmentos provinciales y 0 desconocidas. Los conteos son
exactos (`count_documents`) y coinciden en **todos** los casos con los del administrador.

| Mes | Colección mensual | Documentos | Fragmentos provinciales |
|---|---|---:|---|
| 1 | `enero_2026` | 169 | 5 |
| 2 | `febrero_2026` | 666 | 5 |
| 3 | `marzo_2026` | 920 | 5 |
| 4 | `abril_2026` | 249 | — |
| 5 | `mayo_2026` | 195 | — |
| 6 | `junio_2026` | 987 | — |
| 7 | `julio_2026` | 113 | — |
| 8 | `agosto_2026` | 110 | — |
| 9 | `setiembre_2026` | 83 | — |
| 10 | `octubre_2026` | 244 | — |
| | **Total lógico** | **3736** | |

| Provincia | `enero_2026_*` | `febrero_2026_*` | `marzo_2026_*` |
|---|---:|---:|---:|
| CHINCHA | 3 | 86 | 490 |
| ICA | 91 | 236 | 183 |
| NAZCA | 17 | 61 | 68 |
| PALPA | 28 | 123 | 38 |
| PISCO | 30 | 160 | 141 |
| **Suma** | **169** | **666** | **920** |

Clasificación por nombre (`classify_collection`):

- `<mes>_<año>` es **mensual**. Se acepta `setiembre` y `septiembre`.
- `<mes>_<año>_<PROVINCIA>` es **provincial**, solo para CHINCHA, ICA, NAZCA, PALPA y PISCO.
- Cualquier otro nombre es **desconocida**.

> **Evitar el doble conteo.** Las colecciones provinciales son **fragmentos materializados**
> de las colecciones mensuales: copias almacenadas de un subconjunto de sus documentos, no
> datos adicionales. Los **1755** documentos provinciales ya están incluidos en los **3736**
> mensuales y **no se suman**. El conjunto lógico se calcula **solo** con las colecciones
> mensuales.

## 4. Diccionario de datos

Las 10 colecciones mensuales tienen **43 campos** (`_id` y 42 de negocio), en el **mismo orden**
y con los **mismos tipos**. Lo confirmó `$type` en el servidor: `_id` es `objectId` y los otros
42 son `string` en todos los documentos. No hay campos ausentes, `null` BSON, cadenas vacías,
espacios sobrantes ni subdocumentos. Los valores sin dato se guardan como el **texto `"NULL"`**.

| Campo | Tipo BSON | Formato observado | `"NULL"` (de 3736) | Notas |
|---|---|---|---:|---|
| `_id` | objectId | — | 0 | Se conserva en los fragmentos (§7) |
| `AÑO CERTIFICACION` | string | `9999` | 95 | Siempre 2026 |
| `AÑO SOLICITUD` | string | `9999` | 0 | 2025 (57) o 2026 |
| `N° CERTIFICADO` | string | `99999` | 95 | No es único (§6) |
| `COD. CER LUGAR` | string | `99999999999` | 95 | No es único |
| `COD. SOLICITUD` | string | `99999999999` | 95 | |
| `N° INSPECCION` | string | `99999999999` | 0 | |
| `SEDE` | string | texto | 0 | Sede SENASA (p. ej. `LIMACALLAO`), ≠ departamento |
| `DEPARTAMENTO` | string | texto | 0 | 16 valores, ICA = 2926 |
| `PROVINCIA` | string | texto | 0 | 48 valores. Atributo de fragmentación |
| `DISTRITO` | string | texto | 0 | Hay sufijos de nota (`YAUCA DEL ROSARIO  1/`) |
| `SECTOR` | string | texto | 0 | |
| `SUB SECTOR` | string | texto | 0 | |
| `VALLE` | string | texto | 0 | 59 valores (`VILLACURI`, `HUAURA-SAYÁN`…) |
| `NOMENCLATURA` | string | `MINAGRI-SENASA-DEICA` | 99 | |
| `COD LUGAR PROD` | string | `999-99999-99` | 0 | Lugar de producción. Se repite (§6) |
| `EXPEDIENTE` | string | `9.99E+99` | 0 | **Dañado**: notación científica (§5) |
| `N° DOCUMENTO` | string | `NATURAL` / `JURIDICA` | 0 | Tipo de persona, no un número de documento |
| `NOMBRE CIENTIFICO` | string | texto | 0 | |
| `CULTIVO` | string | texto | 0 | 35 valores, con variantes de escritura |
| `DESCRIPCIÓN CULTIVO` | string | texto | 352 | Variedad |
| `HOSPEDANTE` | string | texto | 352 | |
| `AREA SOLICITADA` | string | decimal `.` | 95 | ha |
| `AREA TOTAL (HA)` | string | decimal `.` | 0 | 0 – 1189.4 |
| `AREA CERTIFICAR (HA)` | string | decimal `.` | 0 | 0 – 1189.4 |
| `RENDIMIENTO (t/ha)` | string | decimal `.` | 84 | 0 – 5760 (valor atípico) |
| `LATITUD` | string | `-99.99999999` | 3582 | Solo 154 documentos tienen coordenadas |
| `LONGITUD` | string | `-99.99999999` | 3582 | |
| `FECHA SOLICITUD` | string | `dd/mm/aaaa` | 0 | 2025-12-06 – 2026-10-26 |
| `FEC. INSPECCIÓN` | string | `dd/mm/aaaa` | 87 | |
| `FEC INICIO ACT` | string | `dd/mm/aaaa` | 126 | Mínimo 2006-03-15 |
| `FEC. FIN ACT` | string | `dd/mm/aaaa` | 127 | Máximo 2050-12-04 (atípico) |
| `FEC VENCIMIENTO` | string | `dd/mm/aaaa` | 95 | |
| `FECHA EMISION` | string | `dd/mm/aaaa` | 95 | 2026-01-01 – 2026-10-30 |
| `N° CAMPAÑA` | string | — | **3736** | Campo vacío en todo el conjunto |
| `TIPO PROD` | string | `J` / `N` | 0 | Equivale a `N° DOCUMENTO` |
| `RENDIMIENTO CERTIFICADO` | string | decimal | 95 | 1 valor con separador de miles |
| `RENDIMIENTO SOLICITUD` | string | decimal | 95 | 38 valores con separador de miles |
| `MES SOLICITUD` | string | `Ene`…`Dic` | 0 | |
| `MES CERTIFICACION` | string | `Ene`…`Oct` | 95 | |
| `ESTADO EXPEDIENTE` | string | `ACTIVO`/`INACTIVO` | 0 | 18 inactivos |
| `NUM FOLIO` | string | entero | 17 | |
| `ESTADO CERTIFICADO` | string | `APROBADO`/`PENDIENTE` | 0 | 89 pendientes |

Interpretación necesaria para la lógica de negocio:

- **Un documento no es un lugar de producción único.** Un certificado puede tener varias
  líneas, por ejemplo una por variedad, y un `COD LUGAR PROD` se repite hasta 25 veces.
- **El rendimiento no es producción.** `RENDIMIENTO (t/ha)`, `RENDIMIENTO CERTIFICADO` y
  `RENDIMIENTO SOLICITUD` son rendimientos declarados o certificados por hectárea. Al
  multiplicarlos por el área se obtiene, como mucho, una **producción potencial
  certificada**, no la cosecha efectiva.

## 5. Calidad de datos

| Hallazgo | Evidencia real | Impacto |
|---|---|---|
| Todo es texto | 42/42 campos `string` | Hay que convertir números y fechas en el adaptador |
| "Sin dato" como texto `"NULL"` | 95 en certificación/emisión, 352 en variedad, 3582 en coordenadas | No usar `$exists`/`null`. Comparar con `"NULL"` |
| Coordenadas casi ausentes | 154/3736 con lat/lon. 133 en el recuadro de Ica, 151 en Perú, 3 imposibles (lat ±85, lon −164 / +14) | No sirven para geolocalizar. Usar provincia/distrito/valle |
| `EXPEDIENTE` dañado | Solo 36 valores distintos (`2.60E+11`). Un mismo valor se repite 1135 veces | Pérdida de precisión irreversible (Excel). No usar como clave |
| Separador de miles | `RENDIMIENTO SOLICITUD` `31,000.00` (×38), `RENDIMIENTO CERTIFICADO` `5,760.00` (×1) | Probables kg/ha. Unidades inconsistentes |
| Valores atípicos | `RENDIMIENTO (t/ha)` = 5760. `FEC. FIN ACT` = 2050. `AREA TOTAL` = 0 (1) | Filtrar o marcar |
| Variantes de cultivo | `MANDARINA, fruto  fresco` (doble espacio) y `MANDARINA, fruto fresco.` | Normalizar en el adaptador |
| Duplicados exactos (sin `_id`) | 3 documentos sobrantes: mayo, junio y agosto (1 cada uno) | Contar con cuidado |
| Certificados en dos meses | 7 líneas (certificados 20160–20165) están en `mayo_2026` y `junio_2026`, idénticas salvo `EXPEDIENTE` | **Posibles duplicados, no confirmados**. No se eliminan (§12) |
| Fuera de Ica | `junio_2026` contiene 810 registros de otros 15 departamentos (LIMA 226, LA LIBERTAD 223…). El resto de meses es 100 % ICA | Filtrar `DEPARTAMENTO = "ICA"` si el análisis es regional |
| Registros pendientes | `mayo_2026` contiene 95 solicitudes sin emisión (83 `PENDIENTE` + 12 `APROBADO` sin fecha) | No son certificaciones emitidas |

## 6. Claves de negocio candidatas

Se evaluaron solo sobre las colecciones mensuales, ignorando el texto `"NULL"`. **Ninguna es
única**, así que no se inventa una clave.

| Candidata | Con valor | Distintos | Valores repetidos | Repetidos entre meses | Máx. repeticiones |
|---|---:|---:|---:|---:|---:|
| `N° CERTIFICADO` | 3641 | 3127 | 299 | 6 | 14 |
| `COD. CER LUGAR` | 3641 | 3144 | 283 | 6 | 14 |
| `COD LUGAR PROD` | 3736 | 2706 | 481 | 270 | 25 |
| `COD. SOLICITUD` | 3641 | 3134 | 291 | 6 | 14 |
| `N° INSPECCION` | 3736 | 3143 | 361 | 83 | 14 |
| `EXPEDIENTE` | 3736 | 36 | 35 | 6 | 1135 |
| `N° CERTIFICADO` + `COD LUGAR PROD` | 3641 | 3144 | 283 | 6 | 14 |
| `COD. CER LUGAR` + `COD LUGAR PROD` | 3641 | 3144 | 283 | 6 | 14 |

`COD. CER LUGAR` identifica un par certificado–lugar, pero un mismo par tiene varias líneas
(variedades). `COD LUGAR PROD` es el mejor identificador del lugar físico.

## 7. Criterio de fragmentación horizontal

**Partición mensual (base de la organización).** Cada colección mensual corresponde al mes de
`FECHA EMISION`, que coincide con `MES CERTIFICACION`. Se cumple en el 100 % de los documentos
de todos los meses, excepto en `mayo_2026`: de sus 195 documentos, 93 se emitieron en mayo,
95 no tienen emisión (solicitudes de mayo) y 7 se emitieron en junio (y también están en
`junio_2026`).

**Fragmentación horizontal primaria por provincia** (enero, febrero y marzo):

```text
enero_2026_P = σ PROVINCIA = 'P' (enero_2026),   P ∈ {CHINCHA, ICA, NAZCA, PALPA, PISCO}
```

Para ser correcta, la fragmentación debe cumplir:

- **Completitud:** todo documento del mes está en algún fragmento.
- **Disyunción:** ningún documento está en dos fragmentos.
- **Reconstrucción:** la unión de los fragmentos reproduce la colección mensual.

Los tres meses fragmentados solo tienen documentos del departamento de ICA y de esas cinco
provincias, así que los predicados cubren todo el dominio de esos meses. Para `junio_2026`
(con 43 provincias más) este esquema **no** sería completo sin un fragmento "resto".

## 8. Validación de completitud y disyunción

El método no depende de los `ObjectId`:

1. **Conteo:** se compara `count_documents(mensual)` con la suma de los 5 fragmentos.
2. **Exclusividad:** en cada fragmento se agrupa por `PROVINCIA` y debe existir un único valor,
   igual al del fragmento.
3. **Contenido canónico:** cada documento se serializa sin `_id`, con claves ordenadas y
   tipos BSON conservados (`bson.json_util`). Se comparan **multiconjuntos**
   (`collections.Counter`), de modo que se respetan los duplicados legítimos:
   - faltantes = original − reconstrucción (completitud);
   - sobrantes = reconstrucción − original;
   - un contenido presente en más de un fragmento indica que no hay disyunción.
4. **Comprobación en el servidor:** un pipeline con `$unionWith` y `$group` compara las
   multiplicidades sin descargar datos (§9).
5. Además, se informa cuántos `_id` de los fragmentos existen en la colección mensual.

## 9. Consultas de reconstrucción (mongosh)

Exclusividad de un fragmento:

```javascript
db.enero_2026_ICA.aggregate([
  { $group: { _id: "$PROVINCIA", n: { $sum: 1 } } }
])
// → [ { _id: "ICA", n: 91 } ]
```

Reconstrucción de la colección lógica:

```javascript
db.enero_2026_CHINCHA.aggregate([
  { $unionWith: { coll: "enero_2026_ICA" } },
  { $unionWith: { coll: "enero_2026_NAZCA" } },
  { $unionWith: { coll: "enero_2026_PALPA" } },
  { $unionWith: { coll: "enero_2026_PISCO" } }
])
// → 169 documentos
```

> Este clúster de Atlas **rechaza la forma abreviada** `{ $unionWith: "coleccion" }` con
> `AtlasError 8000: Unable to find bson.D via coll field in $unionWith`. Hay que usar la forma
> de objeto `{ $unionWith: { coll: "..." } }`.

Diferencias de contenido calculadas en el servidor (sin `_id`). Devuelve solo los contenidos
cuya multiplicidad difiere o que aparecen en más de un fragmento:

```javascript
const sinId = (src) => ({ $replaceWith: {
  doc: { $unsetField: { field: "_id", input: "$$ROOT" } }, src: src } });

db.enero_2026.aggregate([
  sinId("mensual"),
  ...["CHINCHA", "ICA", "NAZCA", "PALPA", "PISCO"].map(p => ({
    $unionWith: { coll: "enero_2026_" + p, pipeline: [ sinId("enero_2026_" + p) ] } })),
  { $group: {
      _id: "$doc",
      n_mensual:    { $sum: { $cond: [ { $eq: ["$src", "mensual"] }, 1, 0 ] } },
      n_fragmentos: { $sum: { $cond: [ { $eq: ["$src", "mensual"] }, 0, 1 ] } },
      fragmentos:   { $addToSet: "$src" } } },
  { $match: { $expr: { $or: [
      { $ne: ["$n_mensual", "$n_fragmentos"] },
      { $gt: [ { $size: "$fragmentos" }, 2 ] } ] } } }
])
// → [] (ninguna diferencia) en enero, febrero y marzo
```

`$group` sobre un subdocumento depende del orden de los campos. Aquí es válido porque se
verificó que todas las colecciones tienen un único orden de campos. La comparación
determinista del script ordena las claves y no tiene esa limitación.

## 10. Resultados reales de la validación

| Comprobación | enero_2026 | febrero_2026 | marzo_2026 |
|---|---|---|---|
| Documentos en la colección mensual | 169 | 666 | 920 |
| Suma de los fragmentos | 169 | 666 | 920 |
| Reconstruidos con `$unionWith` | 169 | 666 | 920 |
| Exclusividad (solo su provincia) | ✅ | ✅ | ✅ |
| Disyunción (0 contenidos en 2+ fragmentos) | ✅ | ✅ | ✅ |
| Completitud (0 faltantes, sin provincias sin fragmento) | ✅ | ✅ | ✅ |
| Reconstrucción equivalente (0 faltantes, 0 sobrantes) | ✅ | ✅ | ✅ |
| Duplicados de contenido en la colección mensual | 0 | 0 | 0 |
| Diferencias en el servidor (`$group`) | 0 | 0 | 0 |
| `_id` de los fragmentos presentes en la colección mensual | 169/169 | 666/666 | 920/920 |

Los fragmentos **conservan los `ObjectId`** de la colección mensual. Aun así, la equivalencia
se demostró por contenido, que es el criterio válido aunque los `_id` cambiaran.

Pruebas de integración reales (`backend/tests/test_mongo_agricola_integration.py`): 6
aprobadas (ping, colecciones reportadas, lectura y la validación completa de los 3 meses).

## 11. Limitaciones

- **Conectividad intermitente:** la primera conexión de la fase falló por
  `TLSV1_ALERT_INTERNAL_ERROR` y la siguiente funcionó. Los reintentos del cliente lo
  mitigan, pero no lo eliminan. TLS no se debilitó.
- **Datos estáticos de una fecha:** si el administrador agrega meses o fragmentos, hay que
  volver a ejecutar el script. Las pruebas de integración verifican propiedades (la
  fragmentación es válida), no conteos fijos.
- **La comparación por contenido no detecta registros "casi iguales"**, como los 7
  certificados de mayo y junio que difieren solo en `EXPEDIENTE`. Son **posibles**
  duplicados: la diferencia en `EXPEDIENTE` (dañado por notación científica) no permite
  confirmar si son el mismo trámite registrado dos veces o dos expedientes distintos.
- **Las coordenadas no sirven para relacionar con los puertos**, porque solo el 4 % tiene
  coordenadas y algunas son imposibles. La relación con la infraestructura portuaria tendrá
  que hacerse por provincia o departamento.
- **Deuda técnica pendiente (portuario):** `mongo_portuario.py` aún clasifica cualquier
  código 8000 como error de autenticación (`AUTH_ERROR_CODES = {18, 8000}`). Por eso un error
  general de Atlas aparece como "credenciales rechazadas". Tampoco elimina el `__context__` de
  la excepción original. No se modificó en esta fase. La corrección está en el cliente
  agrícola y debe replicarse en un cambio aparte.
- **Permisos del usuario (verificado):** `connectionStatus` con `showPrivileges`, un comando
  de lectura que no requiere privilegios de administración, devolvió para el usuario
  autenticado los roles `read@CultivoIca_BD` y `readAnyDatabase@admin`, **sin ninguna acción
  de escritura** (`insert`, `update`, `remove`, `createCollection`, `drop*`, `createIndex`…).
  Una escritura accidental sería rechazada por Atlas además de por el código. Riesgo
  residual: `readAnyDatabase` permite **leer todas las bases del clúster**, no solo
  `CultivoIca_BD`. Se recomienda limitarlo a `read@CultivoIca_BD`, rotar la contraseña y
  restringir Network Access al cerrar el proyecto.

## 12. Conclusiones para el informe

1. **Fragmentos materializados.** `enero_2026_*`, `febrero_2026_*` y `marzo_2026_*` son
   fragmentos horizontales **materializados** de las colecciones mensuales, definidos por
   `σ PROVINCIA = P`.
2. **Sin doble conteo.** Los 1755 registros provinciales **no se suman** a los 3736 registros
   mensuales: son los mismos documentos.
3. **Validación exitosa.** Completitud, disyunción, exclusividad y reconstrucción con
   `$unionWith` fueron **exitosas** para enero (169), febrero (666) y marzo (920). Las
   consultas de §9 y los resultados de §10 son la evidencia.
4. **Identidad verificada por dos vías.** Coinciden los `ObjectId` (169/169, 666/666, 920/920)
   y coincide el **contenido** sin `_id` como multiconjunto, tanto en el cliente como en el
   servidor (0 diferencias).
5. **Fragmentación lógica, no distribución física.** Todos los fragmentos están en la misma
   base, `CultivoIca_BD`, del mismo clúster (`cluster0`: un único replica set de 3 nodos, sin `mongos`, verificado con `hello`). Esto demuestra
   el diseño y la validación de una fragmentación horizontal, pero **no** implica distribución
   física entre servidores ni sharding de MongoDB. Las réplicas del replica set contienen
   copias completas, no fragmentos.
6. **Posibles duplicados entre mayo y junio.** Las 7 líneas (certificados 20160–20165) son
   **posibles duplicados, no duplicados confirmados**. **No se eliminarán automáticamente**:
   la fuente es de solo lectura y el criterio debe acordarse con el administrador. El
   adaptador podrá marcarlas para evitar el doble conteo en las estadísticas.
7. **Rendimiento ≠ producción.** El rendimiento certificado (t/ha) multiplicado por el área es,
   como mucho, una **producción potencial certificada**. **No representa producción efectiva**.
8. **Filtrar por departamento.** Las estadísticas de Ica deben filtrar
   `DEPARTAMENTO = "ICA"` (2926 de 3736), porque `junio_2026` incluye 810 registros de otros
   15 departamentos.
9. **Coordenadas insuficientes.** Solo 154 de 3736 registros (4 %) tienen latitud y longitud,
   y 3 son imposibles. **No son suficientes** para ser el mecanismo principal de relación con
   los puertos. La relación debe hacerse por provincia o departamento, y las coordenadas solo
   pueden ser un complemento opcional.
10. **Solo lectura comprobada.** Durante la fase solo se ejecutaron `ping`, `buildInfo`,
    `connectionStatus`, `listCollections`, `count`/`estimatedDocumentCount`, `find` y
    `aggregate` sin `$out` ni `$merge`. No hubo escrituras, y el usuario no tiene privilegios
    de escritura (§11).
