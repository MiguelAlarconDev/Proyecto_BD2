"""Pruebas del análisis y de la validación de fragmentos agrícolas (sin red)."""

from __future__ import annotations

import copy
import json
from collections import Counter

import pytest
from bson import ObjectId

from backend.scripts import inspect_mongo_agricola as ins
from backend.scripts.inspect_mongo_agricola import (
    analyze_coordinates,
    analyze_dates,
    analyze_numbers,
    business_keys,
    canonical_key,
    content_duplicates,
    month_consistency,
    profile_documents,
    schema_differences,
    server_diff_pipeline,
    union_pipeline,
    validate_fragmentation,
)


def rec(cert: str, prov: str, **extra: str) -> dict:
    doc = {"_id": ObjectId(), "N° CERTIFICADO": cert, "COD LUGAR PROD": f"016-{cert}-01",
           "PROVINCIA": prov, "DEPARTAMENTO": "ICA", "FECHA EMISION": "05/01/2026",
           "MES CERTIFICACION": "Ene", "LATITUD": "NULL", "LONGITUD": "NULL",
           "AREA TOTAL (HA)": "2.5"}
    doc.update(extra)
    return doc


def clone(doc: dict) -> dict:
    """Copia con un _id distinto (como al crear un fragmento con insertMany)."""
    new = copy.deepcopy(doc)
    new["_id"] = ObjectId()
    return new


def split(docs: list[dict], keep_ids: bool = False) -> dict[str, list[dict]]:
    frags: dict[str, list[dict]] = {}
    for d in docs:
        frags.setdefault(d["PROVINCIA"], []).append(d if keep_ids else clone(d))
    return frags


ORIGINAL = [rec("1", "ICA"), rec("2", "ICA"), rec("3", "PISCO"), rec("4", "NAZCA")]


# ------------------------------------------------------------- canonical
def test_canonical_ignora_id_y_orden_de_campos() -> None:
    a = {"_id": ObjectId(), "x": "1", "y": "2"}
    b = {"y": "2", "_id": ObjectId(), "x": "1"}
    assert canonical_key(a) == canonical_key(b)


def test_canonical_distingue_tipos_bson() -> None:
    assert canonical_key({"x": "1"}) != canonical_key({"x": 1})
    assert canonical_key({"x": None}) != canonical_key({"x": "NULL"})


# -------------------------------------------------------- fragmentación
def test_fragmentacion_correcta_con_ids_distintos() -> None:
    r = validate_fragmentation(ORIGINAL, split(ORIGINAL))
    assert r["conteo_coincide"] and r["exclusividad"] and r["disyuncion"]
    assert r["completitud"] and r["reconstruccion_equivalente"]
    assert r["_id_compartidos_con_original"] == 0
    assert r["conteo_por_fragmento"] == {"ICA": 2, "PISCO": 1, "NAZCA": 1}


def test_fragmentacion_detecta_ids_conservados() -> None:
    r = validate_fragmentation(ORIGINAL, split(ORIGINAL, keep_ids=True))
    assert r["_id_compartidos_con_original"] == 4
    assert r["reconstruccion_equivalente"]


def test_fragmentacion_detecta_registro_faltante() -> None:
    frags = split(ORIGINAL)
    frags["ICA"].pop()
    r = validate_fragmentation(ORIGINAL, frags)
    assert not r["conteo_coincide"] and not r["completitud"]
    assert r["faltantes_en_reconstruccion"] == 1 and r["sobrantes_en_reconstruccion"] == 0
    assert r["ejemplos_faltantes"][0]["N° CERTIFICADO"] == "2"


def test_fragmentacion_detecta_duplicado_en_fragmento() -> None:
    frags = split(ORIGINAL)
    frags["PISCO"].append(clone(frags["PISCO"][0]))
    r = validate_fragmentation(ORIGINAL, frags)
    assert r["sobrantes_en_reconstruccion"] == 1
    assert r["completitud"] and not r["reconstruccion_equivalente"]
    assert r["disyuncion"]  # duplicado dentro del MISMO fragmento


def test_fragmentacion_detecta_registro_en_dos_fragmentos_y_provincia_ajena() -> None:
    frags = split(ORIGINAL)
    frags["NAZCA"].append(clone(frags["ICA"][0]))  # ICA copiado en NAZCA
    r = validate_fragmentation(ORIGINAL, frags)
    assert not r["exclusividad"]
    assert r["documentos_ajenos_por_fragmento"] == {"NAZCA": {"ICA": 1}}
    assert not r["disyuncion"] and r["contenidos_en_varios_fragmentos"] == 1
    assert not r["conteo_coincide"]


def test_fragmentacion_preserva_multiplicidad_de_duplicados_originales() -> None:
    dup = rec("9", "ICA")
    original = ORIGINAL + [dup, clone(dup)]
    frags = split(original)
    assert validate_fragmentation(original, frags)["reconstruccion_equivalente"]
    assert validate_fragmentation(original, frags)["duplicados_contenido_original"] == 1
    frags["ICA"].pop()  # se pierde una de las dos copias
    r = validate_fragmentation(original, frags)
    assert r["faltantes_en_reconstruccion"] == 1 and not r["completitud"]


