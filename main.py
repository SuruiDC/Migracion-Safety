"""Punto de entrada: por cada informe extrae los campos con IA (extraer_campos.py) y genera su script SQL
(generar_sql.py). Deja ambos archivos en salidas/<carpeta del informe>/<archivo>.json|.sql (con la extensión
del original, para que "X.doc" y "X.docx" no se pisen).

Uso:
    python main.py "<informe o carpeta>" [más rutas ...] [--rehacer] [--notas "..."]

Ejemplos:
    python main.py "C:/informes/EC MEXICO - Ago26/OPEN SOUND LATAM COLOMBIA SAS.doc"
    python main.py "C:/informes/KRELLER JUN-JUL-AGO26"          (todos los informes de la carpeta)

Reglas:
- La carpeta que contiene el informe (ej. "EC MEXICO - Ago26") define la plantilla: deja cada informe
  dentro de su carpeta original. Todos los informes van al cliente 55 (cliente de la migración).
- Si el .json de un informe ya existe, no se vuelve a pagar la extracción: solo se regenera el .sql.
  Usa --rehacer para extraer de nuevo.
- Se ignoran los temporales de Word (~$...). Si hay un PDF y un XML con el mismo nombre (Turquía),
  se procesa solo el PDF.
- Antes de empezar se comprueba el token del backend: con el token vencido el modelo inventa IDs.
- Si EXTRACCION_MONGO_URI está en .env, cada informe queda registrado en MongoDB (registro.py) con su estado y
  el lote (EXTRACCION_LOTE), identificado por un UUID y por el hash de su contenido (no por el nombre).
  Los que ya figuran como "procesado" se saltan, salvo con --rehacer.
  Si alguna sección falla, el informe queda "parcial" y en la siguiente corrida se reintentan solo esas secciones.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from pathlib import Path

import extractores
import extraer_campos
import generar_sql
import llm
import registro

CARPETA = Path(__file__).parent
SALIDAS = CARPETA / "salidas"
SECCIONES = CARPETA / "secciones.json"
MIMES_EXTRA = {".doc": extractores.MIME_DOC, ".xls": extractores.MIME_XLS, ".xml": "text/xml"}
# US$ por millón de tokens de Claude Haiku 5.5 (prompts de hasta 100K tokens), para estimar el costo cuando
# el proveedor no lo informa (anthropic, bedrock). Caché: escritura 1,25x y lectura 0,1x del precio de entrada.
PRECIO_HAIKU = {"entrada": 0.10, "cache_escritura": 0.125, "cache_lectura": 0.01, "salida": 0.50}


def costo_de(uso: dict) -> float:
    if uso.get("costo_usd"):
        return uso["costo_usd"]  # claude-cli lo informa
    return sum(uso.get(k, 0) * precio for k, precio in PRECIO_HAIKU.items()) / 1_000_000


def mime_de(ruta: Path) -> str | None:
    mime = MIMES_EXTRA.get(ruta.suffix.lower()) or mimetypes.guess_type(ruta.name)[0]
    return mime if mime in extractores.MIMES_SOPORTADOS else None


def listar_informes(rutas: list[str]) -> list[Path]:
    archivos: list[Path] = []
    for r in rutas:
        p = Path(r)
        if p.is_dir():
            archivos += sorted(x for x in p.iterdir() if x.is_file())
        elif p.is_file():
            archivos.append(p)
        else:
            print(f"No existe: {r}", file=sys.stderr)
    informes, xml_omitidos = [], 0
    for a in archivos:
        if a.name.startswith("~$") or mime_de(a) is None:
            continue
        if a.suffix.lower() == ".xml" and a.with_suffix(".pdf").exists():
            xml_omitidos += 1
            continue
        informes.append(a)
    if xml_omitidos:
        print(f"Se omiten {xml_omitidos} XML que tienen un PDF con el mismo nombre (se procesa el PDF).")
    return informes


def comprobar_token() -> bool:
    try:
        extraer_campos.backend("GET", "api/TablaMaestra/listar", query={"idsMaestro": "26"})
        return True
    except Exception as e:
        print(f"El backend no responde bien ({e}).\nRevisa EXTRACCION_COGNITO_REFRESH_TOKEN "
              "(o EXTRACCION_API_TOKEN) en .env y vuelve a ejecutar.",
              file=sys.stderr)
        return False


def rutas_salida(archivo: Path, destino: Path) -> tuple[Path, Path]:
    """salidas/<carpeta>/<archivo con extensión>.json|.sql: "X.doc" y "X.docx" no comparten salida.

    Las salidas del formato anterior (sin la extensión) se renombran si no hay ambigüedad, para no pagar
    de nuevo la extracción; si en la carpeta hay otro informe con el mismo nombre se descartan."""
    ruta_json, ruta_sql = destino / f"{archivo.name}.json", destino / f"{archivo.name}.sql"
    viejo_json, viejo_sql = destino / f"{archivo.stem}.json", destino / f"{archivo.stem}.sql"
    if not ruta_json.exists() and viejo_json.exists():
        mismo_nombre = [a for a in archivo.parent.iterdir()
                        if a.stem == archivo.stem and not a.name.startswith("~$") and mime_de(a)
                        and not (a.suffix.lower() == ".xml" and a.with_suffix(".pdf").exists())]  # Turquía: solo el PDF
        if len(mismo_nombre) == 1:
            viejo_json.rename(ruta_json)
            if viejo_sql.exists():
                viejo_sql.rename(ruta_sql)
        else:
            print(f"  hay {len(mismo_nombre)} informes llamados \"{archivo.stem}\": la salida anterior no se reutiliza")
    return ruta_json, ruta_sql


def procesar_informe(archivo: Path, secciones: dict, notas: str, rehacer: bool) -> tuple[float, bool]:
    """Devuelve (costo en US$ de la extracción, True si alguna sección falló).

    Si el .json ya existe se reutiliza; si tiene secciones con error (_errores), solo esas se extraen de nuevo."""
    origen = f"{archivo.parent.name}/{archivo.name}"  # va a INFORME.UrlDocumento y define la plantilla
    destino = SALIDAS / archivo.parent.name
    destino.mkdir(parents=True, exist_ok=True)
    ruta_json, ruta_sql = rutas_salida(archivo, destino)

    costo = 0.0
    datos = None
    if ruta_json.exists() and not rehacer:
        datos = json.loads(ruta_json.read_text(encoding="utf-8"))
        pendientes = {s: secciones[s] for s in (datos.get("_errores") or {}) if s in secciones}
        if pendientes:
            print(f"  JSON ya existe; se reintentan las secciones con error: {', '.join(pendientes)}")
        else:
            print("  JSON ya existe, se reutiliza (usa --rehacer para extraer de nuevo)")
    else:
        pendientes = secciones

    if pendientes:
        # El formato Turquía (5) es solo para los informes de clientes de Turquía (carpeta de plantilla 5)
        if generar_sql.plantilla_de(origen) == generar_sql.PLANTILLA_TURQUIA:
            nota = ("This is a Turkey-model report: every financial statement in it is format 5 "
                    "(tipoEstadoFinanciero = 5, Turquía).")
        else:
            nota = ("This is not a Turkey-client report: format 5 is not allowed. Classify a credit-report layout as "
                    "format 2 (only totals) or format 1 (with detail rows), as the balances instructions explain.")
        notas = (notas + "\n" if notas else "") + nota
        peticion = extraer_campos.validar_request({"fileKey": str(archivo), "mimeType": mime_de(archivo),
                                                   "secciones": pendientes, "prompt": notas})
        nuevos, uso = extraer_campos.procesar(peticion, archivo.read_bytes())
        costo = costo_de(uso)
        if datos is None:  # extracción completa
            datos = nuevos
            datos["_consumo"] = {"modelo": llm.MODELO, "proveedor": llm.PROVEEDOR, "costo_usd": round(costo, 5), **uso}
        else:  # reintento: reemplaza solo las secciones pedidas
            for seccion in pendientes:
                datos[seccion] = nuevos.get(seccion)
            datos.pop("_errores", None)
            if nuevos.get("_errores"):
                datos["_errores"] = nuevos["_errores"]
            if nuevos.get("_avisos"):
                datos["_avisos"] = (datos.get("_avisos") or []) + nuevos["_avisos"]
            c = datos.setdefault("_consumo", {})
            c["costo_usd"] = round(c.get("costo_usd", 0) + costo, 5)
            c.setdefault("reintentos", []).append({"secciones": list(pendientes), "costo_usd": round(costo, 5), **uso})
        ruta_json.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  extracción: {uso['llamadas']} llamadas, entrada {uso['entrada'] + uso['cache_escritura'] + uso['cache_lectura']}"
              f" tokens, salida {uso['salida']} tokens, US${costo:.4f}")

    errores = datos.get("_errores") or {}
    for seccion, error in errores.items():
        print(f"  ERROR en {seccion}: {error}")

    sc = generar_sql.guardar_sql(datos, origen, ruta_sql)
    print(f"  -> {ruta_json.relative_to(CARPETA)}\n  -> {ruta_sql.relative_to(CARPETA)}")
    for aviso in sc.avisos:
        print(f"  aviso: {aviso}")
    return costo, bool(errores)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rutas", nargs="+", help="informes o carpetas de informes")
    ap.add_argument("--rehacer", action="store_true", help="extraer de nuevo aunque ya exista el .json")
    ap.add_argument("--notas", default="", help="notas adicionales para el modelo")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    informes = listar_informes(args.rutas)
    if not informes:
        sys.exit("No hay informes para procesar.")
    if not comprobar_token():
        sys.exit(1)

    try:
        reg = registro.Registro()
    except registro.ErrorRegistro as e:
        sys.exit(str(e))
    print(f"Registro en MongoDB: lote {reg.lote}" if reg.activo else "Registro en MongoDB: desactivado (sin EXTRACCION_MONGO_URI)")

    secciones = json.loads(SECCIONES.read_text(encoding="utf-8"))
    total, fallidos, parciales, saltados = 0.0, [], [], 0
    for i, archivo in enumerate(informes, 1):
        origen = f"{archivo.parent.name}/{archivo.name}"
        print(f"[{i}/{len(informes)}] {origen}")
        hash_ = registro.huella(archivo.read_bytes())
        doc = reg.buscar(hash_, origen)
        if doc and doc.get("ruta") not in (None, origen):
            print(f"  mismo contenido que {doc['ruta']} (registro {doc['_id']})")
        if not args.rehacer and doc and doc.get("estado") == registro.PROCESADO:
            print("  ya figura como procesado en MongoDB, se salta (usa --rehacer para repetirlo)")
            saltados += 1
            continue
        doc = reg.marcar(doc, archivo.name, origen, hash_, registro.PROCESANDO)
        try:
            costo, con_errores = procesar_informe(archivo, secciones, args.notas, args.rehacer)
            total += costo
            if con_errores:
                parciales.append(archivo.name)
            reg.marcar(doc, archivo.name, origen, hash_, registro.PARCIAL if con_errores else registro.PROCESADO)
        except llm.anthropic.AuthenticationError:
            reg.marcar(doc, archivo.name, origen, hash_, registro.ERROR)
            sys.exit("La API key de Anthropic falta o no es válida (ANTHROPIC_API_KEY en .env).")
        except Exception as e:  # un informe con problemas no detiene el resto
            print(f"  FALLÓ: {type(e).__name__}: {e}")
            reg.marcar(doc, archivo.name, origen, hash_, registro.ERROR)
            fallidos.append(archivo.name)
    hechos = len(informes) - len(fallidos) - len(parciales) - saltados
    print(f"\nListo: {hechos} procesados, {len(parciales)} parciales, {saltados} saltados, {len(fallidos)} con error,"
          f" de {len(informes)}. Costo total US${total:.4f} (modelo {llm.MODELO})")
    if parciales:
        print("Parciales (alguna sección falló; vuelve a ejecutar para reintentarlas): " + ", ".join(parciales))
    if fallidos:
        print("Fallaron: " + ", ".join(fallidos))

if __name__ == "__main__":
    main()
