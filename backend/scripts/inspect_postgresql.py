"""Inspección de SOLO LECTURA de PostgreSQL (Supabase) y de sus fragmentaciones.

Uso (desde la raíz del repositorio, con el entorno virtual activo):

    python -m backend.scripts.inspect_postgresql
    python -m backend.scripts.inspect_postgresql --json reporte_postgresql.json

Todo se ejecuta en UNA transacción ``READ ONLY`` (el servidor rechaza escrituras)
y solo con SELECT, WITH, SHOW o EXPLAIN sin ANALYZE. Usa pg_catalog e
information_schema. No lee columnas de contraseñas: de las tablas de negocio solo
obtiene conteos y comparaciones calculadas en el servidor (multiconjuntos), nunca
filas. No imprime la URI, el usuario ni la contraseña.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from backend.app.core.config import Settings
from backend.app.database.postgresql import PostgreSQLClient, PostgreSQLError

SCHEMA = "public"
EXPECTED_TABLES: tuple[str, ...] = (
    "usuarios", "productos_agricolas", "planes_exportacion", "evaluaciones_portuarias",
    "simulaciones", "historial_planes", "recomendaciones",
    "historial_planes_2026_q4", "historial_planes_2027_q1", "historial_planes_default",
    "planes_log", "planes_log_activos", "planes_log_cerrados", "planes_log_otros",
    "productos_basico", "productos_detalle",
)
EXPECTED_VIEWS: tuple[str, ...] = ("productos_completo",)

RANGE = {
    "padre": "historial_planes",
    "columna": "created_at",
    "pk_esperada": ["id", "created_at"],
    "particiones": {
        "historial_planes_2026_q4": ("2026-10-01", "2027-01-01"),
        "historial_planes_2027_q1": ("2027-01-01", "2027-04-01"),
        "historial_planes_default": None,
    },
    # Predicado para EXPLAIN: solo debería leerse historial_planes_2026_q4
    "explain": ("2026-11-01", "2026-12-01", "historial_planes_2026_q4"),
}
LIST = {
    "padre": "planes_log",
    "columna": "estado",
    "particiones": {
        "planes_log_activos": ["BORRADOR", "EN_PROCESO"],
        "planes_log_cerrados": ["COMPLETADO", "CANCELADO"],
        "planes_log_otros": None,
    },
    "fk": ("plan_id", "planes_exportacion"),
    "explain": ("BORRADOR", "planes_log_activos"),
}
VERTICAL = {
    "original": "productos_agricolas",
    "clave": "id",
    "fragmentos": {
        "productos_basico": ["id", "nombre", "unidad_medida", "requiere_refrigeracion", "activo", "created_at"],
        "productos_detalle": ["id", "nombre_cientifico", "descripcion"],
    },
    "vista": "productos_completo",
}
ROLES_INTERES: tuple[str, ...] = (
    "anon", "authenticated", "service_role", "agroport_app", "agroport_lectura", "postgres",
)
PRIVILEGIOS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
RELKIND = {"r": "tabla", "p": "tabla particionada", "v": "vista", "m": "vista materializada",
           "f": "tabla foránea"}
_READ_ONLY_START = re.compile(r"^\s*(SELECT|WITH|SHOW|EXPLAIN)\b", re.IGNORECASE)
_FORBIDDEN = re.compile(r"\b(ANALYZE|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|TRUNCATE\s+|"
                        r"CREATE\s+|ALTER\s+|DROP\s+|GRANT\s+|REVOKE\s+)", re.IGNORECASE)


# ----------------------------------------------------------- funciones puras
def assert_read_only(query: str) -> None:
    """Defensa adicional a la transacción READ ONLY: solo SELECT/WITH/SHOW/EXPLAIN."""
    text = query.strip()
    body = re.sub(r"'(?:[^']|'')*'", "''", text)  # ignorar literales
    if not _READ_ONLY_START.match(text) or _FORBIDDEN.search(body) or ";" in body.rstrip(";"):
        raise ValueError("Consulta rechazada: el inspector solo ejecuta lecturas.")


def compare_inventory(relations: Sequence[Mapping[str, Any]],
                      tables: Iterable[str] = EXPECTED_TABLES,
                      views: Iterable[str] = EXPECTED_VIEWS) -> dict[str, Any]:
    real_tables = {r["nombre"] for r in relations if r["tipo"] in ("tabla", "tabla particionada")}
    real_views = {r["nombre"] for r in relations if r["tipo"] in ("vista", "vista materializada")}
    tables, views = set(tables), set(views)
    return {
        "tablas_reales": len(real_tables),
        "vistas_reales": len(real_views),
        "tablas_faltantes": sorted(tables - real_tables),
        "tablas_no_esperadas": sorted(real_tables - tables),
        "vistas_faltantes": sorted(views - real_views),
        "vistas_no_esperadas": sorted(real_views - views),
        "coincide": tables == real_tables and views == real_views,
    }


def parse_list_bound(bound: str | None) -> list[str] | None:
    """``FOR VALUES IN ('A', 'B')`` -> ['A', 'B']; ``DEFAULT`` -> None."""
    if not bound or bound.strip().upper() == "DEFAULT":
        return None
    match = re.search(r"IN\s*\((.*)\)", bound, re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    return [v.replace("''", "'") for v in re.findall(r"'((?:[^']|'')*)'", match.group(1))]


def parse_range_bound(bound: str | None) -> tuple[str, str] | None:
    """``FOR VALUES FROM ('x') TO ('y')`` -> ('x', 'y'); ``DEFAULT`` -> None."""
    if not bound or bound.strip().upper() == "DEFAULT":
        return None
    match = re.search(r"FROM\s*\('([^']*)'\)\s*TO\s*\('([^']*)'\)", bound, re.IGNORECASE)
    return (match.group(1), match.group(2)) if match else None


def partitions_in_plan(plan_lines: Sequence[str], partitions: Iterable[str]) -> list[str]:
    """Particiones que aparecen como nodos de lectura en un plan EXPLAIN."""
    text = "\n".join(plan_lines)
    return sorted(p for p in partitions if re.search(rf"\bon\s+(?:\w+\.)?{re.escape(p)}\b", text))


def bounds_match(kind: str, expected: Any, parsed: Any) -> bool:
    """Compara los límites reales con los esperados.

    Rango: fechas esperadas ('2026-10-01') frente a límites en UTC
    ('2026-10-01 00:00:00+00'). Lista: mismo conjunto de valores. DEFAULT: ambos None.
    """
    if expected is None or parsed is None:
        return expected is None and parsed is None
    if kind == "rango":
        return all(re.fullmatch(rf"{re.escape(e)}( 00:00:00(\+00)?)?", p) is not None
                   for e, p in zip(expected, parsed))
    return set(expected) == set(parsed)


def evaluate_horizontal(parent_count: int, partitions: Sequence[Mapping[str, Any]],
                        overlaps: int, missing: int, extra: int) -> dict[str, Any]:
    """Veredicto de una fragmentación horizontal (rango o lista).

    ``partitions``: [{nombre, registros, fuera_de_limites}]. Si no hay registros, la
    estructura puede existir, pero la demostración con datos queda pendiente.
    """
    total = sum(p["registros"] for p in partitions)
    result = {
        "registros_padre": parent_count,
        "suma_particiones": total,
        "conteo_coincide": parent_count == total,
        "exclusividad": all(p["fuera_de_limites"] == 0 for p in partitions),
        "disyuncion": overlaps == 0,
        "completitud": missing == 0 and parent_count == total,
        "reconstruccion_equivalente": missing == 0 and extra == 0,
        "faltantes_en_reconstruccion": missing,
        "sobrantes_en_reconstruccion": extra,
    }
    ok = all(result[k] for k in ("conteo_coincide", "exclusividad", "disyuncion",
                                 "completitud", "reconstruccion_equivalente"))
    result["con_datos"] = parent_count > 0
    result["estado"] = ("FALLA" if not ok else
                        "VALIDADA_CON_DATOS" if parent_count > 0 else
                        "ESTRUCTURA_CORRECTA_SIN_DATOS")
    return result


def evaluate_vertical(ids: Mapping[str, int], join_missing: int, join_extra: int,
                      original_count: int, uncovered: Sequence[str]) -> dict[str, Any]:
    """Veredicto de una fragmentación vertical a partir de comparaciones de ids y contenido."""
    ids_ok = all(v == 0 for v in ids.values())
    result = {
        "diferencias_de_id": dict(ids),
        "correspondencia_ids": ids_ok,
        "sin_huerfanos": ids.get("detalle_sin_basico", 0) == 0 and ids.get("basico_sin_detalle", 0) == 0,
        "reconstruccion_faltantes": join_missing,
        "reconstruccion_sobrantes": join_extra,
        "reconstruccion_equivalente": join_missing == 0 and join_extra == 0,
        "columnas_originales_sin_fragmento": list(uncovered),
        "cobertura_completa": not uncovered,
        "con_datos": original_count > 0,
    }
    ok = ids_ok and result["reconstruccion_equivalente"] and result["cobertura_completa"]
    result["estado"] = ("FALLA" if not ok else
                        "VALIDADA_CON_DATOS" if original_count > 0 else
                        "ESTRUCTURA_CORRECTA_SIN_DATOS")
    return result


def assess_role_self_update(policies: Sequence[Mapping[str, Any]],
                            column_privileges: Mapping[str, bool]) -> dict[str, Any]:
    """¿Puede un usuario autenticado cambiar su propio campo ``rol``?

    Riesgo si algún rol (p. ej. ``authenticated``) tiene UPDATE sobre la columna
    ``rol`` y existe una política UPDATE (o ALL) que permite modificar la propia fila
    sin restringir el nuevo valor de ``rol`` en ``WITH CHECK``.
    """
    update_policies = [p for p in policies if p.get("cmd") in ("UPDATE", "ALL")]
    # Sin WITH CHECK, PostgreSQL aplica USING también a la fila nueva
    unrestricted = [
        p["policyname"] for p in update_policies
        if not re.search(r"\brol\b", p.get("with_check") or p.get("qual") or "")
    ]
    roles_con_update = sorted(r for r, ok in column_privileges.items() if ok)
    riesgo = bool(roles_con_update) and bool(unrestricted)
    return {
        "politicas_update": [p["policyname"] for p in update_policies],
        "politicas_sin_restriccion_sobre_rol": unrestricted,
        "roles_con_update_en_columna_rol": roles_con_update,
        "riesgo_autoescalada": riesgo,
    }


# --------------------------------------------------------------- inspector
class Inspector:
    """Ejecuta consultas de lectura sobre una conexión en transacción READ ONLY."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def q(self, query: str | sql.Composable, params: Any = None) -> list[dict[str, Any]]:
        text = query if isinstance(query, str) else query.as_string(self.conn)
        assert_read_only(text)
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, params)
            return cur.fetchall()

    def scalar(self, query: str | sql.Composable, params: Any = None) -> Any:
        row = self.q(query, params)[0]
        return next(iter(row.values()))

    @staticmethod
    def ident(name: str) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(SCHEMA), sql.Identifier(name))

    # ---------------------------------------------------------- conexión
    def connection_info(self) -> dict[str, Any]:
        info = self.q("""
            SELECT current_setting('server_version') AS version,
                   version() AS version_completa,
                   current_database() AS base_de_datos,
                   current_setting('TimeZone') AS zona_horaria,
                   current_setting('transaction_read_only') AS transaccion_solo_lectura
        """)[0]
        ssl = self.q("""
            SELECT ssl, version AS protocolo, cipher
            FROM pg_stat_ssl WHERE pid = pg_backend_pid()
        """)
        # TLS de NUESTRA conexión (libpq). pg_stat_ssl describe la conexión que ve el
        # backend: con el pooler de Supabase es el tramo pooler -> PostgreSQL.
        info["tls_cliente"] = bool(self.conn.pgconn.ssl_in_use)
        info["tls_servidor_backend"] = ssl[0] if ssl else None
        info["esquemas"] = [r["nspname"] for r in self.q("""
            SELECT nspname FROM pg_namespace
            WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'
            ORDER BY nspname
        """)]
        return info

    def current_role(self) -> dict[str, Any]:
        role = self.q("""
            SELECT current_user = session_user AS mismo_que_sesion,
                   r.rolsuper AS superusuario, r.rolbypassrls AS omite_rls,
                   r.rolcreaterole AS crea_roles, r.rolcreatedb AS crea_bases,
                   r.rolreplication AS replicacion
            FROM pg_roles r WHERE r.rolname = current_user
        """)[0]
        role["miembro_de"] = [r["rol"] for r in self.q("""
            SELECT rolname AS rol FROM pg_roles
            WHERE pg_has_role(current_user, oid, 'MEMBER') AND rolname <> current_user
            ORDER BY rolname
        """)]
        role["es_dueno_de_tablas_public"] = self.scalar("""
            SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relkind IN ('r','p','v') AND pg_has_role(current_user, c.relowner, 'USAGE')
        """, (SCHEMA,))
        return role

    # ------------------------------------------------------------- esquema
    def relations(self) -> list[dict[str, Any]]:
        rows = self.q("""
            SELECT c.relname AS nombre, c.relkind, c.relispartition AS es_particion,
                   p.relname AS padre,
                   pg_get_expr(c.relpartbound, c.oid) AS limites,
                   CASE WHEN c.relkind = 'p' THEN pg_get_partkeydef(c.oid) END AS clave_particion,
                   c.relrowsecurity AS rls, c.relforcerowsecurity AS rls_forzado,
                   pg_get_userbyid(c.relowner) AS dueno, c.reloptions AS opciones,
                   it.table_type AS tipo_information_schema
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_inherits i ON i.inhrelid = c.oid
            LEFT JOIN pg_class p ON p.oid = i.inhparent
            LEFT JOIN information_schema.tables it
                   ON it.table_schema = n.nspname AND it.table_name = c.relname
            WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m','f')
            ORDER BY c.relname
        """, (SCHEMA,))
        for r in rows:
            r["tipo"] = RELKIND[r.pop("relkind")]
        return rows

    def columns(self) -> dict[str, list[dict[str, Any]]]:
        rows = self.q("""
            SELECT c.relname AS tabla, a.attnum AS posicion, a.attname AS columna,
                   format_type(a.atttypid, a.atttypmod) AS tipo,
                   NOT a.attnotnull AS nulable,
                   pg_get_expr(d.adbin, d.adrelid) AS valor_predeterminado,
                   NULLIF(a.attidentity, '') AS identidad,
                   NULLIF(a.attgenerated, '') AS generada
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m','f')
              AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY c.relname, a.attnum
        """, (SCHEMA,))
        out: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(r.pop("tabla"), []).append(r)
        return out

    def constraints(self) -> list[dict[str, Any]]:
        return self.q("""
            SELECT c.relname AS tabla, k.conname AS nombre,
                   CASE k.contype WHEN 'p' THEN 'PRIMARY KEY' WHEN 'f' THEN 'FOREIGN KEY'
                        WHEN 'u' THEN 'UNIQUE' WHEN 'c' THEN 'CHECK' WHEN 'x' THEN 'EXCLUDE'
                        ELSE k.contype::text END AS tipo,
                   pg_get_constraintdef(k.oid) AS definicion,
                   f.relname AS referencia, k.conparentid <> 0 AS heredada,
                   ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY u(n, i)
                         JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = u.n
                         ORDER BY u.i) AS columnas
            FROM pg_constraint k
            JOIN pg_class c ON c.oid = k.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_class f ON f.oid = k.confrelid
            WHERE n.nspname = %s AND k.contype IN ('p','f','u','c','x')
            ORDER BY c.relname, k.contype, k.conname
        """, (SCHEMA,))

    def indexes(self) -> list[dict[str, Any]]:
        return self.q("""
            SELECT tablename AS tabla, indexname AS nombre, indexdef AS definicion
            FROM pg_indexes WHERE schemaname = %s ORDER BY tablename, indexname
        """, (SCHEMA,))

    def triggers(self) -> list[dict[str, Any]]:
        return self.q("""
            SELECT c.relname AS tabla, t.tgname AS nombre, t.tgenabled AS habilitado,
                   t.tgparentid <> 0 AS clonado_de_padre,
                   pg_get_triggerdef(t.oid) AS definicion
            FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND NOT t.tgisinternal
            ORDER BY c.relname, t.tgname
        """, (SCHEMA,))

    def policies(self) -> list[dict[str, Any]]:
        return self.q("""
            SELECT tablename AS tabla, policyname, permissive, roles::text[] AS roles, cmd,
                   qual, with_check
            FROM pg_policies WHERE schemaname = %s ORDER BY tablename, policyname
        """, (SCHEMA,))

    # ------------------------------------------------------------ seguridad
    def roles(self) -> list[dict[str, Any]]:
        return self.q("""
            SELECT rolname AS rol, rolsuper AS superusuario, rolbypassrls AS omite_rls,
                   rolcanlogin AS puede_iniciar_sesion, rolinherit AS hereda
            FROM pg_roles WHERE rolname = ANY(%s) ORDER BY rolname
        """, (list(ROLES_INTERES),))

    def grants(self) -> list[dict[str, Any]]:
        return self.q("""
            SELECT c.relname AS tabla,
                   CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE a.grantee::regrole::text END AS beneficiario,
                   string_agg(a.privilege_type, ',' ORDER BY a.privilege_type) AS privilegios
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN LATERAL aclexplode(c.relacl) a
            WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m')
            GROUP BY c.relname, beneficiario ORDER BY c.relname, beneficiario
        """, (SCHEMA,))

    def effective_privileges(self, roles: Iterable[str]) -> dict[str, dict[str, list[str]]]:
        rows = self.q("""
            SELECT r.rolname AS rol, c.relname AS tabla, p.priv
            FROM pg_roles r
            CROSS JOIN pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN unnest(%s::text[]) AS p(priv)
            WHERE r.rolname = ANY(%s) AND n.nspname = %s AND c.relkind IN ('r','p','v','m')
              AND has_table_privilege(r.oid, c.oid, p.priv)
            ORDER BY r.rolname, c.relname
        """, (list(PRIVILEGIOS), list(roles), SCHEMA))
        out: dict[str, dict[str, list[str]]] = {}
        for r in rows:
            out.setdefault(r["rol"], {}).setdefault(r["tabla"], []).append(r["priv"])
        return out

    def column_update_privileges(self, table: str, column: str, roles: Iterable[str]) -> dict[str, bool]:
        if not self.scalar("SELECT to_regclass(%s) IS NOT NULL", (f"{SCHEMA}.{table}",)):
            return {}
        rows = self.q("""
            SELECT r.rolname AS rol,
                   has_column_privilege(r.oid, to_regclass(%s), %s, 'UPDATE') AS puede
            FROM pg_roles r WHERE r.rolname = ANY(%s)
              AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = to_regclass(%s)
                          AND a.attname = %s AND NOT a.attisdropped)
        """, (f"{SCHEMA}.{table}", column, list(roles), f"{SCHEMA}.{table}", column))
        return {r["rol"]: r["puede"] for r in rows}

    def view_security(self, view: str) -> dict[str, Any] | None:
        rows = self.q("""
            SELECT pg_get_userbyid(c.relowner) AS dueno,
                   COALESCE(c.reloptions::text[] @> ARRAY['security_invoker=true']
                            OR c.reloptions::text[] @> ARRAY['security_invoker=on'], false) AS security_invoker,
                   r.rolbypassrls OR r.rolsuper AS dueno_omite_rls,
                   pg_get_viewdef(c.oid, true) AS definicion
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_roles r ON r.oid = c.relowner
            WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('v','m')
        """, (SCHEMA, view))
        return rows[0] if rows else None

    # --------------------------------------------------------------- conteos
    def counts(self, relations: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in relations:
            name = r["nombre"]
            count = self.scalar(sql.SQL("SELECT count(*) FROM {}").format(self.ident(name)))
            rls_activo = self.scalar("SELECT row_security_active(%s)", (f"{SCHEMA}.{name}",)) \
                if r["tipo"] != "vista" else None
            out[name] = {"registros": count, "tipo": r["tipo"], "padre": r["padre"],
                         "rls_filtra_conteo": rls_activo}
        return out

    # --------------------------------------------------- fragmentación horizontal
    def _cols(self, table: str) -> list[str]:
        return [r["attname"] for r in self.q("""
            SELECT attname FROM pg_attribute
            WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped ORDER BY attnum
        """, (f"{SCHEMA}.{table}",))]

    def _row_text(self, cols: Sequence[str], alias: str) -> sql.Composed:
        """``ROW(a.c1, a.c2, ...)::text``: representación comparable de cualquier tipo."""
        return sql.SQL("ROW({})::text").format(
            sql.SQL(", ").join(sql.SQL("{}.{}").format(sql.Identifier(alias), sql.Identifier(c))
                               for c in cols))

    def _multiset_diff(self, left: sql.Composable, right: sql.Composable) -> tuple[int, int]:
        """(filas de left que faltan en right, filas sobrantes en right), con multiplicidad."""
        missing = self.scalar(sql.SQL("SELECT count(*) FROM ({} EXCEPT ALL {}) d").format(left, right))
        extra = self.scalar(sql.SQL("SELECT count(*) FROM ({} EXCEPT ALL {}) d").format(right, left))
        return missing, extra

    def horizontal(self, spec: Mapping[str, Any], kind: str) -> dict[str, Any]:
        parent = spec["padre"]
        if not self.scalar("SELECT to_regclass(%s) IS NOT NULL", (f"{SCHEMA}.{parent}",)):
            return {"existe": False}
        meta = self.q("""
            SELECT c.relkind = 'p' AS particionada, pg_get_partkeydef(c.oid) AS clave_particion
            FROM pg_class c WHERE c.oid = to_regclass(%s)
        """, (f"{SCHEMA}.{parent}",))[0]
        if not meta["particionada"]:
            return {"existe": True, "particionada": False}
        parts = self.q("""
            SELECT c.relname AS nombre, pg_get_expr(c.relpartbound, c.oid) AS limites,
                   pg_get_partition_constraintdef(c.oid) AS restriccion
            FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
            WHERE i.inhparent = to_regclass(%s) ORDER BY c.relname
        """, (f"{SCHEMA}.{parent}",))
        col_type = self.scalar("""
            SELECT format_type(atttypid, atttypmod) FROM pg_attribute
            WHERE attrelid = to_regclass(%s) AND attname = %s
        """, (f"{SCHEMA}.{parent}", spec["columna"]))

        def cond(p: Mapping[str, Any]) -> sql.SQL:
            # Restricción generada por el propio servidor (pg_catalog), no texto externo
            return sql.SQL(p["restriccion"] or "true")

        for p in parts:
            p["registros"] = self.scalar(sql.SQL("SELECT count(*) FROM ONLY {}").format(self.ident(p["nombre"])))
            p["fuera_de_limites"] = self.scalar(sql.SQL("SELECT count(*) FROM ONLY {} WHERE ({}) IS NOT TRUE")
                                                .format(self.ident(p["nombre"]), cond(p)))
            if kind == "rango":
                p["limites_parseados"] = parse_range_bound(p["limites"])
            else:
                p["limites_parseados"] = parse_list_bound(p["limites"])
                p["valores_presentes"] = {
                    str(r["v"]): r["n"] for r in self.q(
                        sql.SQL("SELECT {} AS v, count(*) AS n FROM ONLY {} GROUP BY 1 ORDER BY 1")
                        .format(sql.Identifier(spec["columna"]), self.ident(p["nombre"])))
                }
            if p["nombre"] in spec["particiones"]:
                p["limites_esperados"] = spec["particiones"][p["nombre"]]
                p["limites_coinciden"] = bounds_match(kind, p["limites_esperados"], p["limites_parseados"])
        overlaps = 0
        for a in parts:
            for b in parts:
                if a is not b:
                    overlaps += self.scalar(sql.SQL("SELECT count(*) FROM ONLY {} WHERE ({}) IS TRUE")
                                            .format(self.ident(a["nombre"]), cond(b)))
        cols = self._cols(parent)
        parent_count = self.scalar(sql.SQL("SELECT count(*) FROM {}").format(self.ident(parent)))
        union = sql.SQL(" UNION ALL ").join(
            sql.SQL("SELECT {} FROM ONLY {} u").format(self._row_text(cols, "u"), self.ident(p["nombre"]))
            for p in parts)
        left = sql.SQL("SELECT {} FROM {} t").format(self._row_text(cols, "t"), self.ident(parent))
        missing, extra = self._multiset_diff(left, sql.SQL("SELECT * FROM ({}) r").format(union))
        pk = self.q("""
            SELECT ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY u(n, i)
                         JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = u.n
                         ORDER BY u.i) AS columnas
            FROM pg_constraint k WHERE k.conrelid = to_regclass(%s) AND k.contype = 'p'
        """, (f"{SCHEMA}.{parent}",))
        result = {
            "existe": True,
            "particionada": True,
            "clave_particion": meta["clave_particion"],
            "tipo_columna": col_type,
            "clave_primaria": pk[0]["columnas"] if pk else None,
            "particiones": parts,
            "particiones_faltantes": sorted(set(spec["particiones"]) - {p["nombre"] for p in parts}),
            "particiones_no_esperadas": sorted({p["nombre"] for p in parts} - set(spec["particiones"])),
            **evaluate_horizontal(parent_count, parts, overlaps, missing, extra),
            "solapamientos": overlaps,
            "explain": self._explain(parent, spec, kind, [p["nombre"] for p in parts]),
        }
        return result

    def _explain(self, parent: str, spec: Mapping[str, Any], kind: str,
                 partitions: Sequence[str]) -> dict[str, Any]:
        col = sql.Identifier(spec["columna"])
        if kind == "rango":
            desde, hasta, esperada = spec["explain"]
            where = sql.SQL("{} >= {} AND {} < {}").format(col, sql.Literal(desde), col, sql.Literal(hasta))
        else:
            valor, esperada = spec["explain"]
            where = sql.SQL("{} = {}").format(col, sql.Literal(valor))
        query = sql.SQL("EXPLAIN (COSTS OFF) SELECT * FROM {} WHERE {}").format(self.ident(parent), where)
        plan = [next(iter(r.values())) for r in self.q(query)]
        leidas = partitions_in_plan(plan, partitions)
        return {
            "consulta": query.as_string(self.conn),
            "plan": plan,
            "particiones_leidas": leidas,
            "particion_esperada": esperada,
            "poda_correcta": leidas == [esperada],
        }

    def list_fk(self, spec: Mapping[str, Any]) -> list[dict[str, Any]]:
        column, target = spec["fk"]
        return self.q("""
            SELECT c.relname AS tabla, k.conname AS nombre, pg_get_constraintdef(k.oid) AS definicion
            FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND k.contype = 'f' AND k.confrelid = to_regclass(%s)
              AND (c.relname = %s OR c.oid IN (SELECT inhrelid FROM pg_inherits
                                               WHERE inhparent = to_regclass(%s)))
              AND EXISTS (SELECT 1 FROM unnest(k.conkey) u(n) JOIN pg_attribute a
                          ON a.attrelid = k.conrelid AND a.attnum = u.n WHERE a.attname = %s)
        """, (SCHEMA, f"{SCHEMA}.{target}", spec["padre"], f"{SCHEMA}.{spec['padre']}", column))

    # ------------------------------------------------------ fragmentación vertical
    def vertical(self, spec: Mapping[str, Any], columns: Mapping[str, list[dict[str, Any]]],
                 constraints: Sequence[Mapping[str, Any]],
                 triggers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        original, key = spec["original"], spec["clave"]
        names = [original, *spec["fragmentos"], spec["vista"]]
        existing = {n for n in names if n in columns}
        if original not in existing or not set(spec["fragmentos"]) <= existing:
            return {"existe": False, "faltan": sorted(set(names) - existing)}
        basico, detalle = list(spec["fragmentos"])
        orig_cols = [c["columna"] for c in columns[original]]
        frag_cols = {f: [c["columna"] for c in columns[f]] for f in spec["fragmentos"]}
        covered = {c for cols in frag_cols.values() for c in cols}

        def ids_not_in(a: str, b: str) -> int:
            return self.scalar(sql.SQL(
                "SELECT count(*) FROM (SELECT {k} FROM {a} EXCEPT ALL SELECT {k} FROM {b}) d"
            ).format(k=sql.Identifier(key), a=self.ident(a), b=self.ident(b)))

        ids = {
            "original_sin_basico": ids_not_in(original, basico),
            "basico_sin_original": ids_not_in(basico, original),
            "original_sin_detalle": ids_not_in(original, detalle),
            "detalle_sin_original": ids_not_in(detalle, original),
            "detalle_sin_basico": ids_not_in(detalle, basico),
            "basico_sin_detalle": ids_not_in(basico, detalle),
        }
        # Reconstrucción por JOIN frente a la proyección equivalente de la original
        recon_cols = [c for c in orig_cols if c in covered]
        source = {c: ("b" if c in frag_cols[basico] else "d") for c in recon_cols}
        join_row = sql.SQL("ROW({})::text").format(sql.SQL(", ").join(
            sql.SQL("{}.{}").format(sql.Identifier(source[c]), sql.Identifier(c)) for c in recon_cols))
        joined = sql.SQL("SELECT {} FROM {} b JOIN {} d USING ({})").format(
            join_row, self.ident(basico), self.ident(detalle), sql.Identifier(key))
        orig_proj = sql.SQL("SELECT {} FROM {} o").format(self._row_text(recon_cols, "o"), self.ident(original))
        join_missing, join_extra = self._multiset_diff(orig_proj, joined)

        view_result: dict[str, Any] | None = None
        if spec["vista"] in existing:
            view_cols = [c["columna"] for c in columns[spec["vista"]] if c["columna"] in orig_cols]
            v_missing, v_extra = self._multiset_diff(
                sql.SQL("SELECT {} FROM {} o").format(self._row_text(view_cols, "o"), self.ident(original)),
                sql.SQL("SELECT {} FROM {} v").format(self._row_text(view_cols, "v"), self.ident(spec["vista"])))
            view_result = {"columnas_comparadas": view_cols, "faltantes": v_missing, "sobrantes": v_extra,
                           "equivalente": v_missing == 0 and v_extra == 0}

        def col_meta(table: str) -> dict[str, dict[str, Any]]:
            return {c["columna"]: c for c in columns[table]}

        orig_meta = col_meta(original)
        perdidas = []
        for frag, cols in frag_cols.items():
            meta = col_meta(frag)
            for c in cols:
                o, f = orig_meta.get(c), meta[c]
                if o is None:
                    continue
                for attr in ("tipo", "nulable", "valor_predeterminado"):
                    if o[attr] != f[attr]:
                        perdidas.append({"fragmento": frag, "columna": c, "atributo": attr,
                                         "original": o[attr], "fragmento_valor": f[attr]})
        cons = {t: [c for c in constraints if c["tabla"] == t] for t in (original, basico, detalle)}
        rel_tables = {original, basico, detalle}
        return {
            "existe": True,
            "columnas_original": orig_cols,
            "columnas_fragmentos": frag_cols,
            "columnas_esperadas_correctas": all(frag_cols[f] == spec["fragmentos"][f] for f in frag_cols),
            "claves_primarias": {t: [c["columnas"] for c in cons[t] if c["tipo"] == "PRIMARY KEY"]
                                 for t in cons},
            "claves_foraneas_entre_fragmentos": [
                c for t in (basico, detalle) for c in cons[t]
                if c["tipo"] == "FOREIGN KEY" and c["referencia"] in rel_tables],
            "restricciones_original": [f"{c['tipo']}: {c['definicion']}" for c in cons[original]],
            "restricciones_fragmentos": {t: [f"{c['tipo']}: {c['definicion']}" for c in cons[t]]
                                         for t in (basico, detalle)},
            "diferencias_de_columnas": perdidas,
            "sincronizacion_triggers": [t for t in triggers if t["tabla"] in rel_tables],
            "vista": view_result,
            "registros": {t: self.scalar(sql.SQL("SELECT count(*) FROM {}").format(self.ident(t)))
                          for t in (original, basico, detalle)},
            **evaluate_vertical(ids, join_missing, join_extra,
                                self.scalar(sql.SQL("SELECT count(*) FROM {}").format(self.ident(original))),
                                [c for c in orig_cols if c not in covered]),
        }


def inspect(conn: psycopg.Connection) -> dict[str, Any]:
    ins = Inspector(conn)
    # Zona horaria por defecto del servidor/rol; luego UTC SOLO para esta transacción,
    # para que los límites timestamptz se muestren sin ambigüedad (no es una escritura).
    default_tz = ins.scalar("SHOW TimeZone")
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    relations = ins.relations()
    columns = ins.columns()
    constraints = ins.constraints()
    triggers = ins.triggers()
    policies = ins.policies()
    roles = ins.roles()
    existing_roles = [r["rol"] for r in roles]
    col_privs = ins.column_update_privileges("usuarios", "rol", existing_roles)
    return {
        "conexion": ins.connection_info() | {"zona_horaria_por_defecto": default_tz,
                                             "zona_horaria_inspeccion": "UTC"},
        "rol_actual": ins.current_role(),
        "inventario": compare_inventory(relations),
        "relaciones": relations,
        "columnas": columns,
        "restricciones": constraints,
        "indices": ins.indexes(),
        "triggers": triggers,
        "politicas_rls": policies,
        "roles": roles,
        "roles_personalizados_existentes": {r: r in existing_roles for r in ("agroport_app", "agroport_lectura")},
        "concesiones": ins.grants(),
        "privilegios_efectivos": ins.effective_privileges(existing_roles),
        "usuarios_autoescalada_rol": assess_role_self_update(
            [p for p in policies if p["tabla"] == "usuarios"], col_privs),
        "vista_seguridad": ins.view_security(VERTICAL["vista"]),
        "conteos": ins.counts(relations),
        "fragmentacion_rango": ins.horizontal(RANGE, "rango"),
        "fragmentacion_lista": ins.horizontal(LIST, "lista") | {"fk_plan_id": ins.list_fk(LIST)},
        "fragmentacion_vertical": ins.vertical(VERTICAL, columns, constraints, triggers),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", metavar="RUTA", help="guardar el informe en JSON")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    client = PostgreSQLClient.from_settings(Settings())
    if not client.is_configured:
        print("ERROR: falta la variable POSTGRESQL_URI", file=sys.stderr)
        return 2
    try:
        report = client.run(inspect, read_only=True)
    except PostgreSQLError as exc:
        print(f"ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        print(f"URI (estructura, sin valores): {client.describe()}", file=sys.stderr)
        return 1
    report = {"fecha": datetime.now().isoformat(timespec="seconds"),
              "uri": client.describe(), **report}
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    print(client.sanitize(text))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            fh.write(client.sanitize(text))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
