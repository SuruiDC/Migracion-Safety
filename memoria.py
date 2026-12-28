"""Búsqueda en memoria de compañías, directivos e informes ya existentes, para ejecutar_sql.py.

Buscar una compañía en SQL recorre ~730.000 filas (1-2 s por búsqueda, ~10 búsquedas por script). En su lugar,
al arrancar se leen una sola vez COMPANIA, DIRECTORIO_EJECUTIVO e INFORME (lectura sin bloqueos) y cada script
recibe los Id ya resueltos:

- generar_sql.py deja en cada búsqueda una línea  SET @IdX := NULL;  -- RESOLVER {"t": "cia", ...}
  y aquí se cambia NULL por el Id encontrado en memoria.
- Lo creado después de la lectura (por esta u otras personas) lo siguen buscando las consultas SQL del script, pero
  solo entre los Id mayores que el máximo leído (@MaxIdCompania, @MaxIdDirectorio, @MaxIdInforme): usan la clave
  primaria y recorren pocas filas.

Mismas reglas que las consultas SQL: documento sin puntuación (y país, si el script lo trae), luego nombre; gana el
Id más bajo. El nombre se compara sin mayúsculas, sin tildes y sin espacios repetidos: un poco más amplio que
MySQL, para no dejar pasar una coincidencia que SQL sí encontraría (eso crearía un duplicado).
"""
from __future__ import annotations

import json
import re
import time
import unicodedata

import pymysql

MARCA = re.compile(r"^SET (@\w+) := NULL;  -- RESOLVER (\{.*\})\s*$", re.M)


def doc_norm(v) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", str(v or "")).upper()


