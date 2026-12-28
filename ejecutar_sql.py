"""Ejecuta en MySQL los .sql que generó main.py, uno por uno y cada uno en su propia conexión.

Uso:
    python ejecutar_sql.py --probar                  (todo salidas/, sin guardar nada: valida y deshace)
    python ejecutar_sql.py                           (todo salidas/, guardando)
    python ejecutar_sql.py "salidas/CREDIT EXPORT PRUEBA" --limite 5
    python ejecutar_sql.py "salidas/CREDIT EXPORT PRUEBA/X.doc.sql"
    python ejecutar_sql.py --reintentar salidas/ejecuciones/ejecucion_AAAAMMDD_HHMMSS.csv
    python ejecutar_sql.py --parte 2/3               (entre 3 personas con la misma carpeta salidas/: cada una
                                                      ejecuta su parte 1/3, 2/3 o 3/3; nunca se solapan)

Qué hace con cada script:
- Al arrancar lee en memoria las compañías, directivos e informes existentes (memoria.py) y resuelve ahí los Id:
  los scripts no recorren las tablas. Si el informe ya existe, no lo ejecuta: queda "ya_existia".
- Lo ejecuta completo. Si cualquier sentencia falla, deshace todo ese informe (ROLLBACK) y sigue con el
  siguiente: nunca queda un informe a medias. Queda "error" con el mensaje de MySQL.
- Lee la verificación del final del script: si alguna tabla no tiene las filas esperadas queda "revisar"
  (ya guardado: revísalo en la aplicación); si todo cuadra, "ok".
- Con --probar quita el COMMIT y deshace al final: sirve para encontrar errores en la base real sin guardar
  nada. Los AUTO_INCREMENT avanzan igual (quedan huecos en los Id), lo que es inofensivo.

Deja un CSV por corrida en salidas/ejecuciones/ (archivo, estado, IdInforme, segundos, detalle). Con --reintentar se
vuelven a ejecutar solo los que en esa corrida quedaron "error".

Conexión en .env: EXTRACCION_DB_HOST, EXTRACCION_DB_PORT (3306), EXTRACCION_DB_USER, EXTRACCION_DB_PASSWORD,
EXTRACCION_DB_NAME. La clave nunca se imprime.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import pymysql
from dotenv import load_dotenv

from memoria import Memoria, marcas

CARPETA = Path(__file__).parent
load_dotenv(CARPETA / ".env")
SALIDAS = CARPETA / "salidas"

ORIGEN = re.compile(r"^SET @origen\s*:=.*;\s*$", re.M)
COMMIT = re.compile(r"^COMMIT;\s*$", re.M)
REFRESCAR_CADA = 1000  # scripts entre lecturas de la memoria
YA_MIGRADO = (1242, 1172)  # guarda de idempotencia del script: 1242 en scripts viejos (SET := subconsulta), 1172 en los nuevos (SELECT ... INTO)


def conectar():
    faltan = [k for k in ("EXTRACCION_DB_HOST", "EXTRACCION_DB_USER", "EXTRACCION_DB_NAME") if not os.getenv(k)]
    if faltan:
        sys.exit(f"Falta en .env: {', '.join(faltan)}")
    return pymysql.connect(
        host=os.environ["EXTRACCION_DB_HOST"], port=int(os.getenv("EXTRACCION_DB_PORT") or 3306),
        user=os.environ["EXTRACCION_DB_USER"], password=os.getenv("EXTRACCION_DB_PASSWORD") or "",
        database=os.environ["EXTRACCION_DB_NAME"], charset="utf8mb4", autocommit=False,
        client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS, connect_timeout=20, read_timeout=300,
    )


def linea_origen(texto: str) -> str | None:
    """La sentencia 'SET @origen := ...;' del script, tal cual (con su mismo escapado)."""
    m = ORIGEN.search(texto)
    return m.group(0).strip() if m else None


def valor_origen(linea: str) -> str:
    """De "SET @origen := 'A/B''s.doc';" saca A/B's.doc (deshace el escapado de generar_sql.py)."""
    v = linea.split(":=", 1)[1].strip().rstrip(";").strip()[1:-1]
    return re.sub(r"\\(.)|''", lambda m: m.group(1) or "'", v)


