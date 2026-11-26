"""Pruebas del análisis del script de inspección (funciones puras, sin red)."""

from datetime import datetime

from bson import ObjectId

from backend.scripts.inspect_mongo_portuario import (
    analyze_documents,
    bson_type_name,
    pick_representatives,
    value_shape,
)

DOCS = [
    {"_id": ObjectId(), "ID_X": 1, "NOMBRE": "Pisco", "LATITUD": -13.7, "LONGITUD": -76.2,
     "FECHA_CORTE": "20241231", "OPC": None, "ESTADO": "Bueno"},
    {"_id": ObjectId(), "ID_X": 2, "NOMBRE": "Paracas", "LATITUD": -13.8, "LONGITUD": -76.3,
     "FECHA_CORTE": "20251231", "OPC": "Si", "ESTADO": "Información no disponible"},
    {"_id": ObjectId(), "ID_X": 3, "NOMBRE": "Pisco", "LATITUD": 40.0, "LONGITUD": "-76,2",
     "FECHA_CORTE": "20251231", "ESTADO": "Bueno", "EXTRA": {"a": [1, 2]}},
    {"_id": ObjectId(), "ID_X": 3, "NOMBRE": "Pisco", "LATITUD": 40.0, "LONGITUD": "-76,2",
     "FECHA_CORTE": "20251231", "ESTADO": "Bueno", "EXTRA": {"a": [1, 2]}},
]


def test_bson_type_name() -> None:
    assert bson_type_name(None) == "null"
    assert bson_type_name(True) == "bool"
    assert bson_type_name(5) == "int"
    assert bson_type_name(2**40) == "long"
    assert bson_type_name(1.5) == "double"
    assert bson_type_name("x") == "string"
    assert bson_type_name(datetime(2024, 1, 1)) == "date"
    assert bson_type_name(ObjectId()) == "objectId"
    assert bson_type_name({}) == "object"
    assert bson_type_name([]) == "array"


def test_value_shape() -> None:
    assert value_shape("111PCO1") == "999AAA9"
    assert value_shape("20241231") == "99999999"


def test_analyze_documents_detecta_calidad_de_datos() -> None:
    s = analyze_documents(DOCS)
    f = s["fields"]
    assert s["total_documents"] == 4
    # Ausentes y nulos
    assert f["OPC"]["missing"] == 2 and f["OPC"]["nulls"] == 1
    assert not f["OPC"]["required_de_facto"]
    assert f["NOMBRE"]["required_de_facto"]
    # Tipos inconsistentes
    assert f["LONGITUD"]["inconsistent_types"]
    assert f["LONGITUD"]["types"] == {"double": 2, "string": 2}
    # Anidados y arreglos
    assert "EXTRA" in s["nested_fields"] and "EXTRA.a" in s["nested_fields"]
    assert "EXTRA.a[]" in f
    # Duplicados exactos (ignorando _id) e identificadores repetidos
    assert s["duplicates"]["exact_ignoring__id"] == 1
    assert s["duplicates"]["by_field"]["ID_X"]["duplicated_values"] == 1
    # Periodos AAAAMMDD
    assert s["period_fields"]["FECHA_CORTE"]["years_detected"] == {"2024": 1, "2025": 3}
    assert s["by_period"]["20251231"]["duplicated_ids_within_period"] == {"ID_X": {"3": 2}}
    # Coordenadas fuera del rango de Perú y coma decimal
    assert s["coordinates"]["LATITUD"]["outside_peru_range"] == 2
    assert s["coordinates"]["LONGITUD"]["numeric"] == 4
    # Marcadores "sin dato"
    assert s["placeholder_values"]["ESTADO"] == {"Información no disponible": 1}


def test_pick_representatives_prioriza_periodos_distintos() -> None:
    s = analyze_documents(DOCS)
    chosen = pick_representatives(DOCS, s, 2)
    assert {d["FECHA_CORTE"] for d in chosen} == {"20241231", "20251231"}