def test_fragmentacion_detecta_provincia_sin_fragmento() -> None:
    original = ORIGINAL + [rec("5", "LIMA")]
    r = validate_fragmentation(original, split(ORIGINAL))
    assert r["provincias_sin_fragmento"] == {"LIMA": 1}
    assert not r["completitud"]


def test_fragmentacion_detecta_contenido_alterado() -> None:
    frags = split(ORIGINAL)
    frags["ICA"][0]["AREA TOTAL (HA)"] = "9.9"
    r = validate_fragmentation(ORIGINAL, frags)
    assert r["conteo_coincide"]  # el conteo coincide...
    assert r["faltantes_en_reconstruccion"] == 1 and r["sobrantes_en_reconstruccion"] == 1


def test_fragmentacion_usa_reconstruccion_del_servidor() -> None:
    frags = split(ORIGINAL)
    r = validate_fragmentation(ORIGINAL, frags, reconstructed=ORIGINAL[:3])
    assert r["conteo_reconstruido"] == 3 and r["faltantes_en_reconstruccion"] == 1


def test_pipelines_de_reconstruccion() -> None:
    names = ["enero_2026_CHINCHA", "enero_2026_ICA", "enero_2026_PISCO"]
    assert union_pipeline(names) == [
        {"$unionWith": {"coll": "enero_2026_ICA"}}, {"$unionWith": {"coll": "enero_2026_PISCO"}}]
    diff = server_diff_pipeline(names)
    unions = [s["$unionWith"] for s in diff if "$unionWith" in s]
    assert [u["coll"] for u in unions] == names  # forma de objeto (Atlas rechaza la abreviada)
    text = json.dumps(diff)
    assert "$out" not in text and "$merge" not in text
    assert '"$unsetField": {"field": "_id"' in text


# ------------------------------------------------------- perfil de datos
def test_profile_detecta_null_texto_vacios_y_tipos() -> None:
    docs = [{"_id": ObjectId(), "A": "NULL", "B": " x ", "C": None},
            {"_id": ObjectId(), "A": "1", "B": ""}]
    p = profile_documents(docs)
    assert p["field_count"] == 4 and p["field_orders"] == 2
    assert p["fields"]["A"]["null_texts"] == {"NULL": 1}
    assert p["fields"]["B"]["padded_strings"] == 1 and p["fields"]["B"]["empty_strings"] == 1
    assert p["fields"]["C"]["missing"] == 1 and p["fields"]["C"]["nulls"] == 1
    assert p["fields"]["_id"]["types"] == {"objectId": 2}


def test_schema_differences() -> None:
    a = profile_documents([{"_id": ObjectId(), "X": "1", "Y": "2"}])
    b = profile_documents([{"_id": ObjectId(), "Y": 2, "Z": "3"}])
    r = schema_differences({"m1": a, "m2": b})
    c = r["comparaciones"]["m2"]
    assert c["campos_faltantes"] == ["X"] and c["campos_adicionales"] == ["Z"]
    assert "Y" in c["tipos_distintos"] and not c["mismo_orden"]
    assert not r["esquema_identico"]
    assert schema_differences({"m1": a, "m3": a})["esquema_identico"]


def test_numeros_detectan_separador_de_miles_y_notacion_cientifica() -> None:
    docs = [{"N": "5,760.00"}, {"N": "2.50E+11"}, {"N": "NULL"}, {"N": "0"}, {"N": "3,5"}]
    r = analyze_numbers(docs, ["N"])["N"]
    assert r["no_numericos"] == {"5,760.00": 1, "3,5": 1}
    assert r["notacion_cientifica"] == 1 and r["coma_decimal"] == 1
    assert r["sin_dato"] == 1 and r["ceros"] == 1


def test_fechas() -> None:
    docs = [{"FECHA EMISION": "01/02/2026"}, {"FECHA EMISION": "NULL"},
            {"FECHA EMISION": "2026-02-01"}, {"FECHA EMISION": "31/02/2026"}]
    r = analyze_dates(docs)["FECHA EMISION"]
    assert r["validas_dd_mm_aaaa"] == 1 and r["sin_dato"] == 1
    assert set(r["invalidas"]) == {"2026-02-01", "31/02/2026"}


def test_coordenadas() -> None:
    docs = [{"LATITUD": "-14.07", "LONGITUD": "-75.73"},     # Ica
            {"LATITUD": "85.5", "LONGITUD": "-164.2"},      # fuera de rango
            {"LATITUD": "NULL", "LONGITUD": "NULL"}]
    r = analyze_coordinates(docs)
    assert r["LATITUD"]["dentro_de_ica"] == 1 and r["LATITUD"]["dentro_de_peru"] == 1
    assert r["LONGITUD"]["sin_dato"] == 1 and r["documentos_con_par_lat_lon"] == 2


