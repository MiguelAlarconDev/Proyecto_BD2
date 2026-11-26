"""Inspección de solo lectura de la colección MongoDB portuaria.

Uso (desde la raíz del repositorio, con el entorno virtual activo):

    python -m backend.scripts.inspect_mongo_portuario
    python -m backend.scripts.inspect_mongo_portuario --samples 5 --json reporte.json

Lee la configuración de MONGODB_PORTUARIO_URI / _DATABASE / _COLLECTION (.env).
Solo ejecuta operaciones de lectura: ping, listCollections (filtrado a la
colección del proyecto), count, find y aggregate. Nunca imprime credenciales y
no exporta el dataset completo: el JSON opcional contiene solo el resumen.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterable

from bson import Decimal128, ObjectId
from bson.int64 import Int64

from backend.app.core.config import Settings
from backend.app.database.mongo_portuario import MongoPortuarioClient, MongoPortuarioError

MAX_DOCS_FULL_SCAN = 50_000
DEFAULT_CATEGORICAL_LIMIT = 30
PERIOD_FIELD_RE = re.compile(r"fecha|anio|año|year|periodo|period", re.IGNORECASE)
LAT_FIELD_RE = re.compile(r"^lat", re.IGNORECASE)
LON_FIELD_RE = re.compile(r"^(lon|lng)", re.IGNORECASE)
ID_FIELD_RE = re.compile(r"^(id_|codigo|cod_)|(_id|_codigo)$", re.IGNORECASE)
# Textos usados en el dataset como "sin dato" en lugar de null
PLACEHOLDER_VALUES = {
    "-", "información no disponible", "informacion no disponible",
    "sin información", "sin informacion", "por definir", "n/a", "na", "s/d",
}
# Rango geográfico aproximado del Perú (incluye mar territorial cercano)
PERU_LAT = (-18.6, 0.2)
PERU_LON = (-81.5, -68.5)


# --------------------------------------------------------------------- tipos
def bson_type_name(value: Any) -> str:
    """Nombre de tipo BSON aproximado desde el valor decodificado en Python."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, Int64):
        return "long"
    if isinstance(value, int):
        return "int" if -(2**31) <= value < 2**31 else "long"
    if isinstance(value, float):
        return "double"
    if isinstance(value, (Decimal128, Decimal)):
        return "decimal"
    if isinstance(value, str):
        return "string"
    if isinstance(value, datetime):
        return "date"
    if isinstance(value, ObjectId):
        return "objectId"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


def value_shape(text: str) -> str:
    """Patrón de formato de un texto: dígitos -> 9, letras -> A."""
    return re.sub(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]", "A", re.sub(r"\d", "9", text))


def iter_fields(doc: dict[str, Any], prefix: str = "") -> Iterable[tuple[str, Any]]:
    """Recorre campos, incluidos subdocumentos (a.b) y elementos de arreglos (a[])."""
    for key, value in doc.items():
        path = f"{prefix}{key}"
        yield path, value
        if isinstance(value, dict):
            yield from iter_fields(value, f"{path}.")
        elif isinstance(value, list):
            for item in value:
                yield f"{path}[]", item
                if isinstance(item, dict):
                    yield from iter_fields(item, f"{path}[].")


def _hashable(value: Any) -> Any:
    if isinstance(value, dict):
        return tuple(sorted((k, _hashable(v)) for k, v in value.items()))
    if isinstance(value, list):
        return tuple(_hashable(v) for v in value)
    return value


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, Decimal128):
        return float(value.to_decimal())
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return None
    return None


