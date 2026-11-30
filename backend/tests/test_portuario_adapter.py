"""Pruebas del modelo TerminalPortuario y del adaptador portuario (sin red).

Los documentos base son documentos REALES de la colección (uno por periodo),
tomados de la inspección de la Fase 2.1. Los casos límite se construyen
modificando copias con valores realmente observados en el dataset.
"""

import copy
import math
from datetime import date, datetime

import pytest
from bson import ObjectId
from pydantic import ValidationError

from backend.app.adapters.portuario_adapter import (
    PortuarioAdapterError,
    adaptar_documento,
    adaptar_documentos,
    clave_comparacion,
    parsear_fecha_corte,
    separar_estado,
    separar_trafico,
)
from backend.app.models.terminal_portuario import (
    Alcance,
    Ambito,
    EstadoConservacion,
    TerminalPortuario,
    TipoUso,
    Titularidad,
)

# --------------------------------------------------- documentos reales
DOC_2022 = {
    "_id": ObjectId("6b0643d67b505e240a6229c4"), "ID_TERMINAL": 1, "ID_DEPARTAMENTO": "02",
    "ID_PROVINCIA": "0211", "ID_DISTRITO": "021101", "LOCALIDAD": "Huarmey",
    "NOMBRE_TERMINAL": "Punta Lobitos - Antamina", "LABEL_TERMINAL": "TP Punta Lobitos - Antamina",
    "AMBITO": "Marítimo", "TIPO_TERMINAL": "Terminal Portuario (Muelle)", "CODIGO_PUERTO": "021HUY1",
    "ALCANCE": "Regional", "USO": "Privado", "TRAFICO": "Minerales", "ACTIVIDAD": "Especializado",
    "SUBACTIVIDAD": "Minero", "ESTADO": "Operativo", "ESTADO_CONSERVACION": "Información no disponible",
    "TITULARIDAD": "Privado", "ADMINISTRADOR": "CIA. MINERA ANTAMINA S.A.", "ES_CONCES": "-1",
    "TR_CABOTAJE": None, "INFRA_BASICA": None, "AUTORIZADO": None, "SPN": None,
    "LATITUD": -10.099826, "LONGITUD": -78.180808, "FECHA_CORTE": "20221231",
}
DOC_2023 = {
    "_id": ObjectId("6b0643d67b505e240a622a37"), "ID_TERMINAL": 116, "ID_DEPARTAMENTO": "16",
    "ID_PROVINCIA": "1608", "ID_DISTRITO": "160803", "LOCALIDAD": "Nueva Angusilla",
    "NOMBRE_TERMINAL": "Nueva Angusilla", "LABEL_TERMINAL": "Embarcadero Nueva Angusilla",
    "AMBITO": "Fluvial", "TIPO_TERMINAL": "Embarcadero", "CODIGO_PUERTO": "162NAG1",
    "ALCANCE": "Regional", "USO": "Público", "TRAFICO": "General", "ACTIVIDAD": "Multipropósito",
    "SUBACTIVIDAD": "Comercial", "ESTADO": "Operativo", "ESTADO_CONSERVACION": "Información no disponible",
    "TITULARIDAD": "Público", "ADMINISTRADOR": "MUNICIPALIDAD DISTRITAL DE TENIENTE MANUEL CLAVERO",
    "ES_CONCES": "0", "TR_CABOTAJE": None, "INFRA_BASICA": None, "AUTORIZADO": None, "SPN": None,
    "LATITUD": -0.8984, "LONGITUD": -74.310492, "FECHA_CORTE": "20231231",
}
DOC_2024 = {
    "_id": ObjectId("6b0643d67b505e240a622a9f"), "ID_TERMINAL": 220, "ID_DEPARTAMENTO": "13",
    "ID_PROVINCIA": "1301", "ID_DISTRITO": "130109", "LOCALIDAD": "Salaverry",
    "NOMBRE_TERMINAL": "Multipropósito de Salaverry", "LABEL_TERMINAL": "TP Multipropósito de Salaverry",
    "AMBITO": "Marítimo", "TIPO_TERMINAL": "Terminal Portuario (Muelle)", "CODIGO_PUERTO": "131SVY1",
    "ALCANCE": "Nacional", "USO": "Público", "TRAFICO": "Granel sólido Fraccionada,Granel líquido,Pasajeros",
    "ACTIVIDAD": "Multipropósito", "SUBACTIVIDAD": "Comercial", "ESTADO": "Operativo",
    "ESTADO_CONSERVACION": "Bueno", "TITULARIDAD": "Público (Concesionado)",
    "ADMINISTRADOR": "SALAVERRY TERMINAL INTERNACIONAL S.A.", "ES_CONCES": "1",
    "TR_CABOTAJE": None, "INFRA_BASICA": None, "AUTORIZADO": None, "SPN": None,
    "LATITUD": -8.227368334, "LONGITUD": -78.98310972, "FECHA_CORTE": "20241231",
}
DOC_2025 = {
    "_id": ObjectId("6b0643d67b505e240a622b3d"), "ID_TERMINAL": 378, "ID_DEPARTAMENTO": "16",
    "ID_PROVINCIA": "1606", "ID_DISTRITO": "160601", "LOCALIDAD": "Contamana",
    "NOMBRE_TERMINAL": "Contamana", "LABEL_TERMINAL": "Embarcadero Contamana", "AMBITO": "Fluvial",
    "TIPO_TERMINAL": "Embarcadero", "CODIGO_PUERTO": "162CNT1", "ALCANCE": "Regional", "USO": "Público",
    "TRAFICO": "Fraccionada, pasajeros", "ACTIVIDAD": "Multipropósito", "SUBACTIVIDAD": "Comercial",
    "ESTADO": "Operativo", "ESTADO_CONSERVACION": "Regular", "TITULARIDAD": "Público",
    "ADMINISTRADOR": "GOBIERNO REGIONAL DE LORETO", "ES_CONCES": "0", "TR_CABOTAJE": None,
    "INFRA_BASICA": None, "AUTORIZADO": None, "SPN": None,
    "LATITUD": -7.355288055, "LONGITUD": -75.00469944, "FECHA_CORTE": "20251231",
}
DOC_2026 = {
    "_id": ObjectId("6b0643d67b505e240a622bdb"), "ID_TERMINAL": 536, "ID_DEPARTAMENTO": "15",
    "ID_PROVINCIA": "1502", "ID_DISTRITO": "150202", "LOCALIDAD": "Paramonga",
    "NOMBRE_TERMINAL": "Multiboyas Quimpac - Paramonga", "LABEL_TERMINAL": "TP Multiboyas QUIMPAC - Paramonga",
    "AMBITO": "Marítimo", "TIPO_TERMINAL": "Terminal Portuario (Multiboyas)", "CODIGO_PUERTO": "151SUP4",
    "ALCANCE": "Regional", "USO": "Privado", "TRAFICO": "Granel líquido (Químicos)",
    "ACTIVIDAD": "Especializado", "SUBACTIVIDAD": "Comercial", "ESTADO": "Operativo",
    "ESTADO_CONSERVACION": "Regular", "TITULARIDAD": "Privado", "ADMINISTRADOR": "QUIMPAC S.A.",
    "ES_CONCES": "-1", "TR_CABOTAJE": "No", "INFRA_BASICA": "Si", "AUTORIZADO": "Si", "SPN": "Si",
    "LATITUD": -10.68472, "LONGITUD": -77.84245, "FECHA_CORTE": "20260630",
}
REALES = [DOC_2022, DOC_2023, DOC_2024, DOC_2025, DOC_2026]


