"""Pruebas del resumen de revalidación portuaria (funciones puras, sin red)."""

from collections import Counter

from backend.app.adapters.portuario_adapter import adaptar_documentos
from backend.scripts.validate_portuario_adapter import (
    resumir,
    resumir_permisos,
    variantes_trafico,
)
from backend.tests.test_portuario_adapter import DOC_2026, REALES, variante


def test_resumen_no_pierde_documentos_y_reporta_errores() -> None:
    invalido = variante(DOC_2026, FECHA_CORTE="2026-06-30")
    docs = [*REALES, invalido]
    r = resumir(docs, adaptar_documentos(docs))
    assert r["documentos_leidos"] == 6
    assert r["adaptados"] == 5 and r["errores"] == 1 and r["sin_perdida"]
    assert r["detalle_errores"][0]["campo"] == "FECHA_CORTE"
    assert r["documentos_por_corte"]["20260630"] == 1  # el inválido se cuenta por su texto


def test_ica_y_contenedores_en_el_ultimo_corte() -> None:
    ica_publico = variante(DOC_2026, ID_DEPARTAMENTO="11", USO="Público", CODIGO_PUERTO="111PCO1",
                           TRAFICO="Granel sólido, Fraccionada Contenedores, Rodante")
    antiguo = variante(ica_publico, FECHA_CORTE="20251231")
    privado = variante(ica_publico, USO="Privado", CODIGO_PUERTO="111PCO2")
    docs = [*REALES, ica_publico, antiguo, privado]
    r = resumir(docs, adaptar_documentos(docs))
    assert set(r["ica_por_corte"]) == {"2025-12-31", "2026-06-30"}
    assert len(r["ica_por_corte"]["2026-06-30"]) == 2
    assert r["ultimo_corte"] == "2026-06-30"
    assert [t["codigo_puerto"] for t in r["maritimos_publicos_con_contenedores"]] == ["111PCO1"]


def test_variantes_trafico_detecta_erratas_y_mayusculas() -> None:
    pares = variantes_trafico(Counter({"Carga fraccionada": 3, "Cargra fraccionada": 1,
                                       "Pasajeros": 2, "Minerales": 1}))
    assert {"nivel": "categoria", "a": "carga fraccionada", "b": "cargra fraccionada",
            "similitud": 0.97} in pares
    assert not any("minerales" in (p["a"], p["b"]) for p in pares)


def test_resumir_permisos_detecta_escritura_sin_exponer_usuario() -> None:
    status = {"authInfo": {
        "authenticatedUsers": [{"user": "usuario_secreto", "db": "admin"}],
        "authenticatedUserRoles": [{"role": "readAnyDatabase", "db": "admin"}],
        "authenticatedUserPrivileges": [
            {"resource": {"db": "", "collection": ""}, "actions": ["find", "listCollections"]},
        ],
    }}
    r = resumir_permisos(status)
    assert r == {"roles": ["readAnyDatabase@admin"], "acciones_de_escritura": {}, "solo_lectura": True}
    assert "usuario_secreto" not in str(r)
    status["authInfo"]["authenticatedUserPrivileges"].append(
        {"resource": {"db": "x", "collection": "y"}, "actions": ["insert", "find"]})
    r = resumir_permisos(status)
    assert not r["solo_lectura"] and r["acciones_de_escritura"] == {"db=x coll=y": ["insert"]}
