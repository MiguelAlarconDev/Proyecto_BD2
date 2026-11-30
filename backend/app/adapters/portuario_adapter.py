"""Adaptador: documento de ``infraestructura_portuaria`` (MongoDB) → ``TerminalPortuario``.

Funciones puras: no acceden a red ni modifican el documento recibido.

Fuente de verdad: esquema real inspeccionado (docs/database/mongodb-portuario.md).
Los catálogos de abajo contienen únicamente valores observados en la colección.

Política ante datos problemáticos
---------------------------------
- Campo **obligatorio** ausente, nulo, vacío o con marcador de "sin dato",
  tipo inesperado, fecha o coordenada inválida → ``PortuarioAdapterError``.
- Valor desconocido en una **categoría cerrada** (ámbito, uso, alcance,
  titularidad, estado de conservación, ES_CONCES) → ``PortuarioAdapterError``.
  Un valor nuevo indica un cambio de esquema que debe revisarse, no adivinarse.
- Valor desconocido en una **categoría abierta/descriptiva** (tipo de terminal,
  actividad, subactividad, tráfico) → se conserva el texto limpio y se añade
  una advertencia.
- Indicadores Sí/No: solo ``Si``/``No`` (sin distinguir mayúsculas ni tildes) se
  convierten a booleano. Cualquier otro texto (p. ej. ``Realiza actividad``)
  queda en ``None`` con advertencia y su valor original conservado.
- ``None`` nunca se convierte en ``False``.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, TypeVar

from pydantic import ValidationError

from backend.app.models.terminal_portuario import (
    Alcance,
    Ambito,
    EstadoConservacion,
    TerminalPortuario,
    TipoUso,
    Titularidad,
)

E = TypeVar("E", bound=Enum)

# ---------------------------------------------------------------- catálogos
#: Textos usados en el dataset como "sin dato" (comparados sin tildes ni mayúsculas).
PLACEHOLDERS = frozenset({"informacion no disponible", "sin informacion", "por definir", "-"})

#: Catálogo oficial de departamentos (ubigeo INEI). Los códigos ausentes (p. ej.
#: "99", usado para Arica) producen ``departamento=None``.
DEPARTAMENTOS_UBIGEO: dict[str, str] = {
    "01": "Amazonas", "02": "Áncash", "03": "Apurímac", "04": "Arequipa",
    "05": "Ayacucho", "06": "Cajamarca", "07": "Callao", "08": "Cusco",
    "09": "Huancavelica", "10": "Huánuco", "11": "Ica", "12": "Junín",
    "13": "La Libertad", "14": "Lambayeque", "15": "Lima", "16": "Loreto",
    "17": "Madre de Dios", "18": "Moquegua", "19": "Pasco", "20": "Piura",
    "21": "Puno", "22": "San Martín", "23": "Tacna", "24": "Tumbes", "25": "Ucayali",
}

#: TIPO_TERMINAL observados (13 formas canónicas; "Terminal portuario" es variante).
TIPOS_TERMINAL = (
    "Embarcadero", "Terminal Portuario", "Terminal Portuario (Multiboyas)",
    "Terminal Portuario (Muelle)", "Terminal Portuario (Muelle Flotante)",
    "Terminal Portuario (Embarcadero)", "Terminal Portuario (Muelle Dolphin)",
    "Terminal Pesquero", "Terminal Pesquero (Muelle)", "Terminal Multiboyas",
    "Multiboyas", "Muelle", "Muelle flotante",
)
ACTIVIDADES = ("Especializado", "Multipropósito", "Carga fraccionada")
SUBACTIVIDADES = ("Comercial", "Minero", "Minero-Industrial")

#: Erratas comprobadas en TRAFICO (palabra sin tildes/minúsculas → corrección).
ERRATAS_TRAFICO: dict[str, str] = {"fracionada": "Fraccionada"}

#: ES_CONCES: "-1" aparece solo en terminales de titularidad Privado (375/375):
#: se interpreta como "no aplica" → None, no como negativo.
ES_CONCES_MAP: dict[str, bool | None] = {"1": True, "0": False, "-1": None}

AFIRMATIVOS = frozenset({"si"})
NEGATIVOS = frozenset({"no"})

_ESTADO_RE = re.compile(r"^\s*([^()]+?)\s*(?:\(([^()]*)\))?\s*$")
_FECHA_RE = re.compile(r"^\d{8}$")


# ------------------------------------------------------------------ errores
class PortuarioAdapterError(ValueError):
    """Documento que no puede adaptarse. El mensaje no contiene datos sensibles
    (el dataset es público) e indica el documento, el campo y el motivo."""

    def __init__(self, document_id: str | None, campo: str, motivo: str) -> None:
        self.document_id = document_id
        self.campo = campo
        self.motivo = motivo
        super().__init__(f"Documento {document_id or '<sin _id>'}: campo {campo}: {motivo}")


@dataclass(frozen=True)
class ResultadoAdaptacion:
    """Resultado de adaptar varios documentos: nada se descarta en silencio."""

    terminales: list[TerminalPortuario] = field(default_factory=list)
    errores: list[PortuarioAdapterError] = field(default_factory=list)


# ------------------------------------------------------- utilidades de texto
def limpiar_texto(valor: str) -> str:
    """Recorta y colapsa espacios internos."""
    return " ".join(valor.split())


def clave_comparacion(valor: str) -> str:
    """Clave para comparar categorías: sin tildes, minúsculas, espacios colapsados."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFKD", valor) if not unicodedata.combining(c)
    )
    return limpiar_texto(sin_tildes).casefold()