def variante(base: dict, **cambios) -> dict:
    doc = copy.deepcopy(base)
    for k, v in cambios.items():
        if v is ...:
            doc.pop(k, None)
        else:
            doc[k] = v
    return doc


# ------------------------------------------------- documentos reales
@pytest.mark.parametrize("doc", REALES, ids=lambda d: d["FECHA_CORTE"])
def test_documentos_reales_se_adaptan(doc: dict) -> None:
    t = adaptar_documento(doc)
    assert isinstance(t, TerminalPortuario)
    assert t.id == str(doc["_id"])
    assert t.correlativo_origen == doc["ID_TERMINAL"]


def test_doc_2022_conversiones_basicas() -> None:
    t = adaptar_documento(DOC_2022)
    assert t.id == "6b0643d67b505e240a6229c4"
    assert t.fecha_corte == date(2022, 12, 31)
    assert (t.codigo_departamento, t.codigo_provincia, t.codigo_distrito) == ("02", "0211", "021101")
    assert t.departamento == "Áncash"
    assert t.ambito is Ambito.MARITIMO and t.uso is TipoUso.PRIVADO and t.alcance is Alcance.REGIONAL
    assert t.trafico == ["Minerales"]
    assert t.estado_base == "Operativo" and t.estado_observaciones == []
    assert t.estado_conservacion is None  # "Información no disponible"
    assert t.valores_originales["ESTADO_CONSERVACION"] == "Información no disponible"
    assert t.coordenadas == (-10.099826, -78.180808)


