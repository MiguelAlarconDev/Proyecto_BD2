"""Pruebas del inspector PostgreSQL: funciones puras y garantías de solo lectura (sin red)."""

from __future__ import annotations

import inspect as pyinspect
import re

import pytest

from backend.scripts import inspect_postgresql as ip
from backend.scripts.inspect_postgresql import (
    Inspector,
    assert_read_only,
    assess_role_self_update,
    bounds_match,
    compare_inventory,
    evaluate_horizontal,
    evaluate_vertical,
    parse_list_bound,
    parse_range_bound,
    partitions_in_plan,
)


# ------------------------------------------------------- solo lectura
@pytest.mark.parametrize("query", [
    "SELECT 1",
    "  with x AS (SELECT 1) SELECT * FROM x",
    "SHOW TimeZone",
    "EXPLAIN (COSTS OFF) SELECT * FROM t WHERE a = 1",
    "SELECT has_table_privilege('r', 't', 'UPDATE')",  # palabra dentro de un literal
    "SELECT 'DROP TABLE x; DELETE FROM y'",
])
def test_consultas_de_lectura_aceptadas(query: str) -> None:
    assert_read_only(query)


@pytest.mark.parametrize("query", [
    "INSERT INTO t VALUES (1)",
    "UPDATE usuarios SET rol = 'admin'",
    "DELETE FROM t",
    "TRUNCATE t",
    "CREATE TABLE t (a int)",
    "ALTER TABLE t ADD COLUMN b int",
    "DROP TABLE t",
    "GRANT SELECT ON t TO anon",
    "EXPLAIN ANALYZE DELETE FROM t",
    "EXPLAIN (ANALYZE) SELECT 1",
    "SELECT 1; DROP TABLE t",
    "WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d",
    "SET LOCAL statement_timeout = 0",
])
def test_escrituras_y_multiples_sentencias_rechazadas(query: str) -> None:
    with pytest.raises(ValueError, match="solo ejecuta lecturas"):
        assert_read_only(query)


def test_todas_las_consultas_del_modulo_son_de_lectura() -> None:
    source = pyinspect.getsource(ip)
    queries = re.findall(r'self\.(?:q|scalar)\(\s*"""(.*?)"""', source, re.DOTALL)
    queries += re.findall(r'(?:sql\.SQL|scalar)\(\s*"((?:SELECT|EXPLAIN|SHOW|WITH)[^"]*)"', source)
    assert len(queries) >= 25
    for query in queries:
        assert_read_only(query)


class RecordingConn:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def cursor(self, row_factory=None):  # pragma: no cover - no debe llegar a usarse
        raise AssertionError("no debía ejecutarse")


def test_inspector_rechaza_escritura_antes_de_enviarla() -> None:
    ins = Inspector(RecordingConn())  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ins.q("DELETE FROM usuarios")


# ------------------------------------------------------------ inventario
def rel(nombre: str, tipo: str = "tabla") -> dict:
    return {"nombre": nombre, "tipo": tipo}


def test_inventario_coincide_y_diferencias() -> None:
    relations = [rel(t) for t in ip.EXPECTED_TABLES] + [rel("productos_completo", "vista")]
    assert compare_inventory(relations)["coincide"]
    relations = [r for r in relations if r["nombre"] != "planes_log_otros"] + [rel("extra")]
    r = compare_inventory(relations)
    assert not r["coincide"]
    assert r["tablas_faltantes"] == ["planes_log_otros"] and r["tablas_no_esperadas"] == ["extra"]


# ---------------------------------------------------------------- límites
def test_parse_bounds() -> None:
    assert parse_list_bound("FOR VALUES IN ('BORRADOR', 'EN_PROCESO')") == ["BORRADOR", "EN_PROCESO"]
    assert parse_list_bound("FOR VALUES IN ('O''Higgins')") == ["O'Higgins"]
    assert parse_list_bound("DEFAULT") is None
    assert parse_range_bound("FOR VALUES FROM ('2026-10-01 00:00:00+00') TO ('2027-01-01 00:00:00+00')") == (
        "2026-10-01 00:00:00+00", "2027-01-01 00:00:00+00")
    assert parse_range_bound("DEFAULT") is None


def test_bounds_match() -> None:
    assert bounds_match("rango", ("2026-10-01", "2027-01-01"),
                        ("2026-10-01 00:00:00+00", "2027-01-01 00:00:00+00"))
    # Mismo instante mostrado en otra zona horaria: no coincide (se inspecciona en UTC)
    assert not bounds_match("rango", ("2026-10-01", "2027-01-01"),
                            ("2026-09-30 19:00:00-05", "2026-12-31 19:00:00-05"))
    assert bounds_match("lista", ["BORRADOR", "EN_PROCESO"], ["EN_PROCESO", "BORRADOR"])
    assert not bounds_match("lista", ["BORRADOR"], ["BORRADOR", "EN_PROCESO"])
    assert bounds_match("lista", None, None) and not bounds_match("lista", None, ["X"])