def es_marcador_sin_dato(valor: str) -> bool:
    return clave_comparacion(valor) in PLACEHOLDERS


def _capitalizar(valor: str) -> str:
    return valor[:1].upper() + valor[1:] if valor else valor


def _resumen(valor: Any) -> str:
    texto = repr(valor)
    return texto if len(texto) <= 60 else texto[:57] + "..."


_CATALOGO_TIPOS = {clave_comparacion(v): v for v in TIPOS_TERMINAL}
_CATALOGO_ACTIVIDADES = {clave_comparacion(v): v for v in ACTIVIDADES}
_CATALOGO_SUBACTIVIDADES = {clave_comparacion(v): v for v in SUBACTIVIDADES}


# ------------------------------------------------------- contexto de adaptación
class _Contexto:
    """Acumula el id, los valores originales y las advertencias de un documento."""

    def __init__(self, doc: Mapping[str, Any]) -> None:
        if not isinstance(doc, Mapping):
            raise PortuarioAdapterError(None, "<documento>", f"tipo inesperado {type(doc).__name__}")
        self.doc = doc
        self.originales: dict[str, Any] = {}
        self.advertencias: list[str] = []
        raw_id = doc.get("_id")
        self.id = str(raw_id) if raw_id is not None else None

    def error(self, campo: str, motivo: str) -> PortuarioAdapterError:
        return PortuarioAdapterError(self.id, campo, motivo)

    def advertir(self, campo: str, mensaje: str) -> None:
        self.advertencias.append(f"{campo}: {mensaje}")

    def registrar(self, campo: str, original: Any, normalizado: Any) -> None:
        """Guarda el valor crudo si la normalización lo cambió."""
        if original != normalizado:
            self.originales[campo] = original

    # --- lectores ---
    def crudo(self, campo: str, obligatorio: bool) -> Any:
        if campo not in self.doc:
            if obligatorio:
                raise self.error(campo, "campo obligatorio ausente")
            return None
        valor = self.doc[campo]
        if valor is None and obligatorio:
            raise self.error(campo, "campo obligatorio nulo")
        return valor

    def texto(self, campo: str, obligatorio: bool) -> str | None:
        """Texto limpio; marcadores de 'sin dato' → None (o error si es obligatorio)."""
        valor = self.crudo(campo, obligatorio)
        if valor is None:
            return None
        if not isinstance(valor, str):
            raise self.error(campo, f"se esperaba texto y llegó {type(valor).__name__}")
        limpio = limpiar_texto(valor)
        if not limpio or es_marcador_sin_dato(limpio):
            if obligatorio:
                raise self.error(campo, f"campo obligatorio sin dato ({_resumen(valor)})")
            self.registrar(campo, valor, None)
            return None
        self.registrar(campo, valor, limpio)
        return limpio

    def categoria_cerrada(self, campo: str, enum: type[E], obligatorio: bool) -> E | None:
        limpio = self.texto(campo, obligatorio)
        if limpio is None:
            return None
        catalogo = {clave_comparacion(m.value): m for m in enum}
        miembro = catalogo.get(clave_comparacion(limpio))
        if miembro is None:
            raise self.error(campo, f"categoría desconocida {_resumen(limpio)}")
        self.registrar(campo, self.doc[campo], miembro.value)
        return miembro

    def categoria_abierta(self, campo: str, catalogo: dict[str, str], obligatorio: bool) -> str | None:
        limpio = self.texto(campo, obligatorio)
        if limpio is None:
            return None
        canonico = catalogo.get(clave_comparacion(limpio))
        if canonico is None:
            self.advertir(campo, f"categoría no catalogada conservada: {_resumen(limpio)}")
            return limpio
        self.registrar(campo, self.doc[campo], canonico)
        return canonico

    def indicador(self, campo: str) -> bool | None:
        """Si/No → bool. Nulo o 'sin dato' → None. Otro texto → None + advertencia."""
        valor = self.crudo(campo, obligatorio=False)
        if valor is None:
            return None
        limpio = self.texto(campo, obligatorio=False)
        if limpio is None:
            return None
        clave = clave_comparacion(limpio)
        if clave in AFIRMATIVOS:
            resultado: bool | None = True
        elif clave in NEGATIVOS:
            resultado = False
        else:
            self.advertir(campo, f"valor no booleano, se deja como desconocido: {_resumen(limpio)}")
            resultado = None
        self.registrar(campo, valor, resultado)
        return resultado