def test_campos_2026_nulos_en_periodos_previos_son_desconocidos_no_falsos() -> None:
    t = adaptar_documento(DOC_2022)
    for campo in ("transporte_cabotaje", "infraestructura_basica", "autorizado", "spn"):
        assert getattr(t, campo) is None
    assert t.spn_observaciones == []


def test_indicadores_2026() -> None:
    t = adaptar_documento(DOC_2026)
    assert t.transporte_cabotaje is False
    assert t.infraestructura_basica is True and t.autorizado is True and t.spn is True
    assert t.valores_originales["TR_CABOTAJE"] == "No"


def test_es_conces() -> None:
    assert adaptar_documento(DOC_2024).es_concesionado is True    # "1"
    assert adaptar_documento(DOC_2023).es_concesionado is False   # "0"
    t = adaptar_documento(DOC_2022)                                # "-1" → no aplica
    assert t.es_concesionado is None
    assert t.valores_originales["ES_CONCES"] == "-1"
    assert adaptar_documento(DOC_2024).titularidad is Titularidad.PUBLICO_CONCESIONADO


def test_es_conces_inconsistente_con_titularidad_genera_advertencia() -> None:
    t = adaptar_documento(variante(DOC_2023, TITULARIDAD="Privado"))  # caso real: 2 documentos
    assert t.es_concesionado is False
    assert any("inconsistente" in a for a in t.advertencias)


def test_trafico_separado_y_normalizado() -> None:
    assert adaptar_documento(DOC_2024).trafico == ["Granel sólido Fraccionada", "Granel líquido", "Pasajeros"]
    t = adaptar_documento(DOC_2025)
    assert t.trafico == ["Fraccionada", "Pasajeros"]
    assert t.valores_originales["TRAFICO"] == "Fraccionada, pasajeros"


def test_documento_original_no_se_modifica() -> None:
    doc = copy.deepcopy(DOC_2026)
    adaptar_documento(doc)
    assert doc == DOC_2026


def test_modelo_es_inmutable() -> None:
    t = adaptar_documento(DOC_2022)
    with pytest.raises(ValidationError):
        t.codigo_puerto = "otro"


# ----------------------------------------------- variantes reales del dataset
@pytest.mark.parametrize(
    "campo,valor,atributo,esperado",
    [
        ("AMBITO", "Maritimo", "ambito", Ambito.MARITIMO),
        ("AMBITO", "Lacustre", "ambito", Ambito.LACUSTRE),
        ("USO", "Publico", "uso", TipoUso.PUBLICO),
        ("TIPO_TERMINAL", "Terminal portuario", "tipo_terminal", "Terminal Portuario"),
        ("ESTADO_CONSERVACION", "En proyecto", "estado_conservacion", EstadoConservacion.EN_PROYECTO),
        ("ACTIVIDAD", "Por definir", "actividad", None),
        ("ACTIVIDAD", "Sin Información", "actividad", None),
        ("SUBACTIVIDAD", "Minero-Industrial", "subactividad", "Minero-Industrial"),
        ("ADMINISTRADOR", "POR DEFINIR", "administrador", None),
        ("ALCANCE", None, "alcance", None),
        ("ID_PROVINCIA", "-", "codigo_provincia", None),
        ("ID_DISTRITO", "-", "codigo_distrito", None),
    ],
)
def test_variantes_observadas(campo, valor, atributo, esperado) -> None:
    t = adaptar_documento(variante(DOC_2026, **{campo: valor}))
    assert getattr(t, atributo) == esperado
    if valor is not None and esperado != valor:
        assert t.valores_originales[campo] == valor


def test_variante_conserva_original_maritimo() -> None:
    t = adaptar_documento(variante(DOC_2022, AMBITO="Maritimo"))
    assert t.valores_originales["AMBITO"] == "Maritimo"


@pytest.mark.parametrize(
    "valor,esperado",
    [("Si", True), ("SI", True), ("No", False), ("Información no disponible", None), (None, None)],
)
def test_autorizado(valor, esperado) -> None:
    assert adaptar_documento(variante(DOC_2026, AUTORIZADO=valor)).autorizado is esperado