def test_criterio_mensual() -> None:
    docs = {"mayo_2026": [rec("1", "ICA", **{"FECHA EMISION": "05/05/2026", "MES CERTIFICACION": "May"}),
                          rec("2", "ICA", **{"FECHA EMISION": "NULL", "MES CERTIFICACION": "NULL"}),
                          rec("3", "ICA", **{"FECHA EMISION": "02/06/2026", "MES CERTIFICACION": "Jun"})]}
    r = month_consistency(docs, {"mayo_2026": 5})["mayo_2026"]
    assert r == {"documentos": 3, "fecha_emision_en_el_mes": 1, "mes_certificacion_coincide": 1}


def test_claves_de_negocio_y_duplicados() -> None:
    monthly = {"m1": [rec("1", "ICA"), rec("1", "ICA"), rec("NULL", "ICA")],
               "m2": [rec("1", "PISCO"), rec("2", "ICA")]}
    r = business_keys(monthly, [("N° CERTIFICADO",)])["N° CERTIFICADO"]
    assert r["documentos_con_valor"] == 4  # el texto NULL no cuenta como valor
    assert r["valores_distintos"] == 2 and r["repetidos_entre_meses"] == 1
    assert r["max_repeticiones"] == 3 and not r["unica"]
    d = content_duplicates(monthly["m1"])
    assert d == {"documentos": 3, "contenidos_distintos": 2, "documentos_repetidos_sobrantes": 1}


# ------------------------------------------------- inspección de extremo a extremo
class FakeAgricola:
    """Cliente falso en memoria con la interfaz de lectura de MongoAgricolaClient."""

    def __init__(self, data: dict[str, list[dict]]) -> None:
        self.data = data
        self.calls: list[str] = []

    def ping(self) -> dict:
        return {"ok": 1}

    def list_collection_names(self) -> list[str]:
        return sorted(self.data)

    def count_documents(self, name: str, filter=None) -> int:
        return len(self.data[name])

    def find(self, name: str, filter=None, projection=None, *, sort=None, limit=0) -> list[dict]:
        return copy.deepcopy(self.data[name])

    def run(self, op):
        return op()

    def get_collection(self, name: str):
        fake = self

        class Col:
            def aggregate(self, pipeline):  # server_side_types
                out = Counter((k, "objectId" if k == "_id" else "string")
                              for d in fake.data[name] for k in d)
                return [{"_id": {"k": k, "t": t}, "n": n} for (k, t), n in out.items()]
        return Col()

    def aggregate(self, name: str, pipeline: list[dict]) -> list[dict]:
        text = json.dumps(pipeline)
        assert "$out" not in text and "$merge" not in text
        self.calls.append(name)
        if "$group" in pipeline[0]:  # exclusividad
            c = Counter(d["PROVINCIA"] for d in self.data[name])
            return [{"_id": k, "n": n} for k, n in sorted(c.items())]
        if "$replaceWith" in pipeline[0]:  # diferencias en servidor (simulado: ninguna)
            return []
        docs = list(self.data[name])  # union_pipeline
        for stage in pipeline:
            docs += self.data[stage["$unionWith"]["coll"]]
        return copy.deepcopy(docs)


def test_inspect_de_extremo_a_extremo_sin_red() -> None:
    enero = [rec("1", "ICA"), rec("2", "PISCO"), rec("3", "ICA")]
    febrero = [rec("4", "CHINCHA", **{"FECHA EMISION": "03/02/2026", "MES CERTIFICACION": "Feb"})]
    data = {"enero_2026": enero, "febrero_2026": febrero, "temporal": [],
            **{f"enero_2026_{p}": [clone(d) for d in docs] for p, docs in split(enero).items()}}
    fake = FakeAgricola(data)
    r = ins.inspect(fake, samples=1)

    assert r["colecciones"]["mensuales"] == ["enero_2026", "febrero_2026"]
    assert r["colecciones"]["desconocidas"] == ["temporal"]
    assert r["total_logico_mensual"] == 4 and r["total_fragmentos"] == 3  # sin doble conteo
    frag = r["fragmentacion"]["enero_2026"]
    assert frag["reconstruccion_equivalente"] and frag["exclusividad"] and frag["disyuncion"]
    assert frag["exclusividad_servidor"] == {"ICA": {"ICA": 2}, "PISCO": {"PISCO": 1}}
    assert "febrero_2026" not in r["fragmentacion"]
    assert r["diferencias_esquema"]["esquema_identico"]
    assert r["criterio_mensual"]["febrero_2026"]["fecha_emision_en_el_mes"] == 1
    # Los ejemplos solo muestran campos agrícolas relevantes (sin _id ni identificadores extra)
    assert len(r["ejemplos"]) == 2
    assert all("_id" not in e for e in r["ejemplos"])
    assert all(set(e) - {"coleccion"} <= set(ins.RELEVANT_FIELDS) for e in r["ejemplos"])
    json.dumps(r, default=str)  # serializable


def test_main_sin_configuracion_devuelve_2(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from backend.app.core.config import Settings

    monkeypatch.setattr(ins, "Settings", lambda: Settings(_env_file=None))
    assert ins.main([]) == 2
    assert "MONGODB_AGRICOLA_URI" in capsys.readouterr().err