# --------------------------------------------------------------- conversores
def parsear_fecha_corte(valor: Any) -> date:
    """AAAAMMDD (texto) → date. Acepta también date/datetime BSON. Lanza ValueError."""
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if not isinstance(valor, str):
        raise ValueError(f"se esperaba texto AAAAMMDD y llegó {type(valor).__name__}")
    limpio = valor.strip()
    if not _FECHA_RE.fullmatch(limpio):
        raise ValueError(f"formato distinto de AAAAMMDD: {_resumen(valor)}")
    return date(int(limpio[:4]), int(limpio[4:6]), int(limpio[6:]))  # ValueError si no existe


def separar_estado(valor: str) -> tuple[str, list[str]]:
    """'Operativo (sin uso, inicio adecuación)' → ('Operativo', ['sin uso', 'inicio adecuación'])."""
    match = _ESTADO_RE.fullmatch(valor)
    if not match:
        raise ValueError(f"formato de estado no reconocido: {_resumen(valor)}")
    base = _capitalizar(limpiar_texto(match.group(1)))
    obs = [limpiar_texto(o) for o in (match.group(2) or "").split(",")]
    return base, [o for o in obs if o]


def _dividir_por_comas(valor: str) -> list[str]:
    """Divide por comas que no estén dentro de paréntesis."""
    partes, actual, profundidad = [], [], 0
    for c in valor:
        if c == "(":
            profundidad += 1
        elif c == ")":
            profundidad = max(0, profundidad - 1)
        if c == "," and profundidad == 0:
            partes.append("".join(actual))
            actual = []
        else:
            actual.append(c)
    partes.append("".join(actual))
    return partes


def separar_trafico(valor: str) -> list[str]:
    """Divide TRAFICO por comas (fuera de paréntesis), corrige erratas,
    capitaliza la primera letra y elimina repetidos (sin distinguir tildes/mayúsculas)."""
    resultado: list[str] = []
    vistos: set[str] = set()
    for parte in _dividir_por_comas(valor):
        token = limpiar_texto(parte)
        if not token:
            continue
        token = re.sub(
            r"\w+",
            lambda m: ERRATAS_TRAFICO.get(clave_comparacion(m.group(0)), m.group(0)),
            token,
        )
        token = _capitalizar(token)
        clave = clave_comparacion(token)
        if clave not in vistos:
            vistos.add(clave)
            resultado.append(token)
    return resultado