def test_autorizado_realiza_actividad_no_se_convierte() -> None:
    """'Realiza actividad' no tiene significado Sí/No comprobado."""
    t = adaptar_documento(variante(DOC_2026, AUTORIZADO="Realiza actividad"))
    assert t.autorizado is None
    assert t.valores_originales["AUTORIZADO"] == "Realiza actividad"
    assert any(a.startswith("AUTORIZADO") for a in t.advertencias)


@pytest.mark.parametrize(
    "valor,spn,obs",
    [
        ("Si", True, []),
        ("Si (sin uso)", True, ["sin uso"]),
        ("No", False, []),
        ("No (en proceso de adecuación y sin condiciones)", False, ["en proceso de adecuación y sin condiciones"]),
        ("No (sin uso, inicio adecuación)", False, ["sin uso", "inicio adecuación"]),
    ],
)
def test_spn(valor, spn, obs) -> None:
    t = adaptar_documento(variante(DOC_2026, SPN=valor))
    assert t.spn is spn and t.spn_observaciones == obs
    assert t.valores_originales["SPN"] == valor


@pytest.mark.parametrize(
    "valor,base,obs",
    [
        ("Operativo", "Operativo", []),
        ("Operativo (inicio adecuación)", "Operativo", ["inicio adecuación"]),
        ("Operativo (sin uso, inicio adecuación)", "Operativo", ["sin uso", "inicio adecuación"]),
        ("Operativo (sin condiciones, inicio adecuación)", "Operativo", ["sin condiciones", "inicio adecuación"]),
    ],
)
def test_estado(valor, base, obs) -> None:
    t = adaptar_documento(variante(DOC_2026, ESTADO=valor))
    assert (t.estado_base, t.estado_observaciones) == (base, obs)


def test_departamento_99_sin_catalogo_y_codigos_especiales() -> None:
    """Caso real de Arica: ubigeo 99/9999/999999. No se asume Perú ni se inventa nombre."""
    t = adaptar_documento(variante(DOC_2026, ID_DEPARTAMENTO="99", ID_PROVINCIA="9999", ID_DISTRITO="999999",
                                   LATITUD=-18.47393062, LONGITUD=-70.3))
    assert t.codigo_departamento == "99" and t.departamento is None
    assert t.codigo_provincia == "9999"
    assert any("catálogo INEI" in a for a in t.advertencias)


def test_coordenadas_fuera_de_peru_pero_validas_globalmente() -> None:
    t = adaptar_documento(variante(DOC_2026, LATITUD=40.4, LONGITUD=-3.7))
    assert t.coordenadas == (40.4, -3.7)


def test_ceros_iniciales_preservados() -> None:
    t = adaptar_documento(DOC_2022)
    assert t.codigo_departamento == "02" and t.codigo_provincia.startswith("0")


# ------------------------------------------------------ funciones puras
def test_separar_trafico_errata_duplicados_y_parentesis() -> None:
    assert separar_trafico("Granel sólido,Fracionada Contenedores,Rodante,Pasajeros") == [
        "Granel sólido", "Fraccionada Contenedores", "Rodante", "Pasajeros",
    ]
    assert separar_trafico("Pasajeros, pasajeros ,PASAJEROS") == ["Pasajeros"]
    assert separar_trafico("Granel líquido (Hidrocarburos, GLP), General") == [
        "Granel líquido (Hidrocarburos, GLP)", "General",
    ]
    assert separar_trafico(" , ,") == []


def test_separar_estado_formato_invalido() -> None:
    with pytest.raises(ValueError):
        separar_estado("Operativo (a (b))")


@pytest.mark.parametrize("valor", ["20221331", "2022-12-31", "2022123", "", 20221231, None])
def test_parsear_fecha_invalida(valor) -> None:
    with pytest.raises(ValueError):
        parsear_fecha_corte(valor)


def test_parsear_fecha_bson_date() -> None:
    assert parsear_fecha_corte(datetime(2026, 6, 30, 5)) == date(2026, 6, 30)


def test_clave_comparacion() -> None:
    assert clave_comparacion("  MARÍTIMO ") == clave_comparacion("maritimo")