def nombre_norm(v) -> str:
    t = unicodedata.normalize("NFKD", str(v or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    return " ".join(t.split())


class Memoria:
    def __init__(self):
        self.max_cia = self.max_dir = self.max_inf = 0
        self.cia_doc_pais: dict[str, int] = {}   # "pais|DOC" -> Id
        self.cia_doc: dict[str, int] = {}        # "DOC" -> Id (sin país)
        self.cia_nom: dict[str, int] = {}        # nombre -> Id
        self.dir_doc: dict[str, int] = {}        # "DOC" (NumeroDocumento o TaxNum) -> Id
        self.dir_nom_pais: dict[str, int] = {}   # "pais|nombre" -> Id
        self.dir_nom: dict[str, int] = {}        # nombre -> Id (sin país)
        self.informes: set[str] = set()          # UrlDocumento de los informes existentes
        self.cargada_en = 0.0

    # ---------- carga ----------
    @classmethod
    def cargar(cls, cn) -> "Memoria":
        """Lee todo en una misma foto de la base (snapshot consistente, solo lectura: no bloquea a nadie)."""
        m, t0 = cls(), time.time()
        with cn.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT IFNULL(MAX(IdCompania),0) FROM COMPANIA")
            m.max_cia = int(cur.fetchone()[0])
            cur.execute("SELECT IFNULL(MAX(IdDirectorioEjecutivo),0) FROM DIRECTORIO_EJECUTIVO")
            m.max_dir = int(cur.fetchone()[0])
            cur.execute("SELECT IFNULL(MAX(IdInforme),0) FROM INFORME")
            m.max_inf = int(cur.fetchone()[0])
        with cn.cursor(pymysql.cursors.SSCursor) as cur:  # sin cargar todo el resultado de golpe
            cur.execute("SELECT IdCompania, IdPais, NumeroDocumento, NombreCompleto FROM COMPANIA"
                        " WHERE IFNULL(SoftDelete,0) = 0 ORDER BY IdCompania")
            for id_, pais, doc, nom in _filas(cur):
                d = doc_norm(doc)
                if d:
                    m.cia_doc.setdefault(d, id_)
                    if pais is not None:
                        m.cia_doc_pais.setdefault(f"{pais}|{d}", id_)
                n = nombre_norm(nom)
                if n:
                    m.cia_nom.setdefault(n, id_)
        with cn.cursor(pymysql.cursors.SSCursor) as cur:
            cur.execute("SELECT IdDirectorioEjecutivo, IdPais, NumeroDocumento, TaxNum, NombreCompleto"
                        " FROM DIRECTORIO_EJECUTIVO WHERE IFNULL(SoftDelete,0) = 0 ORDER BY IdDirectorioEjecutivo")
            for id_, pais, doc, tax, nom in _filas(cur):
                for d in (doc_norm(doc), doc_norm(tax)):
                    if d:
                        m.dir_doc.setdefault(d, id_)
                n = nombre_norm(nom)
                if n:
                    m.dir_nom.setdefault(n, id_)
                    if pais is not None:
                        m.dir_nom_pais.setdefault(f"{pais}|{n}", id_)
        with cn.cursor(pymysql.cursors.SSCursor) as cur:
            cur.execute("SELECT UrlDocumento FROM INFORME WHERE UrlDocumento IS NOT NULL AND IFNULL(SoftDelete,0) = 0")
            m.informes = {u.casefold() for (u,) in _filas(cur) if u}
        cn.rollback()  # cierra la transacción de solo lectura
        m.cargada_en = time.time() - t0
        return m

    def resumen(self) -> str:
        return (f"{len(self.cia_nom):,} nombres de compañía, {len(self.dir_nom):,} de directivos y "
                f"{len(self.informes):,} informes con UrlDocumento en {self.cargada_en:.0f} s "
                f"(Id máximos: compañía {self.max_cia}, directivo {self.max_dir}, informe {self.max_inf})")

    # ---------- uso ----------
    def variables_sql(self) -> str:
        return f"SET @MaxIdCompania := {self.max_cia}, @MaxIdDirectorio := {self.max_dir}, @MaxIdInforme := {self.max_inf}"

    def ya_migrado(self, url: str) -> bool:
        return url.casefold() in self.informes

    def buscar(self, datos: dict) -> int | None:
        """Mismo orden que las consultas del script: documento(s) primero, luego nombre."""
        pais = datos.get("pais")
        nom = nombre_norm(datos.get("nom"))
        if datos.get("t") == "cia":
            d = doc_norm(datos.get("doc"))
            if d:
                hit = self.cia_doc_pais.get(f"{pais}|{d}") if pais else self.cia_doc.get(d)
                if hit:
                    return hit
            return self.cia_nom.get(nom) if nom else None
        if datos.get("t") == "dir":
            for d in map(doc_norm, datos.get("docs") or []):
                if d and d in self.dir_doc:
                    return self.dir_doc[d]
            if not nom:
                return None
            return self.dir_nom_pais.get(f"{pais}|{nom}") if pais else self.dir_nom.get(nom)
        return None

    def resolver_texto(self, texto: str) -> tuple[str, int, int]:
        """Cambia cada marca RESOLVER por el Id encontrado (o deja NULL). Devuelve (texto, encontrados, total)."""
        cuenta = [0, 0]

        def cambiar(mm: re.Match) -> str:
            cuenta[1] += 1
            hit = self.buscar(json.loads(mm.group(2)))
            if hit:
                cuenta[0] += 1
                return f"SET {mm.group(1)} := {hit};  -- encontrado en memoria"
            return f"SET {mm.group(1)} := NULL;  -- no está en memoria: lo busca SQL entre los Id nuevos o lo crea"
        return MARCA.sub(cambiar, texto), cuenta[0], cuenta[1]


def _filas(cur, lote: int = 20000):
    while True:
        filas = cur.fetchmany(lote)
        if not filas:
            return
        yield from filas


def marcas(texto: str) -> list[tuple[str, dict]]:
    return [(mm.group(1), json.loads(mm.group(2))) for mm in MARCA.finditer(texto)]