# ------------------------------------------------------------------ análisis
def analyze_documents(
    docs: list[dict[str, Any]], categorical_limit: int = DEFAULT_CATEGORICAL_LIMIT
) -> dict[str, Any]:
    """Analiza una lista de documentos y devuelve un resumen serializable."""
    total = len(docs)
    present: Counter[str] = Counter()
    types: dict[str, Counter[str]] = defaultdict(Counter)
    nulls: Counter[str] = Counter()
    empty_strings: Counter[str] = Counter()
    padded_strings: Counter[str] = Counter()
    values: dict[str, Counter[Any]] = defaultdict(Counter)
    shapes: dict[str, Counter[str]] = defaultdict(Counter)
    top_level: list[str] = []

    for doc in docs:
        seen_in_doc: set[str] = set()
        for key in doc:
            if key not in top_level:
                top_level.append(key)
        for path, value in iter_fields(doc):
            if path not in seen_in_doc:
                present[path] += 1
                seen_in_doc.add(path)
            types[path][bson_type_name(value)] += 1
            if value is None:
                nulls[path] += 1
            elif isinstance(value, str):
                if value.strip() == "":
                    empty_strings[path] += 1
                elif value != value.strip():
                    padded_strings[path] += 1
                shapes[path][value_shape(value)] += 1
            if not isinstance(value, (dict, list)):
                values[path][_hashable(value)] += 1

    fields: dict[str, Any] = {}
    for path in sorted(present, key=lambda p: (top_level.index(p.split(".")[0].split("[")[0])
                                                if p.split(".")[0].split("[")[0] in top_level
                                                else 10**6, p)):
        distinct = len(values[path])
        nums = [f for f in (_to_float(v) for v in values[path]) if f is not None]
        info: dict[str, Any] = {
            "present": present[path],
            "missing": total - present[path] if "[]" not in path and "." not in path else None,
            "types": dict(types[path]),
            "inconsistent_types": len(set(types[path]) - {"null"}) > 1,
            "nulls": nulls[path],
            "empty_strings": empty_strings[path],
            "padded_strings": padded_strings[path],
            "distinct": distinct,
            "unique_per_doc": distinct == total and present[path] == total,
        }
        if nums:
            info["min"] = min(nums)
            info["max"] = max(nums)
        if shapes[path]:
            info["string_formats"] = dict(shapes[path].most_common(5))
        if 0 < distinct <= categorical_limit:
            info["values"] = {str(k): n for k, n in values[path].most_common()}
        fields[path] = info

    for path, info in fields.items():
        if "." in path or "[]" in path:
            continue
        info["required_de_facto"] = (
            info["missing"] == 0 and info["nulls"] == 0 and info["empty_strings"] == 0
        )

    placeholders = {
        path: {
            str(k): n for k, n in values[path].items()
            if isinstance(k, str) and k.strip().lower() in PLACEHOLDER_VALUES
        }
        for path in values
    }
    period_fields = analyze_periods(docs, fields)
    return {
        "total_documents": total,
        "top_level_fields": top_level,
        "fields": fields,
        "duplicates": find_duplicates(docs),
        "candidate_ids": [
            p for p, i in fields.items()
            if i["unique_per_doc"] or (ID_FIELD_RE.search(p) and p != "_id")
        ],
        "period_fields": period_fields,
        "by_period": analyze_by_period(docs, next(iter(period_fields), None), fields),
        "placeholder_values": {k: v for k, v in placeholders.items() if v},
        "coordinates": analyze_coordinates(docs, fields),
        "nested_fields": [p for p, i in fields.items() if {"object", "array"} & set(i["types"])],
    }