VARIABLE = re.compile(r"@[A-Za-z_]\w*")


class Conexion:
    """Una sola conexión para todos los scripts: abrir una nueva cuesta ~1,5 s por la latencia hasta el servidor.
    Si se cae, se vuelve a abrir en el siguiente script."""
    def __init__(self):
        self.cn = None

    def obtener(self):
        if self.cn is None:
            self.cn = conectar()
            with self.cn.cursor() as cur:
                cur.execute("SET SESSION innodb_lock_wait_timeout = 15")  # ante un bloqueo, rendirse pronto
        return self.cn

    def descartar(self):
        if self.cn is not None:
            try:
                self.cn.close()
            except Exception:
                pass
        self.cn = None


def ejecutar(archivo: Path, probar: bool, mem: Memoria | None = None,
             conexion: Conexion | None = None) -> tuple[str, str, str]:
    """Devuelve (estado, IdInforme, detalle). Con mem, los Id existentes vienen de la memoria (sin recorrer tablas).
    Con conexion, reutiliza la misma conexión (más rápido); sin ella abre y cierra una propia."""
    texto = archivo.read_text(encoding="utf-8")
    origen = linea_origen(texto)
    if not origen:
        return "error", "", "el script no tiene SET @origen (¿no lo generó generar_sql.py?)"
    if mem is not None:
        if mem.ya_migrado(valor_origen(origen)):
            return "ya_existia", "", "ya estaba en INFORME al leer la memoria"
        texto, _, _ = mem.resolver_texto(texto)
    if probar:
        texto = COMMIT.sub("-- COMMIT quitado por --probar", texto)
    # Todo en un solo envío: limpiar las variables @ que usa este script (la conexión viene del script anterior),
    # @origen y los Id máximos de la memoria. Cada ida y vuelta al servidor cuesta ~0,2 s.
    variables = sorted(set(VARIABLE.findall(texto)) - {"@MaxIdCompania", "@MaxIdDirectorio", "@MaxIdInforme"})
    previo = [f"SET {', '.join(f'{v} := NULL' for v in variables)};"] if variables else []
    previo.append(origen if origen.endswith(";") else origen + ";")
    if mem is not None:
        previo.append(mem.variables_sql() + ";")
    propia = conexion is None
    conexion = conexion or Conexion()
    cn = conexion.obtener()
    try:
        with cn.cursor() as cur:
            if mem is None:  # sin memoria: revisión completa (recorre INFORME)
                cur.execute(origen.rstrip(";"))
                cur.execute("SELECT IdInforme FROM INFORME WHERE UrlDocumento = @origen AND IFNULL(SoftDelete,0) = 0 LIMIT 1")
                fila = cur.fetchone()
                if fila:
                    return "ya_existia", str(fila[0]), ""
            resultados = []
            cur.execute("\n".join(previo) + "\n" + texto)  # sin parámetros: pymysql no toca los % del texto
            while True:
                if cur.description:
                    resultados.append((tuple(d[0] for d in cur.description), cur.fetchall()))
                if not cur.nextset():
                    break
        id_informe, revisar = "", []
        for columnas, filas in resultados:
            if "IdInforme" in columnas and filas:
                id_informe = str(filas[0][columnas.index("IdInforme")])
            if "estado" in columnas and "tabla" in columnas:
                i, t = columnas.index("estado"), columnas.index("tabla")
                revisar += [f"{f[t]} esperado {f[columnas.index('esperado')]}, insertado {f[columnas.index('insertado')]}"
                            for f in filas if f[i] != "OK"]
        if probar:
            cn.rollback()
        if revisar:
            return ("revisar" if not probar else "revisar_prueba"), id_informe, "; ".join(revisar)
        return ("ok" if not probar else "ok_prueba"), id_informe, ""
    except pymysql.MySQLError as e:
        try:  # deshacer el informe y soltar sus candados GET_LOCK, para dejar la conexión limpia
            cn.rollback()
            with cn.cursor() as cur:
                cur.execute("DO RELEASE_ALL_LOCKS()")
        except pymysql.MySQLError:
            conexion.descartar()  # conexión rota: MySQL deshace solo lo pendiente; se reabre en el siguiente
        codigo = e.args[0] if e.args else ""
        if codigo in YA_MIGRADO:
            return "ya_existia", "", "la guarda de idempotencia del script lo detuvo"
        if isinstance(e, pymysql.OperationalError) and codigo in (2006, 2013, 2055):
            conexion.descartar()
            return "error", "", f"conexión perdida (MySQL {codigo}); --reintentar es seguro: si alcanzó a guardarse queda ya_existia"
        return "error", "", f"MySQL {codigo}: {e.args[1] if len(e.args) > 1 else e}"
    finally:
        if propia:
            conexion.descartar()