# ------------------------------------------------------ errores
@pytest.mark.parametrize(
    "cambios,campo",
    [
        ({"_id": ...}, "_id"),
        ({"ID_TERMINAL": ...}, "ID_TERMINAL"),
        ({"ID_TERMINAL": "1"}, "ID_TERMINAL"),
        ({"ID_TERMINAL": True}, "ID_TERMINAL"),
        ({"CODIGO_PUERTO": None}, "CODIGO_PUERTO"),
        ({"NOMBRE_TERMINAL": "   "}, "NOMBRE_TERMINAL"),
        ({"AMBITO": "Información no disponible"}, "AMBITO"),
        ({"AMBITO": "Aéreo"}, "AMBITO"),
        ({"USO": "Mixto"}, "USO"),
        ({"ALCANCE": "Internacional"}, "ALCANCE"),
        ({"TITULARIDAD": "Comunal"}, "TITULARIDAD"),
        ({"ESTADO_CONSERVACION": "Excelente"}, "ESTADO_CONSERVACION"),
        ({"ES_CONCES": "2"}, "ES_CONCES"),
        ({"ES_CONCES": True}, "ES_CONCES"),
        ({"FECHA_CORTE": "20261340"}, "FECHA_CORTE"),
        ({"FECHA_CORTE": ...}, "FECHA_CORTE"),
        ({"LATITUD": 95.0}, "LATITUD"),
        ({"LONGITUD": -181.0}, "LONGITUD"),
        ({"LATITUD": math.nan}, "LATITUD"),
        ({"LATITUD": "-10.5"}, "LATITUD"),
        ({"LONGITUD": True}, "LONGITUD"),
        ({"ID_DEPARTAMENTO": "1"}, "ID_DEPARTAMENTO"),
        ({"ID_DEPARTAMENTO": 11}, "ID_DEPARTAMENTO"),
        ({"ID_PROVINCIA": "15A2"}, "ID_PROVINCIA"),
        ({"TRAFICO": ","}, "TRAFICO"),
        ({"TRAFICO": ...}, "TRAFICO"),
        ({"ESTADO": "Operativo (a (b))"}, "ESTADO"),
        ({"LOCALIDAD": 123}, "LOCALIDAD"),
    ],
)
def test_errores_de_adaptacion(cambios: dict, campo: str) -> None:
    with pytest.raises(PortuarioAdapterError) as info:
        adaptar_documento(variante(DOC_2026, **cambios))
    err = info.value
    assert err.campo == campo
    assert campo in str(err)


def test_error_incluye_id_del_documento() -> None:
    with pytest.raises(PortuarioAdapterError, match="6b0643d67b505e240a622bdb"):
        adaptar_documento(variante(DOC_2026, AMBITO="Aéreo"))


def test_documento_de_tipo_inesperado() -> None:
    with pytest.raises(PortuarioAdapterError):
        adaptar_documento(["no", "es", "un", "documento"])  # type: ignore[arg-type]


def test_campos_opcionales_ausentes_quedan_none() -> None:
    doc = variante(DOC_2026, ALCANCE=..., SPN=..., AUTORIZADO=..., LABEL_TERMINAL=..., ES_CONCES=...)
    t = adaptar_documento(doc)
    assert t.alcance is None and t.spn is None and t.autorizado is None
    assert t.etiqueta_terminal is None and t.es_concesionado is None


def test_categoria_abierta_desconocida_se_conserva_con_advertencia() -> None:
    t = adaptar_documento(variante(DOC_2026, TIPO_TERMINAL="Terminal Portuario (Pontón)"))
    assert t.tipo_terminal == "Terminal Portuario (Pontón)"
    assert any(a.startswith("TIPO_TERMINAL") for a in t.advertencias)


def test_adaptar_documentos_no_descarta_en_silencio() -> None:
    malos = [variante(DOC_2026, AMBITO="Aéreo"), variante(DOC_2022, FECHA_CORTE="x")]
    resultado = adaptar_documentos([*REALES, *malos])
    assert len(resultado.terminales) == 5
    assert [e.campo for e in resultado.errores] == ["AMBITO", "FECHA_CORTE"]


def test_modelo_valida_rangos_directamente() -> None:
    base = adaptar_documento(DOC_2026).model_dump()
    with pytest.raises(ValidationError):
        TerminalPortuario(**{**base, "latitud": 91})
    with pytest.raises(ValidationError):
        TerminalPortuario(**{**base, "codigo_departamento": "1"})
    with pytest.raises(ValidationError):
        TerminalPortuario(**{**base, "campo_inventado": 1})
