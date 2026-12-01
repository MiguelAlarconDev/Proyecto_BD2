"""Inspección de solo lectura de MongoDB Atlas agrícola (CultivoIca_BD).

Uso (desde la raíz del repositorio, con el entorno virtual activo):

    python -m backend.scripts.inspect_mongo_agricola
    python -m backend.scripts.inspect_mongo_agricola --samples 3 --json reporte.json

Hace, en este orden:
1. ping y listado de colecciones (clasificadas en mensuales, provinciales y desconocidas);
2. conteo exacto por colección;
3. perfil de esquema por colección mensual (campos, tipos BSON, nulos, textos "NULL",
   formatos de fechas, números y coordenadas) y diferencias entre meses;
4. posibles claves de negocio y duplicados, SOLO sobre las colecciones mensuales
   (los fragmentos son copias derivadas: sumarlos duplicaría el conteo);
5. validación de la fragmentación horizontal por provincia (exclusividad,
   disyunción, completitud y reconstrucción con $unionWith).

Solo ejecuta ping, listCollections, count, find y aggregate (sin $out/$merge).
Nunca imprime credenciales. Los ejemplos muestran solo campos agrícolas relevantes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from bson import json_util

from backend.app.core.config import Settings
from backend.app.database.mongo_agricola import (
    PROVINCES,
    MongoAgricolaClient,
    MongoAgricolaError,
    group_collections,
)
from backend.scripts.inspect_mongo_portuario import (
    _host_from_uri,
    _jsonable,
    bson_type_name,
    server_side_types,
    value_shape,
)

PROVINCE_FIELD = "PROVINCIA"
RELEVANT_FIELDS: tuple[str, ...] = (
    "AÑO CERTIFICACION", "AÑO SOLICITUD", "COD LUGAR PROD", "COD. CER LUGAR",
    "N° CERTIFICADO", "CULTIVO", "DESCRIPCIÓN CULTIVO", "NOMBRE CIENTIFICO",
    "DEPARTAMENTO", "PROVINCIA", "DISTRITO", "SECTOR", "VALLE", "AREA SOLICITADA",
    "AREA TOTAL (HA)", "AREA CERTIFICAR (HA)", "RENDIMIENTO (t/ha)",
    "RENDIMIENTO CERTIFICADO", "RENDIMIENTO SOLICITUD", "LATITUD", "LONGITUD",
    "FECHA EMISION", "FECHA SOLICITUD", "ESTADO CERTIFICADO", "ESTADO EXPEDIENTE",
)
NUMERIC_FIELDS: tuple[str, ...] = (
    "AREA SOLICITADA", "AREA TOTAL (HA)", "AREA CERTIFICAR (HA)", "RENDIMIENTO (t/ha)",
    "RENDIMIENTO CERTIFICADO", "RENDIMIENTO SOLICITUD", "AÑO CERTIFICACION", "AÑO SOLICITUD",
)
COORDINATE_FIELDS = {"LATITUD": "lat", "LONGITUD": "lon"}
DATE_FIELD_RE = re.compile(r"^(FECHA|FEC\b|FEC\.)", re.IGNORECASE)
CATEGORICAL_FIELDS: tuple[str, ...] = (
    "DEPARTAMENTO", "PROVINCIA", "SEDE", "VALLE", "CULTIVO", "TIPO PROD", "N° DOCUMENTO",
    "ESTADO CERTIFICADO", "ESTADO EXPEDIENTE", "AÑO CERTIFICACION", "AÑO SOLICITUD",
    "MES SOLICITUD", "MES CERTIFICACION",
)
KEY_CANDIDATES: tuple[tuple[str, ...], ...] = (
    ("N° CERTIFICADO",), ("COD. CER LUGAR",), ("COD LUGAR PROD",), ("COD. SOLICITUD",),
    ("N° INSPECCION",), ("EXPEDIENTE",), ("N° CERTIFICADO", "COD LUGAR PROD"),
    ("COD. CER LUGAR", "COD LUGAR PROD"),
)
NULL_TEXTS = {"null", "none", "nan", "n/a", "-"}
ICA_LAT, ICA_LON = (-15.6, -12.9), (-76.5, -74.1)
PERU_LAT, PERU_LON = (-18.6, 0.2), (-81.5, -68.5)
MONTH_ABBR = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7,
              "ago": 8, "set": 9, "sep": 9, "oct": 10, "nov": 11, "dic": 12}
DECIMAL_RE = re.compile(r"^-?\d+(\.\d+)?$")
COMMA_DECIMAL_RE = re.compile(r"^-?\d+,\d+$")
SCIENTIFIC_RE = re.compile(r"^-?\d+(\.\d+)?E[+-]?\d+$", re.IGNORECASE)


# ------------------------------------------------------------ utilidades
def canonical_key(doc: Mapping[str, Any]) -> str:
    """Representación canónica del CONTENIDO (sin ``_id``), conservando tipos BSON.

    Las claves se ordenan, así que el orden de los campos no altera la comparación.
    """
    return json_util.dumps({k: v for k, v in doc.items() if k != "_id"}, sort_keys=True)


def is_null_text(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in NULL_TEXTS


def parse_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and (DECIMAL_RE.fullmatch(s := value.strip()) or SCIENTIFIC_RE.fullmatch(s)):
        return float(s)
    return None


def parse_date(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.strptime(value.strip(), "%d/%m/%Y")
        except ValueError:
            return None
    return None


def _project(doc: Mapping[str, Any], fields: Sequence[str]) -> dict[str, Any]:
    return {f: doc.get(f) for f in fields if f in doc}


# ---------------------------------------------------------- perfil esquema
def profile_documents(docs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Perfil de campos de primer nivel: presencia, tipos, nulos y formatos."""
    total = len(docs)
    order: list[str] = []
    present: Counter[str] = Counter()
    types: dict[str, Counter[str]] = defaultdict(Counter)
    nulls: Counter[str] = Counter()
    null_texts: dict[str, Counter[str]] = defaultdict(Counter)
    empty: Counter[str] = Counter()
    padded: Counter[str] = Counter()
    shapes: dict[str, Counter[str]] = defaultdict(Counter)
    distinct: dict[str, set[str]] = defaultdict(set)
    field_orders: Counter[tuple[str, ...]] = Counter()

    for doc in docs:
        field_orders[tuple(doc)] += 1
        for key, value in doc.items():
            if key not in order:
                order.append(key)
            present[key] += 1
            types[key][bson_type_name(value)] += 1
            if key != "_id":
                distinct[key].add(json_util.dumps(value))
            if value is None:
                nulls[key] += 1
            elif isinstance(value, str):
                if value.strip() == "":
                    empty[key] += 1
                elif value != value.strip():
                    padded[key] += 1
                if is_null_text(value):
                    null_texts[key][value] += 1
                else:
                    shapes[key][value_shape(value.strip())] += 1

    fields = {
        key: {
            "present": present[key],
            "missing": total - present[key],
            "types": dict(types[key]),
            "nulls": nulls[key],
            "null_texts": dict(null_texts[key]),
            "empty_strings": empty[key],
            "padded_strings": padded[key],
            "distinct": len(distinct[key]) if key != "_id" else present[key],
            "top_formats": dict(shapes[key].most_common(4)),
        }
        for key in order
    }
    return {
        "documents": total,
        "field_count": len(order),
        "fields_in_order": order,
        "field_orders": len(field_orders),
        "fields": fields,
    }


