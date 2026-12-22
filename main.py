"""Punto de entrada: por cada informe extrae los campos con IA (extraer_campos.py) y genera su script SQL
(generar_sql.py). Deja ambos archivos en salidas/<carpeta del informe>/.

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
  el lote (EXTRACCION_LOTE). Los que ya figuran como "procesado" se saltan, salvo con --rehacer.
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
        print(f"El backend no responde bien ({e}).\nActualiza EXTRACCION_API_TOKEN en .env y vuelve a ejecutar.",
              file=sys.stderr)
        return False


def procesar_informe(archivo: Path, secciones: dict, notas: str, rehacer: bool) -> float:
    """Devuelve el costo en US$ de la extracción (0 si se reutilizó el .json)."""
    origen = f"{archivo.parent.name}/{archivo.name}"  # va a INFORME.UrlDocumento y define la plantilla
    destino = SALIDAS / archivo.parent.name
    destino.mkdir(parents=True, exist_ok=True)
    ruta_json, ruta_sql = destino / f"{archivo.stem}.json", destino / f"{archivo.stem}.sql"

    costo = 0.0
    if ruta_json.exists() and not rehacer:
        print("  JSON ya existe, se reutiliza (usa --rehacer para extraer de nuevo)")
        datos = json.loads(ruta_json.read_text(encoding="utf-8"))
    else:
        peticion = extraer_campos.validar_request({"fileKey": str(archivo), "mimeType": mime_de(archivo),
                                                   "secciones": secciones, "prompt": notas})
        datos, uso = extraer_campos.procesar(peticion, archivo.read_bytes())
        datos["_consumo"] = {"modelo": llm.MODELO, "proveedor": llm.PROVEEDOR, "costo_usd": round(costo_de(uso), 5), **uso}
        ruta_json.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
        costo = costo_de(uso)
        print(f"  extracción: {uso['llamadas']} llamadas, entrada {uso['entrada'] + uso['cache_escritura'] + uso['cache_lectura']}"
              f" tokens, salida {uso['salida']} tokens, US${costo:.4f}")
        for seccion, error in (datos.get("_errores") or {}).items():
            print(f"  ERROR en {seccion}: {error}")

    sc = generar_sql.guardar_sql(datos, origen, ruta_sql)
    print(f"  -> {ruta_json.relative_to(CARPETA)}\n  -> {ruta_sql.relative_to(CARPETA)}")
    for aviso in sc.avisos:
        print(f"  aviso: {aviso}")
    return costo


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
    total, fallidos, saltados = 0.0, [], 0
    for i, archivo in enumerate(informes, 1):
        origen = f"{archivo.parent.name}/{archivo.name}"
        print(f"[{i}/{len(informes)}] {origen}")
        if not args.rehacer and reg.estado(origen) == registro.PROCESADO:
            print("  ya figura como procesado en MongoDB, se salta (usa --rehacer para repetirlo)")
            saltados += 1
            continue
        reg.marcar(origen, archivo.name, registro.PROCESANDO)
        try:
            total += procesar_informe(archivo, secciones, args.notas, args.rehacer)
            reg.marcar(origen, archivo.name, registro.PROCESADO)
        except llm.anthropic.AuthenticationError:
            reg.marcar(origen, archivo.name, registro.ERROR)
            sys.exit("La API key de Anthropic falta o no es válida (ANTHROPIC_API_KEY en .env).")
        except Exception as e:  # un informe con problemas no detiene el resto
            print(f"  FALLÓ: {type(e).__name__}: {e}")
            reg.marcar(origen, archivo.name, registro.ERROR)
            fallidos.append(archivo.name)
    hechos = len(informes) - len(fallidos) - saltados
    print(f"\nListo: {hechos} procesados, {saltados} saltados, {len(fallidos)} con error, de {len(informes)}."
          f" Costo total US${total:.4f} (modelo {llm.MODELO})")
    if fallidos:
        print("Fallaron: " + ", ".join(fallidos))


if __name__ == "__main__":
    main()