def sentencias(texto: str) -> list[str]:
    """Parte un script en sentencias: corta en ';' fuera de comillas y descarta los comentarios '-- '."""
    salida, actual, i, n, en_texto = [], [], 0, len(texto), False
    while i < n:
        ch = texto[i]
        if en_texto:
            actual.append(ch)
            if ch == "\\" and i + 1 < n:
                actual.append(texto[i + 1]); i += 1
            elif ch == "'":
                if i + 1 < n and texto[i + 1] == "'":
                    actual.append("'"); i += 1
                else:
                    en_texto = False
        elif ch == "'":
            en_texto = True; actual.append(ch)
        elif ch == "-" and texto.startswith("-- ", i):
            fin = texto.find("\n", i)
            i = n if fin < 0 else fin
            continue
        elif ch == ";":
            s = "".join(actual).strip()
            if s:
                salida.append(s)
            actual = []
        else:
            actual.append(ch)
        i += 1
    if "".join(actual).strip():
        salida.append("".join(actual).strip())
    return salida


def _detalle_bloqueo(cur, tabla: str, sentencia: str) -> None:
    """Tras un bloqueo: ¿la tabla tiene triggers? ¿la fila está tomada por otra conexión? ¿y otras filas?
    Usa SELECT ... FOR UPDATE NOWAIT: responde al instante y no modifica nada."""
    print(f"\nDetalle del bloqueo en {tabla}:")
    try:
        cur.execute("SELECT TRIGGER_NAME, ACTION_TIMING, EVENT_MANIPULATION FROM information_schema.TRIGGERS "
                    "WHERE EVENT_OBJECT_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = %s", (tabla,))
        trig = cur.fetchall()
        print("  Triggers: " + (", ".join(f"{t[0]} ({t[1]} {t[2]})" for t in trig) if trig else "ninguno visible"))
    except pymysql.MySQLError as e:
        print(f"  Triggers: no se pudieron consultar (MySQL {e.args[0]})")
    m = re.search(r"WHERE\s+(Id\w+)\s*=\s*(@\w+)", sentencia)
    if not m:
        return
    col, var = m.groups()
    cur.execute(f"SELECT {var}")
    valor = cur.fetchone()[0]
    cur.execute(f"SELECT MIN({col}), MAX({col}) FROM {tabla}")
    minimo, maximo = cur.fetchone()
    pruebas = [("la fila del script", valor), ("la primera fila", minimo), ("la del medio", (minimo + maximo) // 2 if minimo and maximo else None),
               ("la última fila", maximo)]
    for nombre, v in pruebas:
        if v is None:
            continue
        try:
            cur.execute(f"SELECT {col} FROM {tabla} WHERE {col} >= %s ORDER BY {col} LIMIT 1 FOR UPDATE NOWAIT", (v,))
            fila = cur.fetchone()
            print(f"  {nombre} ({col} {fila[0] if fila else v}): libre")
        except pymysql.MySQLError as e:
            estado = "BLOQUEADA por otra conexión" if e.args and e.args[0] == 3572 else f"MySQL {e.args[0]}: {e.args[1] if len(e.args) > 1 else ''}"
            print(f"  {nombre} ({col} {v}): {estado}")


def diagnosticar(archivo: Path, mem: Memoria | None = None) -> None:
    """Corre un script sentencia por sentencia, esperando como máximo 10 s cada bloqueo, y lo deshace todo.
    Dice en qué sentencia (y tabla) se traba y muestra las conexiones abiertas de este mismo usuario."""
    texto = COMMIT.sub("", archivo.read_text(encoding="utf-8"))
    if mem is not None:
        texto, hits, total = mem.resolver_texto(texto)
        print(f"Memoria: {hits} de {total} compañías/directivos ya existían y no se buscan en SQL")
    t0 = time.time()
    cn = conectar()
    t_conexion = time.time() - t0
    try:
        with cn.cursor() as cur:
            idas = []
            for _ in range(5):
                t0 = time.time()
                cur.execute("SELECT 1")
                cur.fetchone()
                idas.append(time.time() - t0)
            print(f"Red: abrir la conexión {t_conexion:.2f} s; ida y vuelta al servidor {min(idas) * 1000:.0f} ms"
                  f" (mín.) / {sum(idas) / 5 * 1000:.0f} ms (media)")
            cur.execute("SELECT ID, HOST, DB, COMMAND, TIME, STATE, LEFT(INFO, 60) FROM information_schema.PROCESSLIST "
                        "WHERE ID <> CONNECTION_ID() ORDER BY TIME DESC")
            otras = cur.fetchall()
            print(f"Otras conexiones abiertas de {os.getenv('EXTRACCION_DB_USER')}: {len(otras)}")
            for o in otras:
                print(f"  ID {o[0]}  {o[1]}  db={o[2]}  {o[3]} hace {o[4]} s  {o[5] or ''}  {o[6] or ''}")
            cur.execute("SELECT HOST FROM information_schema.PROCESSLIST WHERE ID = CONNECTION_ID()")
            print(f"Esta conexión (tu PC) sale desde: {cur.fetchone()[0].rsplit(':', 1)[0]}")
            cur.execute("SELECT @@hostname, @@port, DATABASE(), @@transaction_isolation, CURRENT_USER()")
            print("Servidor {}:{}  base {}  aislamiento {}  usuario {}".format(*cur.fetchone()))
            try:  # quién tiene filas bloqueadas, por conexión y tabla (puede requerir permisos que no haya)
                cur.execute("SELECT t.PROCESSLIST_ID, l.OBJECT_NAME, l.LOCK_MODE, COUNT(*) FROM performance_schema.data_locks l "
                            "JOIN performance_schema.threads t ON t.THREAD_ID = l.THREAD_ID "
                            "WHERE l.LOCK_TYPE = 'RECORD' GROUP BY 1, 2, 3 ORDER BY 1, 2")
                bloqueos = cur.fetchall()
                print("Conexiones con filas bloqueadas:" if bloqueos else "Ninguna conexión tiene filas bloqueadas ahora.")
                for b in bloqueos:
                    print(f"  ID {b[0]}  tabla {b[1]}  {b[2]}  ({b[3]} bloqueos)")
            except pymysql.MySQLError as e:
                print(f"(No se pudo ver quién bloquea: MySQL {e.args[0]})")
            cur.execute("SET SESSION innodb_lock_wait_timeout = 10")
            if mem is not None:
                cur.execute(mem.variables_sql())
            lista = sentencias(texto)
            tiempos = []
            for k, s in enumerate(lista, 1):
                t0 = time.time()
                try:
                    cur.execute(s)
                    while cur.nextset():
                        pass
                    tiempos.append((time.time() - t0, k, s))
                except pymysql.MySQLError as e:
                    m = re.search(r"\b(?:INTO|UPDATE|FROM)\s+`?(\w+)", s, re.I)
                    tabla = m.group(1) if m else None
                    print(f"\nSe detuvo en la sentencia {k} de {len(lista)} tras {time.time() - t0:.0f} s"
                          f" (tabla {tabla or '?'}):\n  {s[:300]}\n  MySQL {e.args[0]}: {e.args[1] if len(e.args) > 1 else e}")
                    if e.args and e.args[0] == 1205 and tabla:
                        _detalle_bloqueo(cur, tabla, s)
                    return
            print(f"\nLas {len(lista)} sentencias corrieron sin bloqueos (se deshizo todo)"
                  f" en {sum(t for t, _, _ in tiempos):.1f} s. Las más lentas:")
            for t, k, s in sorted(tiempos, key=lambda x: x[0], reverse=True)[:8]:
                corta = re.sub(r"'[^']{40,}'", "'...'", s)  # oculta los textos largos
                print(f"  {t:5.2f} s  sentencia {k}: {corta[:200]}")
    finally:
        cn.rollback()
        cn.close()


def listar(rutas: list[str], reintentar: str | None) -> list[Path]:
    if reintentar:
        with open(reintentar, encoding="utf-8-sig", newline="") as f:
            return [CARPETA / r["archivo"] for r in csv.DictReader(f) if r["estado"] == "error"]
    archivos = []
    for r in (rutas or [str(SALIDAS)]):
        p = Path(r)
        archivos += sorted(p.rglob("*.sql")) if p.is_dir() else [p]
    return [a for a in archivos if a.suffix.lower() == ".sql"]


def parte(archivos: list[Path], texto: str) -> list[Path]:
    """'2/3' -> los scripts que tocan a la persona 2 de 3. El reparto depende solo de la ruta dentro de salidas/
    (no del orden ni de la PC), así que con la misma carpeta cada persona obtiene un grupo distinto y completo."""
    m = re.fullmatch(r"(\d+)/(\d+)", texto.strip())
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        sys.exit("--parte debe ser N/TOTAL, por ejemplo 1/3")
    n, total = int(m.group(1)), int(m.group(2))

    def clave(a: Path) -> str:
        try:
            return a.resolve().relative_to(SALIDAS.resolve()).as_posix()
        except ValueError:
            return a.name
    return [a for a in archivos if int(hashlib.md5(clave(a).encode("utf-8")).hexdigest(), 16) % total == n - 1]


def cargar_memoria() -> Memoria:
    print("Leyendo compañías, directivos e informes existentes (una sola vez, sin bloquear)...", flush=True)
    cn = conectar()
    try:
        mem = Memoria.cargar(cn)
    finally:
        cn.close()
    print("  " + mem.resumen())
    return mem


def _buscar_sql(cur, d: dict) -> int | None:
    """La búsqueda completa que haría el script sin memoria (recorre la tabla). Solo para --validar-memoria."""
    def uno(sql, params):
        cur.execute(sql, params)
        fila = cur.fetchone()
        return fila[0] if fila else None
    pais = d.get("pais")
    if d.get("t") == "cia":
        if d.get("doc"):
            hit = uno("SELECT IdCompania FROM COMPANIA WHERE IFNULL(SoftDelete,0) = 0" + (" AND IdPais = %s" if pais else "") +
                      " AND REGEXP_REPLACE(NumeroDocumento, '[^0-9A-Za-z]', '') = %s ORDER BY IdCompania LIMIT 1",
                      ((pais,) if pais else ()) + (d["doc"],))
            if hit:
                return hit
        return uno("SELECT IdCompania FROM COMPANIA WHERE IFNULL(SoftDelete,0) = 0 AND NombreCompleto = %s"
                   " ORDER BY IdCompania LIMIT 1", (d.get("nom"),)) if d.get("nom") else None
    for doc in d.get("docs") or []:
        hit = uno("SELECT IdDirectorioEjecutivo FROM DIRECTORIO_EJECUTIVO WHERE IFNULL(SoftDelete,0) = 0"
                  " AND (REGEXP_REPLACE(NumeroDocumento, '[^0-9A-Za-z]', '') = %s OR REGEXP_REPLACE(TaxNum, '[^0-9A-Za-z]', '') = %s)"
                  " ORDER BY IdDirectorioEjecutivo LIMIT 1", (doc, doc))
        if hit:
            return hit
    if not d.get("nom"):
        return None
    return uno("SELECT IdDirectorioEjecutivo FROM DIRECTORIO_EJECUTIVO WHERE IFNULL(SoftDelete,0) = 0 AND NombreCompleto = %s"
               + (" AND IdPais = %s" if pais else "") + " ORDER BY IdDirectorioEjecutivo LIMIT 1",
               (d["nom"],) + ((pais,) if pais else ()))


def validar_memoria(archivos: list[Path], n: int) -> None:
    """Compara, para n búsquedas al azar de los scripts, lo que encuentra la memoria contra la búsqueda SQL completa.
    Solo lee. Lo grave es 'FALTA EN MEMORIA': SQL la encuentra y la memoria no (el script crearía un duplicado)."""
    import random
    todas = {}
    for a in archivos:
        for _, d in marcas(a.read_text(encoding="utf-8")):
            todas[json.dumps(d, sort_keys=True)] = d
    muestra = random.Random(1).sample(list(todas.values()), min(n, len(todas)))
    mem = cargar_memoria()
    cuenta = {"iguales": 0, "solo memoria": 0, "FALTA EN MEMORIA": 0, "Id distinto": 0}
    cn = conectar()
    try:
        with cn.cursor() as cur:
            for k, d in enumerate(muestra, 1):
                m_id, s_id = mem.buscar(d), _buscar_sql(cur, d)
                clase = ("iguales" if m_id == s_id else "solo memoria" if s_id is None
                         else "FALTA EN MEMORIA" if m_id is None else "Id distinto")
                cuenta[clase] += 1
                if clase != "iguales":
                    print(f"  {clase}: {d.get('t')} {d.get('nom')!r} doc={d.get('doc') or d.get('docs')} pais={d.get('pais')}"
                          f" -> memoria {m_id}, SQL {s_id}")
                if k % 10 == 0:
                    print(f"  ...{k}/{len(muestra)}", flush=True)
    finally:
        cn.rollback()
        cn.close()
    print(f"\n{len(muestra)} búsquedas comparadas (de {len(todas)} distintas en los scripts): "
          + ", ".join(f"{v} {k}" for k, v in cuenta.items()))
    print("Todo bien si no hay 'FALTA EN MEMORIA' ni 'Id distinto'. 'solo memoria' = el nombre difiere solo en"
          " tildes, mayúsculas o espacios: reutiliza la compañía existente en vez de duplicarla.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rutas", nargs="*", help="archivos .sql o carpetas (por defecto salidas/)")
    ap.add_argument("--probar", action="store_true", help="ejecuta y deshace: no guarda nada")
    ap.add_argument("--limite", type=int, help="ejecuta solo los primeros N")
    ap.add_argument("--reintentar", metavar="CSV", help="reejecuta solo los 'error' de una corrida anterior")
    ap.add_argument("--si", action="store_true", help="no pedir confirmación")
    ap.add_argument("--parte", metavar="N/TOTAL", help="reparto entre personas, p. ej. 1/3, 2/3 y 3/3")
    ap.add_argument("--diagnostico", action="store_true",
                    help="corre el primer script sentencia por sentencia, sin guardar, y dice dónde se traba")
    ap.add_argument("--sin-memoria", action="store_true",
                    help="no leer compañías/directivos al arrancar: cada script busca en SQL recorriendo las tablas (lento)")
    ap.add_argument("--validar-memoria", type=int, nargs="?", const=40, metavar="N",
                    help="compara N búsquedas (40 por defecto) en memoria contra SQL; solo lee")
    args = ap.parse_args()
    if args.validar_memoria:
        validar_memoria(listar(args.rutas, None), args.validar_memoria)
        return
    if args.diagnostico:
        archivos = listar(args.rutas, args.reintentar)
        if not archivos:
            sys.exit("No hay scripts .sql.")
        print(f"Diagnóstico con {archivos[0].name} (no se guarda nada)")
        diagnosticar(archivos[0], None if args.sin_memoria else cargar_memoria())
        return

    archivos = listar(args.rutas, args.reintentar)
    if args.parte:
        archivos = parte(archivos, args.parte)
    archivos = archivos[: args.limite]
    if not archivos:
        sys.exit("No hay scripts .sql que ejecutar.")
    destino = f"{os.getenv('EXTRACCION_DB_USER')}@{os.getenv('EXTRACCION_DB_HOST')}:{os.getenv('EXTRACCION_DB_PORT') or 3306}/{os.getenv('EXTRACCION_DB_NAME')}"
    modo = "PRUEBA (se deshace todo)" if args.probar else "GUARDANDO"
    print(f"{len(archivos)} scripts{f' (parte {args.parte})' if args.parte else ''} → {destino}  [{modo}]")
    if not args.si and not args.probar and input("Escribe SI para continuar: ").strip().upper() != "SI":
        sys.exit("Cancelado.")
    conectar().close()  # falla aquí, antes de empezar, si la conexión no sirve
    mem = None if args.sin_memoria else cargar_memoria()

    carpeta_log = SALIDAS / "ejecuciones"
    carpeta_log.mkdir(parents=True, exist_ok=True)
    log = carpeta_log / f"ejecucion_{datetime.now():%Y%m%d_%H%M%S}{'_prueba' if args.probar else ''}.csv"
    cuenta: dict[str, int] = {}
    inicio, en_scripts = time.time(), 0.0
    conexion = Conexion()
    with open(log, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["archivo", "estado", "IdInforme", "segundos", "detalle"])
        for i, a in enumerate(archivos, 1):
            if mem is not None and i > 1 and (i - 1) % REFRESCAR_CADA == 0:
                mem = cargar_memoria()  # así las búsquedas SQL por Id nuevos siguen siendo pocas
            t0 = time.time()
            try:
                estado, id_inf, detalle = ejecutar(a, args.probar, mem, conexion)
            except pymysql.OperationalError as e:  # no se pudo conectar: se anota y se sigue
                conexion.descartar()
                estado, id_inf, detalle = "error", "", f"conexión: {e}"
            seg = time.time() - t0
            en_scripts += seg
            cuenta[estado] = cuenta.get(estado, 0) + 1
            try:
                nombre = str(a.resolve().relative_to(CARPETA))
            except ValueError:
                nombre = str(a)
            w.writerow([nombre, estado, id_inf, f"{seg:.1f}", detalle])
            f.flush()
            extra = f" IdInforme {id_inf}" if id_inf else ""
            print(f"[{i}/{len(archivos)}] {estado:<14}{extra}  {seg:5.1f} s  {a.name}" + (f"\n    {detalle}" if detalle else ""))
    conexion.descartar()
    resumen = ", ".join(f"{v} {k}" for k, v in sorted(cuenta.items()))
    total, por = time.time() - inicio, en_scripts / max(len(archivos), 1)
    print(f"\nListo en {total:.0f} s ({por:.1f} s por script sin contar la lectura inicial; 15.000 scripts serían"
          f" ~{por * 15000 / 3600:.1f} h en total): {resumen}.\nLog: {log}")
    if cuenta.get("error"):
        print(f'Para reintentar solo los fallidos: python ejecutar_sql.py --reintentar "{log}"')


if __name__ == "__main__":
    main()