def find_duplicates(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Duplicados exactos (ignorando _id) y por campos identificadores."""
    full: Counter[Any] = Counter(
        _hashable({k: v for k, v in d.items() if k != "_id"}) for d in docs
    )
    result: dict[str, Any] = {
        "exact_ignoring__id": sum(n - 1 for n in full.values() if n > 1),
        "by_field": {},
    }
    keys = {k for d in docs for k in d} - {"_id"}
    for key in sorted(keys):
        if not ID_FIELD_RE.search(key):
            continue
        counter = Counter(_hashable(d.get(key)) for d in docs if key in d)
        if len(counter) >= 0.5 * len(docs):  # solo campos casi-únicos
            dups = {str(k): n for k, n in counter.items() if n > 1}
            result["by_field"][key] = {
                "duplicated_values": len(dups),
                "examples": dict(list(dups.items())[:10]),
            }
    return result


def analyze_periods(docs: list[dict[str, Any]], fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path in fields:
        if "." in path or "[]" in path or not PERIOD_FIELD_RE.search(path):
            continue
        counter = Counter(str(d.get(path)) for d in docs if path in d)
        years: Counter[str] = Counter()
        for value, n in counter.items():
            if re.fullmatch(r"(19|20)\d{6}", value):  # AAAAMMDD
                years[value[:4]] += n
                continue
            for year in re.findall(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", value):
                years[year] += n
        out[path] = {
            "distinct_values": dict(sorted(counter.items())[:50]),
            "years_detected": dict(sorted(years.items())),
        }
    return out


def analyze_by_period(
    docs: list[dict[str, Any]], period: str | None, fields: dict[str, Any]
) -> dict[str, Any]:
    """Conteos y nulos por periodo, y duplicados de identificadores DENTRO de cada
    periodo (un mismo terminal puede repetirse legítimamente entre periodos)."""
    if period is None:
        return {}
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in docs:
        groups[str(d.get(period))].append(d)
    top = [p for p in fields if "." not in p and "[]" not in p]
    nullable = [p for p in top if fields[p]["nulls"]]
    id_fields = [
        p for p in top
        if p != "_id" and ID_FIELD_RE.search(p) and fields[p]["distinct"] > 0.1 * len(docs)
    ]
    out: dict[str, Any] = {}
    for key in sorted(groups):
        group = groups[key]
        dups: dict[str, Any] = {}
        for f in id_fields:
            counter = Counter(_hashable(d.get(f)) for d in group)
            repeated = {str(k): n for k, n in counter.items() if n > 1}
            if repeated:
                dups[f] = repeated
        out[key] = {
            "documents": len(group),
            "nulls": {f: sum(d.get(f) is None for d in group) for f in nullable},
            "duplicated_ids_within_period": dups,
        }
    return out


def analyze_coordinates(docs: list[dict[str, Any]], fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path in fields:
        if "." in path or "[]" in path:
            continue
        rng = PERU_LAT if LAT_FIELD_RE.search(path) else PERU_LON if LON_FIELD_RE.search(path) else None
        if rng is None:
            continue
        nums, unparsable, zeros, outside = [], 0, 0, 0
        for d in docs:
            if path not in d or d[path] is None or d[path] == "":
                continue
            f = _to_float(d[path])
            if f is None:
                unparsable += 1
                continue
            nums.append(f)
            zeros += f == 0
            outside += not (rng[0] <= f <= rng[1])
        out[path] = {
            "types": fields[path]["types"],
            "numeric": len(nums),
            "unparsable": unparsable,
            "zeros": zeros,
            "outside_peru_range": outside,
            "min": min(nums) if nums else None,
            "max": max(nums) if nums else None,
            "expected_range": rng,
        }
    return out


def pick_representatives(
    docs: list[dict[str, Any]], summary: dict[str, Any], n: int
) -> list[dict[str, Any]]:
    """Elige documentos variados: un periodo distinto por documento si es posible."""
    chosen: list[dict[str, Any]] = []
    period = next(iter(summary["period_fields"]), None)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in docs:
        groups[str(d.get(period)) if period else ""].append(d)
    # Recorre los grupos en orden, tomando un documento por grupo y variando el índice
    for i, key in enumerate(sorted(groups)):
        if len(chosen) >= n:
            break
        group = groups[key]
        chosen.append(group[(i * 7) % len(group)])
    step = max(1, len(docs) // max(1, n))
    idx = 0
    while len(chosen) < min(n, len(docs)):
        if docs[idx] not in chosen:
            chosen.append(docs[idx])
        idx = (idx + step) % len(docs)
    return chosen


# ------------------------------------------------------------- servidor
def server_side_types(collection: Any, client: MongoPortuarioClient) -> dict[str, dict[str, int]]:
    """Tipos BSON exactos de los campos de primer nivel usando $type en el servidor."""
    pipeline = [
        {"$project": {"kv": {"$objectToArray": "$$ROOT"}}},
        {"$unwind": "$kv"},
        {"$group": {"_id": {"k": "$kv.k", "t": {"$type": "$kv.v"}}, "n": {"$sum": 1}}},
    ]
    result: dict[str, dict[str, int]] = defaultdict(dict)
    for row in client.run(lambda: list(collection.aggregate(pipeline))):
        result[row["_id"]["k"]][row["_id"]["t"]] = row["n"]
    return dict(result)


def _jsonable(value: Any) -> Any:
    if isinstance(value, (ObjectId, Decimal128, datetime)):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _host_from_uri(uri: str) -> str:
    match = re.search(r"@([^/?]+)", uri)
    return match.group(1) if match else "(desconocido)"


# ------------------------------------------------------------------ salida
def print_report(meta: dict[str, Any], summary: dict[str, Any], samples: list[dict]) -> None:
    p = print
    p("=" * 78)
    p("INSPECCIÓN MONGODB PORTUARIO (solo lectura)")
    p("=" * 78)
    for k, v in meta.items():
        p(f"{k:<28}: {v}")
    p(f"{'documentos analizados':<28}: {summary['total_documents']}")

    p("\n--- DICCIONARIO DE CAMPOS ---")
    header = f"{'campo':<22}{'tipos BSON (servidor)':<26}{'pres.':>6}{'falt.':>6}{'null':>6}{'vacío':>6}{'distinct':>9}  oblig."
    p(header)
    p("-" * len(header))
    for path, i in summary["fields"].items():
        server = summary.get("server_types", {}).get(path)
        t = ",".join(f"{k}:{v}" for k, v in (server or i["types"]).items())
        p(f"{path:<22}{t:<26}{i['present']:>6}{(i['missing'] if i['missing'] is not None else '-'):>6}"
          f"{i['nulls']:>6}{i['empty_strings']:>6}{i['distinct']:>9}  "
          f"{'sí' if i.get('required_de_facto') else 'no'}")

    p("\n--- TIPOS INCONSISTENTES ---")
    incons = {k: i["types"] for k, i in summary["fields"].items() if i["inconsistent_types"]}
    p(json.dumps(incons, ensure_ascii=False, indent=2) if incons else "ninguno")

    p("\n--- ESPACIOS AL INICIO/FINAL EN TEXTO ---")
    padded = {k: i["padded_strings"] for k, i in summary["fields"].items() if i["padded_strings"]}
    p(json.dumps(padded, ensure_ascii=False) if padded else "ninguno")

    p("\n--- RANGOS NUMÉRICOS ---")
    for k, i in summary["fields"].items():
        if "min" in i and "string" not in i["types"]:
            p(f"{k:<22} min={i['min']}  max={i['max']}")

    p("\n--- FORMATOS DE TEXTO (9=dígito, A=letra) ---")
    for k, i in summary["fields"].items():
        if "string_formats" in i and i["distinct"] > DEFAULT_CATEGORICAL_LIMIT:
            p(f"{k:<22} {i['string_formats']}")

    p("\n--- VALORES DE CAMPOS CATEGÓRICOS (≤ límite de distintos) ---")
    for k, i in summary["fields"].items():
        if "values" in i:
            p(f"{k}: {i['values']}")

    p("\n--- PERIODOS ---")
    p(json.dumps(summary["period_fields"], ensure_ascii=False, indent=2))
    p("\n--- ANÁLISIS POR PERIODO (nulos y duplicados de identificadores) ---")
    p(json.dumps(summary["by_period"], ensure_ascii=False, indent=2))
    p("\n--- MARCADORES DE 'SIN DATO' EN TEXTO ---")
    p(json.dumps(summary["placeholder_values"], ensure_ascii=False, indent=2))
    p("\n--- COORDENADAS ---")
    p(json.dumps(summary["coordinates"], ensure_ascii=False, indent=2))
    p("\n--- IDENTIFICADORES CANDIDATOS ---")
    p(", ".join(summary["candidate_ids"]) or "ninguno")
    p("\n--- DUPLICADOS ---")
    p(json.dumps(summary["duplicates"], ensure_ascii=False, indent=2))
    p("\n--- CAMPOS ANIDADOS / ARREGLOS ---")
    p(", ".join(summary["nested_fields"]) or "ninguno")

    p(f"\n--- {len(samples)} DOCUMENTOS REPRESENTATIVOS ---")
    for doc in samples:
        p(json.dumps(_jsonable(doc), ensure_ascii=False, indent=2))


# -------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--samples", type=int, default=4, help="documentos representativos (3-5)")
    parser.add_argument("--categorical-limit", type=int, default=DEFAULT_CATEGORICAL_LIMIT)
    parser.add_argument("--json", metavar="RUTA", help="guardar el resumen (no el dataset) en JSON")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # consola Windows (cp1252) -> UTF-8
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    settings = Settings()
    client = MongoPortuarioClient.from_settings(settings)
    if not client.is_configured:
        print(f"ERROR: faltan variables: {', '.join(client.missing_settings)}", file=sys.stderr)
        return 2

    try:
        with client:
            client.ping()
            db = client.get_database()
            names = client.run(lambda: db.list_collection_names(filter={"name": client.collection_name}))
            if client.collection_name not in names:
                print(f"ERROR: la colección '{client.collection_name}' no existe.", file=sys.stderr)
                return 3
            col = client.get_collection()
            count = client.run(lambda: col.count_documents({}))
            if count <= MAX_DOCS_FULL_SCAN:
                docs = client.run(lambda: list(col.find({}).sort("_id", 1)))
                mode = "completo"
            else:
                docs = client.run(lambda: list(col.aggregate([{"$sample": {"size": MAX_DOCS_FULL_SCAN}}])))
                mode = f"muestra aleatoria de {MAX_DOCS_FULL_SCAN}"
            summary = analyze_documents(docs, args.categorical_limit)
            summary["server_types"] = server_side_types(col, client)
    except MongoPortuarioError as exc:
        print(f"ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1

    meta = {
        "host": _host_from_uri(settings.mongodb_portuario_uri),
        "base de datos": client.database_name,
        "colección": client.collection_name,
        "ping": "ok",
        "lectura": "ok (find/aggregate)",
        "count_documents": count,
        "modo de análisis": mode,
        "fecha de inspección": datetime.now().isoformat(timespec="seconds"),
    }
    samples = pick_representatives(docs, summary, max(1, args.samples))
    print_report(meta, summary, samples)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(_jsonable({"meta": meta, "summary": summary, "samples": samples}),
                      fh, ensure_ascii=False, indent=2, default=str)
        print(f"\nResumen JSON guardado en: {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
