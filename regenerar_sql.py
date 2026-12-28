"""Vuelve a generar los .sql de salidas/ a partir de los .json ya extraídos, con la versión actual de generar_sql.py.

No llama a la IA ni se conecta a la base: solo reescribe los .sql. Úsalo después de actualizar el código.

    python regenerar_sql.py                      (todo salidas/)
    python regenerar_sql.py "salidas/CREDIT EXPORT"

El @origen (INFORME.UrlDocumento, la clave que evita cargar dos veces un informe) se conserva del .sql anterior;
si no había .sql, se arma con la ruta dentro de salidas/, igual que main.py: "<carpeta>/<archivo con extensión>".
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import generar_sql

CARPETA = Path(__file__).parent
SALIDAS = CARPETA / "salidas"
ORIGEN = re.compile(r"^SET @origen\s*:=\s*'(.*)';\s*$", re.M)


def origen_de(js: Path, sql: Path) -> str:
    if sql.exists():
        m = ORIGEN.search(sql.read_text(encoding="utf-8"))
        if m:  # deshace el escapado de generar_sql.py ('' -> ', \\ -> \)
            return re.sub(r"\\(.)|''", lambda x: x.group(1) or "'", m.group(1))
    return js.resolve().relative_to(SALIDAS.resolve()).with_suffix("").as_posix()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    rutas = [Path(r) for r in sys.argv[1:]] or [SALIDAS]
    jsons = sorted(j for r in rutas for j in (r.rglob("*.json") if r.is_dir() else [r])
                   if j.suffix == ".json" and "ejecuciones" not in j.parts)
    if not jsons:
        sys.exit("No hay .json en " + ", ".join(map(str, rutas)))
    hechos, fallos = 0, []
    for js in jsons:
        sql = js.with_suffix(".sql")
        try:
            datos = json.loads(js.read_text(encoding="utf-8"))
            generar_sql.guardar_sql(datos, origen_de(js, sql), sql)
            hechos += 1
        except Exception as e:  # un JSON dañado no detiene el resto
            fallos.append(f"{js}: {e}")
        if hechos % 500 == 0 and hechos:
            print(f"  {hechos}/{len(jsons)}...", flush=True)
    print(f"{hechos} .sql regenerados de {len(jsons)} .json.")
    for f in fallos:
        print("  ERROR", f)


if __name__ == "__main__":
    main()