def schema_differences(profiles: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Compara campos, orden y tipos de cada colección con la primera (referencia)."""
    names = list(profiles)
    if not names:
        return {}
    ref_name = names[0]
    ref = profiles[ref_name]
    ref_fields = set(ref["fields_in_order"])
    diffs: dict[str, Any] = {}
    for name in names[1:]:
        prof = profiles[name]
        fields = set(prof["fields_in_order"])
        type_changes = {
            f: {"referencia": sorted(ref["fields"][f]["types"]), name: sorted(prof["fields"][f]["types"])}
            for f in sorted(fields & ref_fields)
            if set(ref["fields"][f]["types"]) != set(prof["fields"][f]["types"])
        }
        diffs[name] = {
            "campos_faltantes": sorted(ref_fields - fields),
            "campos_adicionales": sorted(fields - ref_fields),
            "mismo_orden": prof["fields_in_order"] == ref["fields_in_order"],
            "tipos_distintos": type_changes,
        }
    return {"referencia": ref_name, "comparaciones": diffs,
            "esquema_identico": all(not d["campos_faltantes"] and not d["campos_adicionales"]
                                    and not d["tipos_distintos"] for d in diffs.values())}


def analyze_numbers(docs: Sequence[Mapping[str, Any]], fields: Sequence[str] = NUMERIC_FIELDS) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in fields:
        vals = [d[f] for d in docs if f in d]
        nums, bad = [], Counter()
        stats = Counter()
        for v in vals:
            if v is None or is_null_text(v) or (isinstance(v, str) and not v.strip()):
                stats["sin_dato"] += 1
                continue
            if isinstance(v, str) and COMMA_DECIMAL_RE.fullmatch(v.strip()):
                stats["coma_decimal"] += 1
            if isinstance(v, str) and SCIENTIFIC_RE.fullmatch(v.strip()):
                stats["notacion_cientifica"] += 1
            n = parse_number(v)
            if n is None:
                bad[str(v)] += 1
            else:
                nums.append(n)
                stats["ceros"] += n == 0
                stats["negativos"] += n < 0
        out[f] = {
            "numericos": len(nums), **{k: stats[k] for k in ("sin_dato", "ceros", "negativos",
                                                             "coma_decimal", "notacion_cientifica")},
            "no_numericos": dict(bad.most_common(5)),
            "min": min(nums) if nums else None,
            "max": max(nums) if nums else None,
        }
    return out


def analyze_dates(docs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    fields = sorted({k for d in docs for k in d if DATE_FIELD_RE.match(k)})
    out: dict[str, Any] = {}
    for f in fields:
        parsed, shapes, bad, sin_dato = [], Counter(), Counter(), 0
        for d in docs:
            v = d.get(f)
            if v is None or is_null_text(v) or (isinstance(v, str) and not v.strip()):
                sin_dato += 1
                continue
            shapes[value_shape(str(v).strip())] += 1
            p = parse_date(v)
            if p is None:
                bad[str(v)] += 1
            else:
                parsed.append(p)
        out[f] = {
            "formatos": dict(shapes.most_common(4)),
            "validas_dd_mm_aaaa": len(parsed),
            "sin_dato": sin_dato,
            "invalidas": dict(bad.most_common(5)),
            "min": min(parsed).date().isoformat() if parsed else None,
            "max": max(parsed).date().isoformat() if parsed else None,
        }
    return out


def analyze_coordinates(docs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f, axis in COORDINATE_FIELDS.items():
        ica, peru = (ICA_LAT, PERU_LAT) if axis == "lat" else (ICA_LON, PERU_LON)
        nums, sin_dato, bad = [], 0, Counter()
        for d in docs:
            v = d.get(f)
            if v is None or is_null_text(v) or (isinstance(v, str) and not v.strip()):
                sin_dato += 1
                continue
            n = parse_number(v)
            if n is None:
                bad[value_shape(str(v))] += 1
            else:
                nums.append(n)
        out[f] = {
            "numericas": len(nums),
            "sin_dato": sin_dato,
            "no_numericas_por_formato": dict(bad.most_common(5)),
            "dentro_de_ica": sum(ica[0] <= n <= ica[1] for n in nums),
            "dentro_de_peru": sum(peru[0] <= n <= peru[1] for n in nums),
            "ceros": sum(n == 0 for n in nums),
            "min": min(nums) if nums else None,
            "max": max(nums) if nums else None,
        }
    both = sum(
        parse_number(d.get("LATITUD")) is not None and parse_number(d.get("LONGITUD")) is not None
        for d in docs
    )
    out["documentos_con_par_lat_lon"] = both
    return out


def categorical_values(docs: Sequence[Mapping[str, Any]], fields: Sequence[str] = CATEGORICAL_FIELDS,
                       limit: int = 15) -> dict[str, Any]:
    out = {}
    for f in fields:
        counter = Counter(str(d.get(f)) for d in docs if f in d)
        out[f] = {"distintos": len(counter), "top": dict(counter.most_common(limit))}
    return out


def month_consistency(monthly: Mapping[str, Sequence[Mapping[str, Any]]],
                      month_numbers: Mapping[str, int]) -> dict[str, Any]:
    """Qué atributo explica la partición mensual: mes de FECHA EMISION o MES CERTIFICACION."""
    out = {}
    for name, docs in monthly.items():
        m = month_numbers[name]
        emision = sum((p := parse_date(d.get("FECHA EMISION"))) is not None and p.month == m for d in docs)
        mes_cert = sum(MONTH_ABBR.get(str(d.get("MES CERTIFICACION", "")).strip().lower()[:3]) == m
                       for d in docs)
        out[name] = {"documentos": len(docs), "fecha_emision_en_el_mes": emision,
                     "mes_certificacion_coincide": mes_cert}
    return out


def business_keys(monthly: Mapping[str, Sequence[Mapping[str, Any]]],
                  candidates: Sequence[tuple[str, ...]] = KEY_CANDIDATES) -> dict[str, Any]:
    """Unicidad de claves candidatas en el conjunto lógico (solo colecciones mensuales)."""
    all_docs = [(name, d) for name, docs in monthly.items() for d in docs]
    out: dict[str, Any] = {}
    for fields in candidates:
        values = Counter()
        months_by_value: dict[tuple, set[str]] = defaultdict(set)
        for name, d in all_docs:
            key = tuple(str(d.get(f)) for f in fields)
            if any(is_null_text(v) or v in ("", "None") for v in key):
                continue
            values[key] += 1
            months_by_value[key].add(name)
        within = sum(1 for k, n in values.items() if n > 1 and len(months_by_value[k]) == 1)
        across = sum(1 for k in values if len(months_by_value[k]) > 1)
        out[" + ".join(fields)] = {
            "documentos_con_valor": sum(values.values()),
            "valores_distintos": len(values),
            "valores_repetidos": sum(1 for n in values.values() if n > 1),
            "repetidos_solo_dentro_de_un_mes": within,
            "repetidos_entre_meses": across,
            "max_repeticiones": max(values.values(), default=0),
            "unica": bool(values) and all(n == 1 for n in values.values()),
        }
    return out


def content_duplicates(docs: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counter = Counter(canonical_key(d) for d in docs)
    return {"documentos": len(docs), "contenidos_distintos": len(counter),
            "documentos_repetidos_sobrantes": sum(n - 1 for n in counter.values() if n > 1)}


# --------------------------------------------------- fragmentación horizontal
def validate_fragmentation(
    original: Sequence[Mapping[str, Any]],
    fragments: Mapping[str, Sequence[Mapping[str, Any]]],
    reconstructed: Sequence[Mapping[str, Any]] | None = None,
    *,
    province_field: str = PROVINCE_FIELD,
) -> dict[str, Any]:
    """Valida una fragmentación horizontal comparando CONTENIDO (multiconjuntos).

    ``fragments`` va de provincia a documentos. ``reconstructed`` es el resultado de
    unir los fragmentos (p. ej. con ``$unionWith``); si es ``None`` se concatena aquí.
    No asume que los ``_id`` se conserven entre colecciones.
    """
    if reconstructed is None:
        reconstructed = [d for docs in fragments.values() for d in docs]
    orig = Counter(canonical_key(d) for d in original)
    recon = Counter(canonical_key(d) for d in reconstructed)
    missing = orig - recon  # en el original y no en la reconstrucción (con multiplicidad)
    extra = recon - orig    # sobrantes en la reconstrucción (incluye duplicados de más)

    # Exclusividad: cada fragmento solo contiene su provincia (comparación exacta)
    foreign = {
        prov: dict(Counter(str(d.get(province_field)) for d in docs if d.get(province_field) != prov))
        for prov, docs in fragments.items()
    }
    # Disyunción: un mismo contenido no debe aparecer en dos fragmentos
    owners: dict[str, set[str]] = defaultdict(set)
    for prov, docs in fragments.items():
        for d in docs:
            owners[canonical_key(d)].add(prov)
    overlapping = {k: sorted(v) for k, v in owners.items() if len(v) > 1}

    # Completitud por predicado: provincias del original vs. fragmentos existentes
    orig_by_prov = Counter(str(d.get(province_field)) for d in original)
    frag_counts = {prov: len(docs) for prov, docs in fragments.items()}
    uncovered = {p: n for p, n in orig_by_prov.items() if p not in fragments}

    orig_ids = {d.get("_id") for d in original if "_id" in d}
    frag_ids = [d.get("_id") for docs in fragments.values() for d in docs if "_id" in d]

    def describe(counter: Counter[str]) -> list[dict[str, Any]]:
        out = []
        for key, n in list(counter.items())[:5]:
            doc = json_util.loads(key)
            out.append({"veces": n, **_project(doc, ("N° CERTIFICADO", "COD LUGAR PROD", province_field))})
        return out

    result = {
        "conteo_original": len(original),
        "conteo_por_fragmento": frag_counts,
        "suma_fragmentos": sum(frag_counts.values()),
        "conteo_reconstruido": len(reconstructed),
        "conteo_coincide": len(original) == sum(frag_counts.values()),
        "provincias_en_original": dict(sorted(orig_by_prov.items())),
        "provincias_sin_fragmento": uncovered,
        "documentos_ajenos_por_fragmento": {p: v for p, v in foreign.items() if v},
        "contenidos_en_varios_fragmentos": len(overlapping),
        "faltantes_en_reconstruccion": sum(missing.values()),
        "sobrantes_en_reconstruccion": sum(extra.values()),
        "ejemplos_faltantes": describe(missing),
        "ejemplos_sobrantes": describe(extra),
        "duplicados_contenido_original": sum(n - 1 for n in orig.values() if n > 1),
        "_id_compartidos_con_original": sum(i in orig_ids for i in frag_ids),
    }
    result["exclusividad"] = not result["documentos_ajenos_por_fragmento"]
    result["disyuncion"] = result["contenidos_en_varios_fragmentos"] == 0
    result["completitud"] = result["faltantes_en_reconstruccion"] == 0 and not uncovered
    result["reconstruccion_equivalente"] = (
        result["faltantes_en_reconstruccion"] == 0 and result["sobrantes_en_reconstruccion"] == 0
    )
    return result


def union_pipeline(fragment_names: Sequence[str]) -> list[dict[str, Any]]:
    """Pipeline (sobre el primer fragmento) que reconstruye la colección lógica."""
    return [{"$unionWith": {"coll": name}} for name in fragment_names[1:]]


def server_diff_pipeline(fragment_names: Sequence[str]) -> list[dict[str, Any]]:
    """Pipeline (sobre la colección mensual) que compara contenido SIN ``_id`` en el
    servidor y devuelve solo los contenidos cuya multiplicidad difiere."""
    def tag(source: str) -> dict[str, Any]:
        return {"$replaceWith": {"doc": {"$unsetField": {"field": "_id", "input": "$$ROOT"}},
                                 "src": source}}
    pipeline: list[dict[str, Any]] = [tag("mensual")]
    for name in fragment_names:
        pipeline.append({"$unionWith": {"coll": name, "pipeline": [tag(name)]}})
    pipeline += [
        {"$group": {
            "_id": "$doc",
            "n_mensual": {"$sum": {"$cond": [{"$eq": ["$src", "mensual"]}, 1, 0]}},
            "n_fragmentos": {"$sum": {"$cond": [{"$eq": ["$src", "mensual"]}, 0, 1]}},
            "fragmentos": {"$addToSet": "$src"},
        }},
        {"$match": {"$expr": {"$or": [
            {"$ne": ["$n_mensual", "$n_fragmentos"]},
            {"$gt": [{"$size": "$fragmentos"}, 2]},  # mensual + más de un fragmento
        ]}}},
        {"$project": {"_id": 0, "n_mensual": 1, "n_fragmentos": 1, "fragmentos": 1,
                      "N° CERTIFICADO": "$_id.N° CERTIFICADO", "PROVINCIA": "$_id.PROVINCIA"}},
    ]
    return pipeline


def exclusivity_pipeline() -> list[dict[str, Any]]:
    return [{"$group": {"_id": f"${PROVINCE_FIELD}", "n": {"$sum": 1}}}, {"$sort": {"_id": 1}}]


# -------------------------------------------------------------- ejecución
def inspect(client: MongoAgricolaClient, samples: int = 1) -> dict[str, Any]:
    client.ping()
    names = client.list_collection_names()
    groups = group_collections(names)
    counts = {n: client.count_documents(n) for n in names}

    monthly_names = [i.name for i in groups["mensuales"]]
    monthly = {n: client.find(n, sort=[("_id", 1)]) for n in monthly_names}
    profiles = {n: profile_documents(docs) for n, docs in monthly.items()}
    for n in monthly_names:
        profiles[n]["server_types"] = server_side_types(client.get_collection(n), client)
    logical = [d for docs in monthly.values() for d in docs]  # sin fragmentos

    fragmentation: dict[str, Any] = {}
    for period, infos in groups["provinciales"].items():
        frag_names = [i.name for i in infos]
        frag_docs = {i.province: client.find(i.name, sort=[("_id", 1)]) for i in infos}
        reconstructed = client.aggregate(frag_names[0], union_pipeline(frag_names))
        original = monthly.get(period) or client.find(period, sort=[("_id", 1)])
        result = validate_fragmentation(original, frag_docs, reconstructed)
        result["exclusividad_servidor"] = {
            i.province: {str(r["_id"]): r["n"] for r in client.aggregate(i.name, exclusivity_pipeline())}
            for i in infos
        }
        server_diff = client.aggregate(period, server_diff_pipeline(frag_names))
        result["diferencias_servidor"] = len(server_diff)
        result["ejemplos_diferencias_servidor"] = server_diff[:5]
        result["fragmentos"] = frag_names
        fragmentation[period] = result

    sample_docs = [
        {"coleccion": n, **_project(docs[(j * len(docs)) // samples], RELEVANT_FIELDS)}
        for n, docs in monthly.items() if docs
        for j in range(min(max(0, samples), len(docs)))
    ]

    return {
        "colecciones": {
            "total": len(names),
            "mensuales": monthly_names,
            "provinciales": {p: [i.name for i in v] for p, v in groups["provinciales"].items()},
            "desconocidas": groups["desconocidas"],
        },
        "conteos": counts,
        "total_logico_mensual": sum(counts[n] for n in monthly_names),
        "total_fragmentos": sum(counts[i.name] for v in groups["provinciales"].values() for i in v),
        "esquema": profiles,
        "diferencias_esquema": schema_differences(profiles),
        "numeros": analyze_numbers(logical),
        "fechas": analyze_dates(logical),
        "coordenadas": analyze_coordinates(logical),
        "categoricos": categorical_values(logical),
        "criterio_mensual": month_consistency(
            monthly, {i.name: i.month_number for i in groups["mensuales"]}),
        "claves_negocio": business_keys(monthly),
        "duplicados_contenido": {"logico": content_duplicates(logical),
                                 **{n: content_duplicates(d) for n, d in monthly.items()}},
        "fragmentacion": fragmentation,
        "ejemplos": sample_docs,
    }


def print_report(meta: Mapping[str, Any], r: Mapping[str, Any]) -> None:
    p = print
    dump = lambda obj: p(json.dumps(_jsonable(obj), ensure_ascii=False, indent=2))  # noqa: E731
    p("=" * 78)
    p("INSPECCIÓN MONGODB AGRÍCOLA (solo lectura)")
    p("=" * 78)
    for k, v in meta.items():
        p(f"{k:<26}: {v}")

    p("\n--- COLECCIONES Y CONTEOS EXACTOS ---")
    for n in r["colecciones"]["mensuales"]:
        p(f"{n:<26}{r['conteos'][n]:>6}  mensual")
    for period, frags in r["colecciones"]["provinciales"].items():
        for n in frags:
            p(f"{n:<26}{r['conteos'][n]:>6}  fragmento de {period}")
    for n in r["colecciones"]["desconocidas"]:
        p(f"{n:<26}{r['conteos'][n]:>6}  desconocida")
    p(f"total lógico (solo mensuales): {r['total_logico_mensual']}")
    p(f"total en fragmentos (NO sumar al lógico): {r['total_fragmentos']}")

    p("\n--- ESQUEMA POR COLECCIÓN MENSUAL ---")
    for n, prof in r["esquema"].items():
        types = Counter(t for f in prof["server_types"].values() for t in f)
        p(f"{n:<18} campos={prof['field_count']:<3} órdenes_de_campos={prof['field_orders']} "
          f"tipos_servidor={dict(types)}")
    p("\nDiferencias de esquema respecto a la referencia:")
    dump(r["diferencias_esquema"])

    p("\n--- CAMPOS (conjunto lógico: textos 'NULL', vacíos, espacios) ---")
    ref = next(iter(r["esquema"].values()), None)
    if ref:
        agg: dict[str, Counter] = defaultdict(Counter)
        for prof in r["esquema"].values():
            for f, i in prof["fields"].items():
                agg[f]["missing"] += i["missing"]
                agg[f]["nulls"] += i["nulls"]
                agg[f]["NULL_txt"] += sum(i["null_texts"].values())
                agg[f]["empty"] += i["empty_strings"]
                agg[f]["padded"] += i["padded_strings"]
        p(f"{'campo':<26}{'falt.':>6}{'null':>6}{'NULL':>6}{'vacío':>6}{'espac.':>7}  formato principal")
        for f in ref["fields_in_order"]:
            fmt = next(iter(ref["fields"][f]["top_formats"]), "")
            a = agg[f]
            p(f"{f:<26}{a['missing']:>6}{a['nulls']:>6}{a['NULL_txt']:>6}{a['empty']:>6}"
              f"{a['padded']:>7}  {fmt[:30]}")

    for title, key in (("NÚMEROS", "numeros"), ("FECHAS", "fechas"), ("COORDENADAS", "coordenadas"),
                       ("CATEGÓRICOS", "categoricos"), ("CRITERIO DE PARTICIÓN MENSUAL", "criterio_mensual"),
                       ("CLAVES DE NEGOCIO CANDIDATAS", "claves_negocio"),
                       ("DUPLICADOS DE CONTENIDO (sin _id)", "duplicados_contenido")):
        p(f"\n--- {title} ---")
        dump(r[key])

    p("\n--- FRAGMENTACIÓN HORIZONTAL POR PROVINCIA ---")
    for period, res in r["fragmentacion"].items():
        p(f"\n[{period}] original={res['conteo_original']} suma_fragmentos={res['suma_fragmentos']} "
          f"reconstruido($unionWith)={res['conteo_reconstruido']}")
        for k in ("conteo_coincide", "exclusividad", "disyuncion", "completitud",
                  "reconstruccion_equivalente"):
            p(f"  {k:<28}: {'sí' if res[k] else 'NO'}")
        for k in ("conteo_por_fragmento", "provincias_en_original", "provincias_sin_fragmento",
                  "documentos_ajenos_por_fragmento", "contenidos_en_varios_fragmentos",
                  "faltantes_en_reconstruccion", "sobrantes_en_reconstruccion",
                  "duplicados_contenido_original", "_id_compartidos_con_original",
                  "diferencias_servidor"):
            p(f"  {k:<28}: {json.dumps(_jsonable(res[k]), ensure_ascii=False)}")
        if res["ejemplos_faltantes"] or res["ejemplos_sobrantes"] or res["ejemplos_diferencias_servidor"]:
            dump({k: res[k] for k in ("ejemplos_faltantes", "ejemplos_sobrantes",
                                      "ejemplos_diferencias_servidor")})

    p(f"\n--- {len(r['ejemplos'])} EJEMPLOS (solo campos agrícolas relevantes) ---")
    dump(r["ejemplos"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--samples", type=int, default=1, help="ejemplos por colección mensual")
    parser.add_argument("--json", metavar="RUTA", help="guardar el resumen (no el dataset) en JSON")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # consola Windows (cp1252) -> UTF-8
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    settings = Settings()
    client = MongoAgricolaClient.from_settings(settings)
    if not client.is_configured:
        print(f"ERROR: faltan variables: {', '.join(client.missing_settings)}", file=sys.stderr)
        return 2
    try:
        with client:
            report = inspect(client, args.samples)
    except MongoAgricolaError as exc:
        print(f"ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1

    meta = {
        "host": _host_from_uri(settings.mongodb_agricola_uri),
        "base de datos": client.database_name,
        "ping": "ok",
        "operaciones": "solo lectura (find/count/aggregate)",
        "fecha de inspección": datetime.now().isoformat(timespec="seconds"),
    }
    print_report(meta, report)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(_jsonable({"meta": meta, **report}), fh, ensure_ascii=False, indent=2,
                      sort_keys=True, default=str)
        print(f"\nResumen JSON guardado en: {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