def test_particiones_en_plan() -> None:
    plan = ["Index Scan using historial_planes_2026_q4_pkey on historial_planes_2026_q4 historial_planes",
            "  Index Cond: (created_at >= '2026-11-01')"]
    names = ["historial_planes_2026_q4", "historial_planes_2027_q1", "historial_planes_default"]
    assert partitions_in_plan(plan, names) == ["historial_planes_2026_q4"]
    append = ["Append", "  ->  Seq Scan on historial_planes_2026_q4 h_1",
              "  ->  Seq Scan on public.historial_planes_default h_2"]
    assert partitions_in_plan(append, names) == ["historial_planes_2026_q4", "historial_planes_default"]


# ---------------------------------------------------- veredictos horizontal
def parts(*counts: int, fuera: int = 0) -> list[dict]:
    return [{"nombre": f"p{i}", "registros": c, "fuera_de_limites": fuera if i == 0 else 0}
            for i, c in enumerate(counts)]


def test_horizontal_vacia_no_se_declara_validada_con_datos() -> None:
    r = evaluate_horizontal(0, parts(0, 0, 0), 0, 0, 0)
    assert r["estado"] == "ESTRUCTURA_CORRECTA_SIN_DATOS" and not r["con_datos"]


def test_horizontal_con_datos_validada() -> None:
    r = evaluate_horizontal(6, parts(2, 3, 1), 0, 0, 0)
    assert r["estado"] == "VALIDADA_CON_DATOS"
    assert r["conteo_coincide"] and r["completitud"] and r["disyuncion"] and r["exclusividad"]


@pytest.mark.parametrize(("args", "falla"), [
    ((6, parts(2, 3), 0, 1, 0), "completitud"),            # faltan registros
    ((6, parts(2, 3, 1), 0, 0, 1), "reconstruccion_equivalente"),  # sobrante (multiplicidad)
    ((6, parts(2, 3, 1), 2, 0, 0), "disyuncion"),           # solapamiento
    ((6, parts(2, 3, 1, fuera=1), 0, 0, 0), "exclusividad"),  # fila fuera de límites
    ((7, parts(2, 3, 1), 0, 0, 0), "conteo_coincide"),
])
def test_horizontal_detecta_fallas(args: tuple, falla: str) -> None:
    r = evaluate_horizontal(*args)
    assert r["estado"] == "FALLA" and r[falla] is False


# ------------------------------------------------------- veredictos vertical
IDS_OK = {k: 0 for k in ("original_sin_basico", "basico_sin_original", "original_sin_detalle",
                         "detalle_sin_original", "detalle_sin_basico", "basico_sin_detalle")}


def test_vertical_vacia_y_con_datos() -> None:
    assert evaluate_vertical(IDS_OK, 0, 0, 0, [])["estado"] == "ESTRUCTURA_CORRECTA_SIN_DATOS"
    assert evaluate_vertical(IDS_OK, 0, 0, 5, [])["estado"] == "VALIDADA_CON_DATOS"


def test_vertical_detecta_huerfanos_faltantes_y_cobertura() -> None:
    r = evaluate_vertical(IDS_OK | {"detalle_sin_basico": 2}, 0, 0, 5, [])
    assert r["estado"] == "FALLA" and not r["sin_huerfanos"] and not r["correspondencia_ids"]
    r = evaluate_vertical(IDS_OK, 1, 1, 5, [])  # contenido desincronizado
    assert r["estado"] == "FALLA" and not r["reconstruccion_equivalente"]
    r = evaluate_vertical(IDS_OK, 0, 0, 5, ["precio"])
    assert r["estado"] == "FALLA" and r["columnas_originales_sin_fragmento"] == ["precio"]


# ---------------------------------------------------------- autoescalada de rol
def test_autoescalada_de_rol_detectada_y_mitigada() -> None:
    politica = {"policyname": "usuarios_actualizar", "cmd": "UPDATE",
                "qual": "(id = ( SELECT auth.uid() AS uid))", "with_check": "(id = ( SELECT auth.uid() AS uid))"}
    r = assess_role_self_update([politica], {"authenticated": True, "anon": False})
    assert r["riesgo_autoescalada"] and r["roles_con_update_en_columna_rol"] == ["authenticated"]
    # Sin privilegio de columna sobre rol: no hay riesgo
    assert not assess_role_self_update([politica], {"authenticated": False})["riesgo_autoescalada"]
    # WITH CHECK que restringe rol: mitigado
    mitigada = politica | {"with_check": "((id = auth.uid()) AND (rol = 'productor'::text))"}
    assert not assess_role_self_update([mitigada], {"authenticated": True})["riesgo_autoescalada"]