def _coordenada(ctx: _Contexto, campo: str, minimo: float, maximo: float) -> float:
    valor = ctx.crudo(campo, obligatorio=True)
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ctx.error(campo, f"se esperaba número y llegó {type(valor).__name__}")
    numero = float(valor)
    if not math.isfinite(numero) or not (minimo <= numero <= maximo):
        raise ctx.error(campo, f"coordenada fuera de rango [{minimo}, {maximo}]: {_resumen(valor)}")
    return numero


def _codigo_ubigeo(ctx: _Contexto, campo: str, digitos: int, obligatorio: bool) -> str | None:
    limpio = ctx.texto(campo, obligatorio)
    if limpio is None:
        return None
    if not re.fullmatch(rf"\d{{{digitos}}}", limpio):
        raise ctx.error(campo, f"se esperaban {digitos} dígitos: {_resumen(limpio)}")
    return limpio


# ----------------------------------------------------------------- API pública
def adaptar_documento(doc: Mapping[str, Any]) -> TerminalPortuario:
    """Convierte un documento crudo en ``TerminalPortuario`` o lanza ``PortuarioAdapterError``."""
    ctx = _Contexto(doc)
    if ctx.id is None:
        raise ctx.error("_id", "campo obligatorio ausente o nulo")

    # Correlativo
    correlativo = ctx.crudo("ID_TERMINAL", obligatorio=True)
    if isinstance(correlativo, bool) or not isinstance(correlativo, int):
        raise ctx.error("ID_TERMINAL", f"se esperaba entero y llegó {type(correlativo).__name__}")

    # Fecha
    fecha_raw = ctx.crudo("FECHA_CORTE", obligatorio=True)
    try:
        fecha = parsear_fecha_corte(fecha_raw)
    except ValueError as exc:
        raise ctx.error("FECHA_CORTE", f"fecha inválida ({exc})") from None

    # Ubicación administrativa
    cod_dep = _codigo_ubigeo(ctx, "ID_DEPARTAMENTO", 2, obligatorio=True)
    departamento = DEPARTAMENTOS_UBIGEO.get(cod_dep)
    if departamento is None:
        ctx.advertir("ID_DEPARTAMENTO", f"código {cod_dep} sin correspondencia en el catálogo INEI")
    cod_prov = _codigo_ubigeo(ctx, "ID_PROVINCIA", 4, obligatorio=False)
    cod_dist = _codigo_ubigeo(ctx, "ID_DISTRITO", 6, obligatorio=False)

    # Estado
    estado_raw = ctx.texto("ESTADO", obligatorio=True)
    try:
        estado_base, estado_obs = separar_estado(estado_raw)
    except ValueError as exc:
        raise ctx.error("ESTADO", str(exc)) from None
    ctx.registrar("ESTADO", ctx.doc["ESTADO"], estado_base if not estado_obs else None)

    # Tráfico
    trafico_raw = ctx.texto("TRAFICO", obligatorio=True)
    trafico = separar_trafico(trafico_raw)
    if not trafico:
        raise ctx.error("TRAFICO", "sin categorías tras separar por comas")
    ctx.registrar("TRAFICO", ctx.doc["TRAFICO"], ", ".join(trafico) if len(trafico) > 1 else trafico[0])

    # SPN: 'Si' | 'No' | 'No (en proceso de adecuación)' ...
    spn: bool | None = None
    spn_obs: list[str] = []
    spn_raw = ctx.texto("SPN", obligatorio=False)
    if spn_raw is not None:
        try:
            spn_base, spn_obs = separar_estado(spn_raw)
        except ValueError as exc:
            raise ctx.error("SPN", str(exc)) from None
        clave = clave_comparacion(spn_base)
        spn = True if clave in AFIRMATIVOS else False if clave in NEGATIVOS else None
        if spn is None:
            ctx.advertir("SPN", f"valor no booleano, se deja como desconocido: {_resumen(spn_base)}")
        ctx.originales["SPN"] = ctx.doc["SPN"]

    # ES_CONCES
    es_conces: bool | None = None
    conces_raw = ctx.crudo("ES_CONCES", obligatorio=False)
    if conces_raw is not None:
        if isinstance(conces_raw, bool) or not isinstance(conces_raw, (str, int)):
            raise ctx.error("ES_CONCES", f"tipo inesperado {type(conces_raw).__name__}")
        clave = str(conces_raw).strip()
        if clave not in ES_CONCES_MAP:
            raise ctx.error("ES_CONCES", f"código desconocido {_resumen(conces_raw)}")
        es_conces = ES_CONCES_MAP[clave]
        ctx.originales["ES_CONCES"] = conces_raw

    titularidad = ctx.categoria_cerrada("TITULARIDAD", Titularidad, obligatorio=False)
    if es_conces is False and titularidad is Titularidad.PRIVADO:
        ctx.advertir("ES_CONCES", "ES_CONCES='0' (público) inconsistente con TITULARIDAD='Privado'")
    if conces_raw is not None and str(conces_raw).strip() == "-1" and titularidad not in (None, Titularidad.PRIVADO):
        ctx.advertir("ES_CONCES", "ES_CONCES='-1' (no aplica) con titularidad no privada")

    datos = dict(
        id=ctx.id,
        correlativo_origen=correlativo,
        fecha_corte=fecha,
        codigo_puerto=ctx.texto("CODIGO_PUERTO", obligatorio=True),
        nombre_terminal=ctx.texto("NOMBRE_TERMINAL", obligatorio=True),
        etiqueta_terminal=ctx.texto("LABEL_TERMINAL", obligatorio=False),
        tipo_terminal=ctx.categoria_abierta("TIPO_TERMINAL", _CATALOGO_TIPOS, obligatorio=True),
        codigo_departamento=cod_dep,
        departamento=departamento,
        codigo_provincia=cod_prov,
        codigo_distrito=cod_dist,
        localidad=ctx.texto("LOCALIDAD", obligatorio=False),
        latitud=_coordenada(ctx, "LATITUD", -90.0, 90.0),
        longitud=_coordenada(ctx, "LONGITUD", -180.0, 180.0),
        ambito=ctx.categoria_cerrada("AMBITO", Ambito, obligatorio=True),
        uso=ctx.categoria_cerrada("USO", TipoUso, obligatorio=True),
        alcance=ctx.categoria_cerrada("ALCANCE", Alcance, obligatorio=False),
        trafico=trafico,
        actividad=ctx.categoria_abierta("ACTIVIDAD", _CATALOGO_ACTIVIDADES, obligatorio=False),
        subactividad=ctx.categoria_abierta("SUBACTIVIDAD", _CATALOGO_SUBACTIVIDADES, obligatorio=False),
        estado_base=estado_base,
        estado_observaciones=estado_obs,
        estado_conservacion=ctx.categoria_cerrada("ESTADO_CONSERVACION", EstadoConservacion, obligatorio=False),
        titularidad=titularidad,
        administrador=ctx.texto("ADMINISTRADOR", obligatorio=False),
        es_concesionado=es_conces,
        transporte_cabotaje=ctx.indicador("TR_CABOTAJE"),
        infraestructura_basica=ctx.indicador("INFRA_BASICA"),
        autorizado=ctx.indicador("AUTORIZADO"),
        spn=spn,
        spn_observaciones=spn_obs,
    )
    try:
        return TerminalPortuario(**datos, valores_originales=ctx.originales, advertencias=ctx.advertencias)
    except ValidationError as exc:  # salvaguarda: el modelo rechaza algo no previsto arriba
        primero = exc.errors()[0]
        campo = ".".join(str(p) for p in primero.get("loc", ())) or "<modelo>"
        raise ctx.error(campo, f"validación del modelo: {primero.get('msg')}") from None


def adaptar_documentos(docs: Iterable[Mapping[str, Any]]) -> ResultadoAdaptacion:
    """Adapta varios documentos; los inválidos se devuelven como errores, no se ocultan."""
    resultado = ResultadoAdaptacion()
    for doc in docs:
        try:
            resultado.terminales.append(adaptar_documento(doc))
        except PortuarioAdapterError as exc:
            resultado.errores.append(exc)
    return resultado
