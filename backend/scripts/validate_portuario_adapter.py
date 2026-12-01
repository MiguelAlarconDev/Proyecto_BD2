"""Revalidación de solo lectura: MongoDB Atlas portuario + adaptador portuario.

Uso (desde la raíz del repositorio, con el entorno virtual activo):

    python -m backend.scripts.validate_portuario_adapter
    python -m backend.scripts.validate_portuario_adapter --json revalidacion.json

Lee TODOS los documentos de la colección portuaria, los pasa por el adaptador
existente (sin modificarlos) y resume: conteos por fecha de corte, documentos
adaptados, errores, advertencias, variantes de TRAFICO, terminales de Ica por
corte y terminales marítimos públicos con contenedores en el último corte.

Operaciones: ping, connectionStatus, listCollections, count y find. Nunca imprime
credenciales ni el nombre del usuario.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any

from backend.app.adapters.portuario_adapter import (
    ResultadoAdaptacion,
    adaptar_documentos,
    clave_comparacion,
)
from backend.app.core.config import Settings
from backend.app.database.mongo_portuario import MongoPortuarioClient, MongoPortuarioError
from backend.app.models.terminal_portuario import Ambito, TipoUso

ICA_UBIGEO = "11"
SIMILITUD_VARIANTE = 0.85
ACCIONES_ESCRITURA = frozenset({
    "insert", "update", "remove", "createCollection", "dropCollection", "createIndex",
    "dropIndex", "renameCollectionSameDB", "dropDatabase", "collMod", "convertToCapped",
    "bypassDocumentValidation", "createUser", "dropUser", "grantRole", "revokeRole",
})


def resumir_permisos(status: Mapping[str, Any]) -> dict[str, Any]:
    """Roles y acciones de escritura del usuario autenticado (sin su nombre)."""
    info = status.get("authInfo", {})
    escrituras: dict[str, set[str]] = defaultdict(set)
    for priv in info.get("authenticatedUserPrivileges", []):
        res = priv.get("resource", {})
        alcance = "cluster" if res.get("cluster") else (
            f"db={res.get('db') or '*'} coll={res.get('collection') or '*'}")
        acciones = ACCIONES_ESCRITURA & set(priv.get("actions", []))
        if acciones:
            escrituras[alcance] |= acciones
    return {
        "roles": sorted(f"{r['role']}@{r['db']}" for r in info.get("authenticatedUserRoles", [])),
        "acciones_de_escritura": {k: sorted(v) for k, v in sorted(escrituras.items())},
        "solo_lectura": not escrituras,
    }


def variantes_trafico(categorias: Counter[str]) -> list[dict[str, Any]]:
    """Pares de categorías o palabras de TRAFICO muy parecidas pero distintas
    (posibles erratas, singular/plural) que el adaptador no unifica."""
    pares: list[dict[str, Any]] = []
    claves = sorted({clave_comparacion(c) for c in categorias})
    palabras = sorted({p for c in claves for p in c.replace("(", " ").replace(")", " ").split()})
    for nivel, items in (("categoria", claves), ("palabra", palabras)):
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                ratio = SequenceMatcher(None, a, b).ratio()
                if ratio >= SIMILITUD_VARIANTE:
                    pares.append({"nivel": nivel, "a": a, "b": b, "similitud": round(ratio, 2)})
    return pares


def resumir(docs: Sequence[Mapping[str, Any]], resultado: ResultadoAdaptacion) -> dict[str, Any]:
    terminales = resultado.terminales
    por_corte = Counter(str(d.get("FECHA_CORTE")) for d in docs)
    advertencias = Counter(a.split(":", 1)[0] for t in terminales for a in t.advertencias)
    ejemplos_adv = Counter(a for t in terminales for a in t.advertencias)
    categorias = Counter(c for t in terminales for c in t.trafico)

    ica: dict[str, list[str]] = defaultdict(list)
    for t in terminales:
        if t.codigo_departamento == ICA_UBIGEO:
            ica[t.fecha_corte.isoformat()].append(f"{t.codigo_puerto} {t.nombre_terminal}")
    ultimo = max((t.fecha_corte for t in terminales), default=None)
    contenedores = sorted(
        {
            (t.codigo_puerto, t.nombre_terminal, t.departamento or t.codigo_departamento,
             ", ".join(t.trafico))
            for t in terminales
            if t.fecha_corte == ultimo and t.ambito is Ambito.MARITIMO and t.uso is TipoUso.PUBLICO
            and any("contenedor" in clave_comparacion(c) for c in t.trafico)
        }
    )
    return {
        "documentos_leidos": len(docs),
        "documentos_por_corte": dict(sorted(por_corte.items())),
        "adaptados": len(terminales),
        "errores": len(resultado.errores),
        "detalle_errores": [
            {"documento": e.document_id, "campo": e.campo, "motivo": e.motivo}
            for e in resultado.errores
        ],
        "sin_perdida": len(terminales) + len(resultado.errores) == len(docs),
        "terminales_con_advertencias": sum(bool(t.advertencias) for t in terminales),
        "advertencias_por_campo": dict(advertencias.most_common()),
        "advertencias_distintas": dict(ejemplos_adv.most_common(15)),
        "campos_normalizados": dict(Counter(k for t in terminales for k in t.valores_originales)
                                    .most_common()),
        "categorias_trafico": dict(categorias.most_common()),
        "variantes_trafico_no_unificadas": variantes_trafico(categorias),
        "ica_por_corte": {k: sorted(v) for k, v in sorted(ica.items())},
        "ultimo_corte": ultimo.isoformat() if ultimo else None,
        "maritimos_publicos_con_contenedores": [
            {"codigo_puerto": c, "terminal": n, "departamento": d, "trafico": tr}
            for c, n, d, tr in contenedores
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", metavar="RUTA", help="guardar el resumen en JSON")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    client = MongoPortuarioClient.from_settings(Settings())
    if not client.is_configured:
        print(f"ERROR: faltan variables: {', '.join(client.missing_settings)}", file=sys.stderr)
        return 2
    try:
        with client:
            client.ping()
            raw = client._get_client()
            permisos = resumir_permisos(
                client.run(lambda: raw.admin.command("connectionStatus", showPrivileges=True)))
            db = client.get_database()
            nombres = client.run(lambda: db.list_collection_names())
            col = client.get_collection()
            conteo = client.run(lambda: col.count_documents({}))
            docs = client.run(lambda: list(col.find({}).sort("_id", 1)))
    except MongoPortuarioError as exc:
        print(f"ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1

    resumen = {
        "fecha": datetime.now().isoformat(timespec="seconds"),
        "base_de_datos": client.database_name,
        "coleccion": client.collection_name,
        "coleccion_existe": client.collection_name in nombres,
        "colecciones_en_la_base": len(nombres),
        "count_documents": conteo,
        "permisos": permisos,
        **resumir(docs, adaptar_documentos(docs)),
    }
    print(json.dumps(resumen, ensure_ascii=False, indent=2, default=str))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(resumen, fh, ensure_ascii=False, indent=2, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
