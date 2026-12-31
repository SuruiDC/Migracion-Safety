"""Etapa B (prueba): convierte la salida JSON de extraer_campos.py en un script SQL (MySQL 8) que inserta
el informe en las tablas de SafetyReport. No se conecta a ninguna base: solo escribe el .sql.

Uso:
  python generar_sql.py --json salida.json --origen "EC MEXICO - Ago26/CAPRIS SA.doc" --salida capris.sql

- Todo el informe va en una transacción.
- Idempotente: INFORME.UrlDocumento guarda --origen; si ya existe un informe con ese origen, el script se detiene.
- Compañías (investigada, proveedores, relacionadas, directorio) y bancos se buscan antes de crearse.
- Los valores que el equipo aún debe definir van como variables @ al inicio del script.
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import hashlib
import json
from decimal import ROUND_DOWN, Decimal
import re
import sys
import unicodedata
import zipfile
from pathlib import Path

CARPETA = Path(__file__).parent

# Plantilla (maestro 39) según la carpeta de origen del informe.
PLANTILLAS = {"CREDIT EXPORT": 2, "EC MEXICO": 3, "ESTUDIOS COMERCIALES": 3, "KRELLER": 4, "TURQUIA": 5, "TURK": 5, "SAFETY": 1}
PLANTILLA_CREDIT_EXPORT = 2
PLANTILLA_EC_MEXICO = 3
PLANTILLA_KRELLER = 4
PLANTILLA_TURQUIA = 5  # todo balance de un informe de esta carpeta es estado financiero Turquía (5)


def plantilla_de(origen: str):
    """Plantilla (maestro 39) según la carpeta de "carpeta/archivo"; None si no corresponde a ningún modelo."""
    carpeta = origen.replace("\\", "/").split("/")[0].upper()
    return next((v for k, v in PLANTILLAS.items() if k in carpeta), None)

# Largo de las columnas varchar que reciben texto libre: si se excede, se corta y se avisa.
LARGOS = {
    "INFORME.Nombre": 255, "INFORME.NombreComercial": 255, "INFORME.TaxNum": 100, "INFORME.Ubigeo": 150,
    "INFORME.PaginaWeb": 512, "INFORME.FechaConstitucion": 255, "INFORME.CiudadRegistro": 255,
    "INFORME.IdNotaria": 255, "INFORME.IdNotario": 255, "INFORME.IdRegistro": 255, "INFORME.IdPlazo": 50,
    "INFORME.FechaUltimoIncremento": 255, "INFORME.ComentarioCapitalInicial": 255,
    "INFORME.ComentarioPatrimonioNeto": 255, "INFORME.TipoAcciones": 255, "INFORME.Actividad": 255,
    "INFORME.UrlDocumento": 500, "INFORME.CodigoPostal": 50, "INFORME.CodigoNace": 10, "INFORME_CAMPOS_EXTRA.DomicilioFiscal": 512,
    "INFORME_CAMPOS_EXTRA.Terminos": 512, "INFORME_CAMPOS_EXTRA.ContactoInformacion": 512, "INFORME_CAMPOS_EXTRA.HorasOficina": 512,
    "COMPANIA.NombreCompleto": 255, "COMPANIA.NumeroDocumento": 255, "COMPANIA.Telefono": 128,
    "COMPANIA.Direccion": 255, "COMPANIA.CiudadProvinciaEstado": 255, "COMPANIA.CodigoPostal": 32,
    "COMPANIA.NombreComercial": 255, "BANCO.Nombre": 255, "BANCO.Telefono": 128,
    "PEDIDO.Codigo": 50, "PEDIDO.NumReferencia": 32, "PEDIDO.NumeroDocumento": 50, "PEDIDO.NombreCliente": 255, "PEDIDO.Investigado": 255,
    "INFORME_PROVEEDOR.NumeroDocumento": 100, "INFORME_PROVEEDOR.NombreContacto": 255,
    "INFORME_PROVEEDOR.Telefono": 255, "INFORME_PROVEEDOR.ComienzoNegociaciones": 255,
    "INFORME_BANCO.NumeroCuenta": 255, "INFORME_BANCO.Sectorista": 500,
    "INFORME_DIRECTORIO_EJECUTIVO.Cargo": 255, "INFORME_DIRECTORIO_EJECUTIVO.VinculadoDesde": 255,
    "INFORME_DIRECTORIO_EJECUTIVO.CompaniaAnterior": 255,
    "DIRECTORIO_EJECUTIVO.NombreCompleto": 255, "DIRECTORIO_EJECUTIVO.Direccion": 255, "DIRECTORIO_EJECUTIVO.Ubigeo": 150,
    "DIRECTORIO_EJECUTIVO.CodigoPostal": 50, "DIRECTORIO_EJECUTIVO.NumeroDocumento": 100, "DIRECTORIO_EJECUTIVO.TaxNum": 100,
    "DIRECTORIO_EJECUTIVO.Referencias": 255, "DIRECTORIO_EJECUTIVO.Cargos": 255, "INFORME_LOCAL.TipoLocal": 255,
}


def normalizar(texto) -> str:
    t = unicodedata.normalize("NFD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


class Maestros:
    def __init__(self, ruta: Path):
        self.t = {int(k): v for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}

    def ids(self, maestro: int) -> set:
        return {x["num1"] for x in self.t.get(maestro, [])}

    def por_texto(self, maestro: int, texto, columnas=("string1", "string2")):
        """Primer num1 cuyo string1/string2 coincide (sin tildes ni mayúsculas) con texto."""
        clave = normalizar(texto)
        if not clave:
            return None
        for col in columnas:
            for x in self.t.get(maestro, []):
                if normalizar(x.get(col)) == clave:
                    return x["num1"]
        return None

    # nombres que no están tal cual en el maestro 2 (ni en español ni en inglés)
    PAISES_ALIAS = {"turkey": "TR", "usa": "US", "u.s.a.": "US", "eeuu": "US", "ee.uu.": "US", "uk": "GB", "england": "GB", "holland": "NL", "holanda": "NL"}

    def pais(self, texto):
        """Id del maestro 2 por nombre en español, código ISO o nombre en inglés ("Bangladesh" -> Bangladés)."""
        alias = self.PAISES_ALIAS.get(str(texto or "").strip().lower())
        return self.por_texto(2, alias or texto, ("string1", "string2", "string4"))

    def ciiu(self, maestro: int, dato):
        """CIIU por código, solo si la descripción del maestro comparte palabras con la extraída:
        los informes suelen traer CIIU Rev.3 y el maestro es Rev.4 (mismo código, otra actividad)."""
        if not isinstance(dato, dict) or dato.get("codigo") is None:
            return None, None
        codigo = str(dato["codigo"]).lstrip("0")
        for x in self.t.get(maestro, []):
            if str(x.get("string2") or "").lstrip("0") == codigo:
                comunes = set(normalizar(x["string1"]).split()) & set(normalizar(dato.get("descripcion")).split())
                comunes -= {"de", "y", "la", "el", "los", "las", "por", "al", "en", "del", "a", "excepto"}
                if comunes:
                    return x["num1"], None
                return None, f"CIIU {dato['codigo']} ({dato.get('descripcion')}) no coincide con el maestro ({x['string1']}): probable CIIU Rev.3"
        return None, f"CIIU {dato['codigo']} no existe en el maestro {maestro}"


    def clase_ciiu(self, dato, categoria):
        """Clase CIIU (maestro 57): por código como ciiu(); si el informe no trae el número o no coincide, por el texto
        tal como está en el documento, solo entre las clases de la categoría del informe (sus 2 primeras cifras)."""
        ident, aviso = self.ciiu(57, dato)
        if not isinstance(dato, dict):
            return ident, aviso
        original, traducido = normalizar(dato.get("textoOriginal")), normalizar(dato.get("descripcion"))
        if ident is not None:  # hay códigos repetidos con textos distintos (4711, 5229, 6202, 7911, 7912): el del documento
            codigo = str(dato["codigo"]).lstrip("0")
            mismos = [x for x in self.t.get(57, []) if str(x.get("string2") or "").lstrip("0") == codigo]
            return next((x["num1"] for x in mismos if original and original in (normalizar(x.get("string4")), normalizar(x.get("string1")))), ident), None
        cat = categoria.get("codigo") if isinstance(categoria, dict) else None
        if cat is not None and (original or traducido):
            puntos = []
            for x in self.t.get(57, []):
                if str(x.get("string2") or "").zfill(4)[:2] == str(cat).zfill(2):
                    pares = ((original, x.get("string4")), (original, x.get("string1")), (traducido, x.get("string1")))
                    puntos.append((max(difflib.SequenceMatcher(None, a, normalizar(b)).ratio() if a and b else 0 for a, b in pares), x))
            puntos.sort(key=lambda p: -p[0])
            if puntos and puntos[0][0] >= 0.9 and (
                    len(puntos) == 1 or puntos[0][0] > puntos[1][0] or puntos[0][0] == 1):  # texto idéntico repetido: el primero
                return puntos[0][1]["num1"], None
        if dato.get("codigo") is None and (original or traducido):
            aviso = f"Clase CIIU sin código {dato.get('textoOriginal') or dato.get('descripcion')!r}: no se encontró en la categoría {cat}, queda vacía"
        return None, aviso


class Script:
    def __init__(self):
        self.lineas: list[str] = []
        self.avisos: list[str] = []

    def add(self, s: str = ""):
        self.lineas.append(s)

    def lit(self, v, columna: str | None = None) -> str:
        """Literal SQL. Corta los textos que exceden el varchar de la columna."""
        if v is None:
            return "NULL"
        if isinstance(v, bool):
            return "1" if v else "0"
        if isinstance(v, (int, float)):
            return repr(v) if isinstance(v, int) else f"{v:.6f}".rstrip("0").rstrip(".")
        if isinstance(v, str) and re.fullmatch(r"@(usuario|ahora|origen|NombreCliente|Id[A-Za-z]+\d*|Op[A-Za-z]+)", v):
            return v  # variable SQL del propio script
        s = str(v)
        if columna in LARGOS and len(s) > LARGOS[columna]:
            self.avisos.append(f"{columna}: {len(s)} caracteres, se corta a {LARGOS[columna]}")
            s = s[: LARGOS[columna]]
        return "'" + s.replace("\\", "\\\\").replace("'", "''") + "'"

    def insert(self, tabla: str, valores: dict, comentario: str | None = None):
        valores = {k: v for k, v in valores.items() if v is not None}
        if comentario:
            self.add(f"-- {comentario}")
        cols = ", ".join(valores)
        vals = ", ".join(self.lit(v, f"{tabla}.{k}") for k, v in valores.items())
        self.add(f"INSERT INTO {tabla} ({cols}) VALUES ({vals});")


def bool01(v):
    if isinstance(v, bool):
        return 1 if v else 0
    n = normalizar(v)
    return 1 if n in ("si", "yes", "true", "1") else 0 if n in ("no", "false", "0") else None


def id_valido(v, permitidos: set, campo: str, sc: Script):
    if v is None:
        return None
    if isinstance(v, int) and v in permitidos:
        return v
    sc.avisos.append(f"{campo}: Id {v!r} no existe en su lista, queda NULL")
    return None


def _fecha_iso(v):
    """'28/06/1953' -> '1953-06-28' (DIRECTORIO_EJECUTIVO.FechaNacimiento es datetime)."""
    mm = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(v or "").strip())
    return f"{mm.group(3)}-{int(mm.group(2)):02d}-{int(mm.group(1)):02d}" if mm else None


def bloquear(sc: Script, *claves) -> None:
    """Candado con nombre (GET_LOCK) para que dos personas que ejecutan scripts a la vez no creen la misma
    compañía, directivo o banco: el segundo espera a que el primero confirme y luego lo encuentra. Se liberan al
    cerrar la conexión o con RELEASE_ALL_LOCKS() después del COMMIT. Si pasan 120 s sin obtenerlo, sigue igual."""
    for clave in sorted({normalizar(str(c)).upper() for c in claves if c}):
        sc.add(f"DO GET_LOCK('mig:{hashlib.md5(clave.encode()).hexdigest()}', 120);  -- {clave[:60]}")


def resolver(sc: Script, var: str, **datos) -> None:
    """`SET @var := NULL` con una marca que ejecutar_sql.py reemplaza por el Id ya encontrado en memoria (lee una vez
    las compañías y los directivos al arrancar). Las búsquedas SQL que siguen solo miran filas creadas después de
    esa lectura (Id > @MaxId...): usan la clave primaria y no recorren la tabla. Sin ejecutar_sql.py (DBeaver),
    @MaxId... es NULL y las búsquedas recorren todo, como antes: más lento pero igual de correcto."""
    marca = json.dumps(datos, ensure_ascii=True).replace("'", "\\u0027")
    sc.add(f"SET {var} := NULL;  -- RESOLVER {marca}")


def buscar_o_crear_directivo(sc: Script, var: str, e: dict, j: int, m: Maestros):
    """Deja en @var el IdDirectorioEjecutivo: por documento o ID fiscal (sin puntuación), luego por nombre y
    país; si no existe, crea la persona/empresa con sus datos."""
    persona = e.get("datosPersona") or {}
    nombre = e.get("nombreCompleto") or e.get("ejecutivo")
    id_pais = m.pais(e.get("pais") or persona.get("pais"))
    docs = [re.sub(r"[^0-9A-Za-z]", "", str(d)) for d in (persona.get("numeroDocumento"), persona.get("numeroIdFiscal")) if d]
    profesion = persona.get("profesion")
    id_profesion = m.por_texto(56, profesion, ("string1",))
    referencias = persona.get("referenciaAdicional")
    if profesion and id_profesion is None:  # profesión fuera del maestro 56: se conserva en Referencias
        referencias = "; ".join(x for x in (f"Profesión: {profesion}", referencias) if x)
    fecha = _fecha_iso(persona.get("fechaNacimiento"))
    if persona.get("fechaNacimiento") and fecha is None:
        sc.avisos.append(f"directorio[{j}] fechaNacimiento {persona.get('fechaNacimiento')!r} no es DD/MM/AAAA, queda NULL")

    sc.add(f"-- Directorio: {str(nombre)[:80]}")
    bloquear(sc, *(f"dir:doc:{d}" for d in docs), f"dir:nom:{nombre}|{id_pais or ''}")
    resolver(sc, var, t="dir", docs=docs, nom=nombre, pais=id_pais)
    for doc in docs:
        sc.add(f"SELECT IdDirectorioEjecutivo INTO {var} FROM DIRECTORIO_EJECUTIVO WHERE {var} IS NULL"
               f" AND IdDirectorioEjecutivo > IFNULL(@MaxIdDirectorio, 0) AND IFNULL(SoftDelete,0) = 0"
               f" AND (REGEXP_REPLACE(NumeroDocumento, '[^0-9A-Za-z]', '') = {sc.lit(doc)}"
               f" OR REGEXP_REPLACE(TaxNum, '[^0-9A-Za-z]', '') = {sc.lit(doc)}) ORDER BY IdDirectorioEjecutivo LIMIT 1;")
    filtro_pais = f" AND IdPais = {id_pais}" if id_pais else ""
    sc.add(f"SELECT IdDirectorioEjecutivo INTO {var} FROM DIRECTORIO_EJECUTIVO WHERE {var} IS NULL"
           f" AND IdDirectorioEjecutivo > IFNULL(@MaxIdDirectorio, 0) AND IFNULL(SoftDelete,0) = 0"
           f" AND NombreCompleto = {sc.lit(nombre, 'DIRECTORIO_EJECUTIVO.NombreCompleto')}{filtro_pais}"
           f" ORDER BY IdDirectorioEjecutivo LIMIT 1;")
    columnas = {
        "IdTipoPersona": id_valido(e.get("tipoPersona"), m.ids(1), f"directorio[{j}].tipoPersona", sc),
        "NombreCompleto": nombre, "IdPais": id_pais,
        "Direccion": persona.get("direccion"), "Ubigeo": persona.get("ciudad"), "CodigoPostal": persona.get("codigoPostal"),
        "IdTipoDocumento": id_valido(persona.get("idTipoDocumento"), m.ids(54), f"directorio[{j}].idTipoDocumento", sc),
        "NumeroDocumento": persona.get("numeroDocumento"),
        "TaxIdType": id_valido(persona.get("idTipoIdFiscal"), m.ids(25), f"directorio[{j}].idTipoIdFiscal", sc),
        "TaxNum": persona.get("numeroIdFiscal"),
        "IdNacionalidad": m.pais(persona.get("nacionalidad")),
        "FechaNacimiento": fecha,
        "IdEstadoCivil": id_valido(persona.get("idEstadoCivil"), m.ids(55), f"directorio[{j}].idEstadoCivil", sc),
        "IdProfesion": id_profesion, "Referencias": referencias, "Cargos": e.get("cargo"),
        "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0,
    }
    columnas = {k: v for k, v in columnas.items() if v is not None}
    sc.add(f"INSERT INTO DIRECTORIO_EJECUTIVO ({', '.join(columnas)}) SELECT "
           f"{', '.join(sc.lit(v, f'DIRECTORIO_EJECUTIVO.{k}') for k, v in columnas.items())} FROM DUAL WHERE {var} IS NULL;")
    sc.add(f"SET {var} := CAST(IFNULL({var}, LAST_INSERT_ID()) AS UNSIGNED);  -- entero: si queda como texto, los WHERE no usan la clave primaria")


def buscar_o_crear_compania(sc: Script, var: str, datos: dict, m: Maestros, marcar_informacion=False):
    """Deja en @var el IdCompania: por documento (sin puntuación) y país, luego por nombre, si no la crea."""
    nombre = datos.get("nombre")
    doc = datos.get("numeroDocumento")
    id_pais = datos.get("idPais")
    sc.add(f"-- Compañía: {str(nombre)[:80]}")
    bloquear(sc, doc and f"cia:doc:{re.sub(r'[^0-9A-Za-z]', '', str(doc))}", f"cia:nom:{nombre}")
    limpio = re.sub(r"[^0-9A-Za-z]", "", str(doc)) if doc else ""
    resolver(sc, var, t="cia", doc=limpio or None, nom=nombre, pais=id_pais)
    if limpio:
        filtro_pais = f" AND IdPais = {id_pais}" if id_pais else ""
        sc.add(f"SELECT IdCompania INTO {var} FROM COMPANIA WHERE {var} IS NULL"
               f" AND IdCompania > IFNULL(@MaxIdCompania, 0) AND IFNULL(SoftDelete,0) = 0{filtro_pais}"
               f" AND REGEXP_REPLACE(NumeroDocumento, '[^0-9A-Za-z]', '') = {sc.lit(limpio)} ORDER BY IdCompania LIMIT 1;")
    sc.add(f"SELECT IdCompania INTO {var} FROM COMPANIA WHERE {var} IS NULL"
           f" AND IdCompania > IFNULL(@MaxIdCompania, 0) AND IFNULL(SoftDelete,0) = 0"
           f" AND NombreCompleto = {sc.lit(nombre, 'COMPANIA.NombreCompleto')} ORDER BY IdCompania LIMIT 1;")
    columnas = {
        "IdTipoPersona": datos.get("idTipoPersona"), "IdTipoDocumento": datos.get("idTipoDocumento"),
        "NumeroDocumento": doc, "NombreCompleto": nombre, "IdPais": id_pais, "Telefono": datos.get("telefono"),
        "Direccion": datos.get("direccion"), "CiudadProvinciaEstado": datos.get("ciudad"),
        "CodigoPostal": datos.get("codigoPostal"), "NombreComercial": datos.get("nombreComercial"),
        "ExisteInformacion": 1 if marcar_informacion else None,
        "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0,
    }
    columnas = {k: v for k, v in columnas.items() if v is not None}
    cols = ", ".join(columnas)
    vals = ", ".join(sc.lit(v, f"COMPANIA.{k}") for k, v in columnas.items())
    sc.add(f"INSERT INTO COMPANIA ({cols}) SELECT {vals} FROM DUAL WHERE {var} IS NULL;")
    sc.add(f"SET {var} := CAST(IFNULL({var}, LAST_INSERT_ID()) AS UNSIGNED);  -- entero: si queda como texto, los WHERE no usan la clave primaria")
    if marcar_informacion:
        sc.add(f"UPDATE COMPANIA SET ExisteInformacion = 1, UsuMod = @usuario, FchMod = @ahora"
               f" WHERE IdCompania = {var} AND IFNULL(ExisteInformacion,0) = 0;")


ID_CLIENTE_MIGRACION = 55  # todos los informes migrados van a este cliente

# maestro 51 (ESTADO FINANCIERO) -> subtabla con las cuentas del periodo
TABLA_BALANCE = {1: "INFORME_BALANCE_DESAGREGADO", 2: "INFORME_BALANCE_TOTALIZADO", 3: "INFORME_BALANCE_BANCO",
                 4: "INFORME_BALANCE_SEGURO", 5: "INFORME_BALANCE_TURQUIA"}
# El formato Turquía (5) es solo para los informes de clientes de Turquía (carpeta de plantilla 5). En los demás, un
# balance con el formato de informe de crédito pasa a Totalizado (2) si todas sus cuentas caben ahí, y si no a
# Desagregado (1): el balance puede quedar incompleto, pero ninguna fila extraída se queda sin guardar.
# Totalizado <- Turquía (primera clave con valor)
TURQUIA_A_TOTALIZADO = {
    "totalActivoCorriente": ("totalCorriente",), "totalActivoNoCorriente": ("activoFijoNeto",),
    "totalActivo": ("totalActivos",), "totalPasivoCorriente": ("pasivosCorrientes",),
    "totalPasivoNoCorriente": ("totalPasivosNoCorrientes", "pasivosNoCorrientes"), "totalPasivos": ("totalPasivos",),
    "totalPatrimonio": ("totalPatrimonio",), "totalPasivoPatrimonio": ("totalPasivosPatrimonio",),
    "ingresosOrdinarios": ("ventasNetas",), "gananciaNeta": ("gananciaNeta", "ganancia"),
}
# Turquía -> Desagregado (si dos cuentas caen en la misma columna se suman)
TURQUIA_A_DESAGREGADO = {
    "efectivo": "efectivoEquivalente", "existencias": "inventariosCorriente", "deudores": "cuentasCobrarCorriente",
    "totalCorriente": "totalActivoCorriente", "bienesTongibles": "propiedadesPlantaEquipo",
    "activosIntangibles": "intangibles", "activoFijoNeto": "totalActivoNoCorriente", "totalActivos": "totalActivo",
    "prestamos": "otrosPasivosFinancierosCorriente", "acreedores": "cuentasPagarCorriente",
    "pasivosCorrientes": "totalPasivoCorriente", "pasivosLargoPlazo": "otrosPasivosFinancierosNoCorriente",
    "totalPasivosNoCorrientes": "totalPasivoNoCorriente", "totalPasivos": "totalPasivos",
    "capital": "capitalEmitido", "reservas": "otrasReservasCapital", "resultadosAcumulados": "resultadosAcumulados",
    "resultadoEjercicio": "otrasReservasPatrimonio", "otrasCuentas": "otrasReservasPatrimonio",
    "totalPatrimonio": "totalPatrimonio", "totalPasivosPatrimonio": "totalPasivoPatrimonio",
    "ventasNetas": "ingresosOrdinarios", "costoVentas": "costoVentas", "costoMateriales": "costoVentas",
    "gananciaBruta": "gananciaBruta", "otrosGastosOperativos": "otrosGastosOperativos",
    "costoEmpleados": "gastosAdministracion", "depreciacion": "gastosAdministracion",
    "ingresosFinancieros": "ingresosFinancieros", "gastosFinancieros": "gastosFinancieros",
    "interesesPagados": "gastosFinancieros", "ingresosExtraordinarios": "otrasGananciasPerdidas",
    "gastosExtraordinarios": "otrasGananciasPerdidas", "gananciaAntesImpuestos": "gananciaAntesImpuestos",
    "impuestos": "ingresoGastoImpuesto", "gananciaNeta": "gananciaNeta",
}
# subtotales que el sistema calcula (SP_Informe_Balance_*_Calcular): no son filas del balance
CALCULADAS_TURQUIA = {"plFinanciero", "plExtraordinario", "ebit", "ebitda"}
# en Desagregado los costos y gastos van en negativo (regla de SP_Informe_Balance_Desagregado_Calcular)
NEGATIVAS_DESAGREGADO = {"costoVentas", "gastosVentas", "gastosAdministracion", "otrosGastosOperativos", "gastosFinancieros"}
# columnas de la subtabla de Turquía que no son cuentas
GENERALES_TURQUIA = {"tipoCambio", "ano", "idMoneda", "duracionPeriodo", "fechaBalance", "tipoBalanceTurquia",
                     "idNivelConfiabilidad"}


def convertir_turquia(cuentas: dict) -> tuple[int, dict, list]:
    """Balance Turquía de un informe que no es de Turquía -> (tipo 2 o 1, cuentas, cuentas sin columna)."""
    con_valor = {k: v for k, v in cuentas.items()
                 if k not in GENERALES_TURQUIA and k not in CALCULADAS_TURQUIA and v not in (None, 0)}
    en_totalizado = {k for origenes in TURQUIA_A_TOTALIZADO.values() for k in origenes}
    ambos_no_corrientes = "pasivosNoCorrientes" in con_valor and "totalPasivosNoCorrientes" in con_valor
    if set(con_valor) <= en_totalizado and not ambos_no_corrientes:
        nuevas = {}
        for destino, origenes in TURQUIA_A_TOTALIZADO.items():
            clave = next((k for k in origenes if con_valor.get(k) is not None), None)
            if clave is not None:
                nuevas[destino] = con_valor[clave]
        return 2, nuevas, []
    mapa = dict(TURQUIA_A_DESAGREGADO)
    # "Non-current Liabilities" es el total si no hay otro total; si lo hay, es una cuenta más
    mapa["pasivosNoCorrientes"] = "otrosPasivosNoFinancierosNoCorriente" if ambos_no_corrientes else "totalPasivoNoCorriente"
    if "gananciaNeta" not in con_valor:
        mapa["ganancia"] = "gananciaNeta"
    nuevas, sin_columna = {}, []
    for k, v in con_valor.items():
        destino = mapa.get(k)
        if destino is None:
            if k != "ganancia":  # "Profit" repite la ganancia neta cuando esta ya vino
                sin_columna.append(k)
            continue
        if destino in NEGATIVAS_DESAGREGADO:
            v = -abs(v)
        nuevas[destino] = nuevas.get(destino, 0) + v
    return 1, nuevas, sin_columna


SIN_COLUMNA_BALANCE = {"tipoBalanceTurquia"}  # lo devuelve el formateador pero no existe en INFORME_BALANCE_TURQUIA


def _fecha_valida(v):
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()):
        return None
    try:
        return datetime.date.fromisoformat(v.strip()).isoformat()
    except ValueError:
        return None


def fecha_archivo(origen: str):
    """Fecha del último guardado en los metadatos del informe (docx/xlsx: docProps/core.xml; doc/xls: OLE), o None.
    No la de creación: hay informes hechos sobre un archivo de meses antes.
    No se usa la fecha del sistema de archivos: cambia al copiar el archivo."""
    ruta = CARPETA / origen
    try:
        if not ruta.is_file():
            return None
        import olefile
        if olefile.isOleFile(str(ruta)):  # antes que zip: un .doc puede llevar un zip incrustado
            with olefile.OleFileIO(str(ruta)) as ole:
                guardado = ole.get_metadata().last_saved_time
            return guardado.date().isoformat() if guardado and guardado.year > 1990 else None
        if zipfile.is_zipfile(ruta):
            with zipfile.ZipFile(ruta) as z:
                xml = z.read("docProps/core.xml").decode("utf-8", "replace")
            hallado = re.search(r"<dcterms:modified[^>]*>(\d{4}-\d{2}-\d{2})", xml)
            return _fecha_valida(hallado.group(1)) if hallado else None
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        pass
    return None


# ---- ratios: fórmulas de SP_Informe_Balance_{Desagregado,Totalizado,Turquia}_Calcular (Banco y Seguro no tienen).
# Decisión del usuario: se calculan con los totales que trae el documento (el detalle se suma solo si falta el total)
# y se truncan a 2 decimales como el SP (TRUNCATE).
# Endeudamiento: el SP usa pasivo corriente / patrimonio; los documentos, total pasivos / patrimonio. POR CONFIRMAR:
# para usar el total de pasivos cambiar ENDEUDAMIENTO_CON_TOTAL_PASIVOS a True.
ENDEUDAMIENTO_CON_TOTAL_PASIVOS = False

# tipo -> (activo corriente, pasivo corriente, total pasivos, patrimonio, ventas, ganancia neta): cada uno es
# (claves del total en orden de preferencia, claves del detalle que lo suman si falta el total)
TOTALES_RATIOS = {
    1: (("totalActivoCorriente",), ("efectivoEquivalente", "otrosActivosFinancierosCorriente", "cuentasCobrarCorriente",
                                    "inventariosCorriente", "activosBiologicosCorriente", "activosImpuestosGanancias",
                                    "otrosActivosNoFinancierosCorriente")),
    2: (("totalActivoCorriente",), ()),
    5: (("totalCorriente",), ("efectivo", "existencias", "deudores")),
}
PASIVO_CORRIENTE_RATIOS = {
    1: (("totalPasivoCorriente",), ("otrosPasivosFinancierosCorriente", "cuentasPagarCorriente",
                                    "beneficiosEmpleadosCorriente", "otrasProvisionesCorriente",
                                    "impuestosGananciasCorriente", "otrosPasivosNoFinancierosCorriente")),
    2: (("totalPasivoCorriente",), ()),
    5: (("pasivosCorrientes",), ("prestamos", "acreedores")),
}
TOTAL_PASIVOS_RATIOS = {1: (("totalPasivos",), ()), 2: (("totalPasivos",), ()), 5: (("totalPasivos",), ())}
PATRIMONIO_RATIOS = {
    1: (("totalPatrimonio",), ("capitalEmitido", "primasEmision", "accionesInversion", "accionesCartera",
                               "otrasReservasCapital", "resultadosAcumulados", "otrasReservasPatrimonio")),
    2: (("totalPatrimonio",), ()),
    5: (("totalPatrimonio",), ("capital", "reservas", "resultadosAcumulados", "resultadoEjercicio", "otrasCuentas")),
}
VENTAS_RATIOS = {1: ("ingresosOrdinarios",), 2: ("ingresosOrdinarios",), 5: ("ventasNetas",)}
GANANCIA_RATIOS = {1: ("gananciaNeta",), 2: ("gananciaNeta",), 5: ("gananciaNeta", "ganancia")}


def _monto(cuentas: dict, totales: tuple, detalle: tuple = ()):
    """Total del documento; si falta, la suma del detalle presente; None si no hay ninguno."""
    for k in totales:
        if cuentas.get(k) is not None:
            return Decimal(str(cuentas[k]))
    partes = [Decimal(str(cuentas[k])) for k in detalle if cuentas.get(k) is not None]
    return sum(partes) if partes else None


def _truncar(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_DOWN)  # TRUNCATE(x, 2) de MySQL: corta hacia el cero


def calcular_ratios(tipo: int, cuentas: dict) -> dict:
    """IndiceLiquidez, CapitalTrabajo, RatioEndeudamiento y RatioRentabilidad como los calcula el SP del formato."""
    if tipo not in TOTALES_RATIOS:
        return {}
    ac = _monto(cuentas, *TOTALES_RATIOS[tipo])
    pc = _monto(cuentas, *PASIVO_CORRIENTE_RATIOS[tipo])
    deuda = _monto(cuentas, *TOTAL_PASIVOS_RATIOS[tipo]) if ENDEUDAMIENTO_CON_TOTAL_PASIVOS else pc
    pat = _monto(cuentas, *PATRIMONIO_RATIOS[tipo])
    ventas = _monto(cuentas, VENTAS_RATIOS[tipo])
    ganancia = _monto(cuentas, GANANCIA_RATIOS[tipo])
    r = {}
    if pc:
        r["indiceLiquidez"] = _truncar((ac or 0) / pc)
    if ac is not None or pc is not None:  # el SP toma como 0 el que falte
        r["capitalTrabajo"] = (ac or 0) - (pc or 0)
    if pat:
        r["ratioEndeudamiento"] = _truncar((deuda or 0) / pat * 100)
    if ventas:
        r["ratioRentabilidad"] = _truncar((ganancia or 0) / ventas * 100)
    return {k: float(v) for k, v in r.items()}


def generar_balances(sc: Script, d: dict, m: Maestros, plantilla: int):
    balances = d.get("balances") or []
    if not balances:
        return
    for j, b in enumerate(balances):
        tipo = b.get("idTipoEstadoFinanciero")
        if tipo not in TABLA_BALANCE or tipo not in m.ids(51):
            sc.avisos.append(f"balances[{j}]: tipo de estado financiero {tipo!r} desconocido, no se inserta")
            continue
        if plantilla == PLANTILLA_TURQUIA and tipo != 5:  # sus cuentas son de otro formato: no van a la subtabla de Turquía
            sc.avisos.append(f"balances[{j}]: informe de Turquía con estado financiero {tipo}, no se inserta "
                             f"(reextraer la sección balances)")
            continue
        cuentas = {k: v for k, v in (b.get("cuentaBalance") or {}).items() if k not in SIN_COLUMNA_BALANCE}
        if tipo == 5 and plantilla != PLANTILLA_TURQUIA:  # Turquía es solo para clientes de Turquía
            tipo, cuentas, sin_columna = convertir_turquia(cuentas)
            sc.avisos.append(f"balances[{j}]: vino como Turquía en un informe que no es de Turquía, va como "
                             f"{'Totalizado' if tipo == 2 else 'Desagregado'}")
            if sin_columna:
                sc.avisos.append(f"balances[{j}]: sin columna en Desagregado, no se guardan: {', '.join(sin_columna)}")
        # El prompt completa fechas parciales y estima las que faltan (31/12 del año anterior a la emisión).
        fecha = _fecha_valida(b.get("fechaBalance"))
        if fecha is None:  # INFORME_BALANCE.Fecha es NOT NULL
            sc.avisos.append(f"balances[{j}]: sin fecha de balance ni fecha de emisión en el informe, no se inserta")
            continue
        nota = " (estimada: el informe no trae la fecha del periodo)" if b.get("fechaEstimada") else ""
        if nota:
            sc.avisos.append(f"balances[{j}]: fecha {fecha}{nota}")
        duracion = b.get("duracionPeriodo")
        # Igual que SP_Informe_Balance_Insertar (elige la subtabla según IdTipoEstadoFinanciero):
        #   INFORME_BALANCE.IdTipoEstadoFinanciero <- maestro 51 "ESTADO FINANCIERO" (1 Desagregado ... 5 Turquía) = `tipo`
        #   INFORME_BALANCE.IdTipoBalance          <- maestro 50 "TIPO_BALANCE" (1 Cerrado, 2 Situacional, 3 Resultados)
        # Maestro 50: periodo de menos de 12 meses = Situacional (2); el resto, Cerrado (1). Confirmado.
        estado = 2 if isinstance(duracion, int) and 0 < duracion < 12 else 1
        var = f"@IdBalance{j}"
        sc.insert("INFORME_BALANCE", {
            "IdInforme": "@IdInforme", "Fecha": fecha, "TipoCambio": b.get("tipoCambio"),
            "IdMoneda": id_valido(b.get("idMoneda"), m.ids(12), f"balances[{j}].idMoneda", sc),
            "IdTipoBalance": estado, "IdTipoEstadoFinanciero": tipo,
            "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0},
            comentario=f"balance {j + 1}: {fecha}{nota}")
        sc.add(f"SET {var} := LAST_INSERT_ID();")
        if tipo == 5:  # la subtabla de Turquía repite fecha, año y moneda
            cuentas["fechaBalance"], cuentas["ano"] = fecha, int(fecha[:4])
            if "idMoneda" in cuentas:
                cuentas["idMoneda"] = id_valido(cuentas["idMoneda"], m.ids(12), f"balances[{j}].cuentaBalance.idMoneda", sc)
        cuentas.update(calcular_ratios(tipo, cuentas))
        fila = {"IdInformeBalance": var}
        fila.update({k[0].upper() + k[1:]: v for k, v in cuentas.items()})
        fila.update({"UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0})
        sc.insert(TABLA_BALANCE[tipo], fila)
        sc.add()


def generar(d: dict, origen: str, m: Maestros) -> Script:
    sc = Script()
    ide, leg, ramo = d.get("identificacion") or {}, d.get("legales") or {}, d.get("ramoOperaciones") or {}
    fin, bp, dg = d.get("informacionFinanciera") or {}, d.get("bancosProveedores") or {}, d.get("datosGenerales") or {}
    directorio = d.get("directorioEjecutivo") or []

    carpeta = origen.replace("\\", "/").split("/")[0].upper()
    plantilla = plantilla_de(origen)
    if plantilla is None:  # el informe no está dentro de una carpeta con nombre de modelo
        plantilla = 1
        sc.avisos.append(f"Carpeta {origen.replace(chr(92), '/').split('/')[0]!r} no corresponde a ningún modelo "
                         f"({', '.join(PLANTILLAS)}): se usa Modelo Safety (1)")
    pais_informe = m.pais(ide.get("pais"))
    if ide.get("pais") and pais_informe is None:
        sc.avisos.append(f"País {ide.get('pais')!r} no está en el maestro 2")

    tax_id_type = m.por_texto(25, ide.get("tipoIdentificacionFiscal"))
    if ide.get("tipoIdentificacionFiscal") and tax_id_type is None:
        sc.avisos.append(f"Tipo de ID fiscal {ide.get('tipoIdentificacionFiscal')!r} no está en el maestro 25")
    # "51.30." -> "51.30"; un texto sin cifras ("Not Specified") no es un código
    codigo_nace = str(ramo.get("codigoNace") or "").strip(" .")
    codigo_nace = codigo_nace if re.search(r"\d", codigo_nace) else None
    cat, aviso_cat = m.ciiu(48, ramo.get("categoriaCiiu"))
    clase, aviso_clase = m.clase_ciiu(ramo.get("claseCiiu"), ramo.get("categoriaCiiu"))
    sc.avisos += [a for a in (aviso_cat, aviso_clase) if a]
    def credito(clave):
        """{creditoDetalle, creditoTiempo} -> (texto "a términos de 30 días", Id del maestro 59 o None)."""
        vc = ramo.get(clave) if isinstance(ramo.get(clave), dict) else {}
        # "30 y 60 días" / "30 a 60 días" se escriben "30,60 días" en el maestro 59
        tiempo = m.por_texto(59, vc.get("creditoTiempo")) or m.por_texto(59, re.sub(r"\s+(y|e|a|and)\s+", ",", str(vc.get("creditoTiempo") or "")))
        if vc.get("creditoTiempo") and tiempo is None:
            sc.avisos.append(f"{clave}: tiempo de crédito {vc.get('creditoTiempo')!r} no está en el maestro 59")
        return " ".join(str(x) for x in (vc.get("creditoDetalle"), vc.get("creditoTiempo")) if x) or None, tiempo

    texto_credito, tiempo_venta = credito("ventasCreditoDetalle")
    texto_cc_nac, tiempo_cc_nac = credito("comprasCreditoNacionalesDetalle")
    texto_cc_int, tiempo_cc_int = credito("comprasCreditoInternacionalesDetalle")

    # Fecha del documento en lugar de la de carga. Los SP de plantilla imprimen PEDIDO.FchCre: Turquía ("Date of
    # Request"), EC México (debajo de REFERENCE) y Kreller ("DATE") la llevan ahí y en INFORME.FchCre; Turquía y
    # Kreller, además, en PEDIDO.FchDesde/FchHasta. Sin fecha en el documento, la de los metadatos del archivo. Los demás modelos siguen con la fecha de carga.
    fecha_informe = _fecha_valida(ide.get("fechaInforme"))
    if fecha_informe is None and plantilla in (PLANTILLA_EC_MEXICO, PLANTILLA_KRELLER, PLANTILLA_TURQUIA):
        fecha_informe = fecha_archivo(origen)
        sc.avisos.append(f"fechaInforme {ide.get('fechaInforme')!r}: sin fecha del documento, queda "
                         + (f"la del último guardado del archivo ({fecha_informe})" if fecha_informe else "la fecha de carga"))
    if ide and "observacionesIdentificacion" not in ide:
        sc.avisos.append("JSON extraído con los campos anteriores: faltan observaciones, referencia, fecha, calificación, "
                         "récord de pagos y código postal (volver a extraer con --rehacer)")
    tipo_incremento = m.por_texto(5, leg.get("tipoIncremento"), ("string4", "string1"))
    if leg.get("tipoIncremento") and tipo_incremento is None:
        sc.avisos.append(f"Tipo de incremento {leg.get('tipoIncremento')!r} no está en el maestro 5")

    # Las plantillas Kreller, Credit Export y Turquía no muestran INFORME.CodigoPostal: el código va también en la línea de la ciudad, como en el
    # documento ("CEP: 78.890-000, Sorriso, Mato Grosso"; fuera de Brasil, "CP. 15063, Lima").
    # En Credit Export y Turquía siempre "CP <código>": "CP 95660, North Highlands, California".
    ubigeo, cp = ide.get("ciudadEstadoProvincia"), ide.get("codigoPostal")
    if plantilla in (PLANTILLA_KRELLER, PLANTILLA_CREDIT_EXPORT, PLANTILLA_TURQUIA) and cp and str(cp) not in str(ubigeo or ""):
        brasil = normalizar(ide.get("pais")) == "brasil"
        etiqueta = "CP" if plantilla != PLANTILLA_KRELLER else "CEP:" if brasil else "CP."
        ubigeo = ", ".join(x for x in (f"{etiqueta} {cp}", ubigeo) if x)

    # Turquía: el tipo de empresa sale del texto exacto del documento contra el maestro 44; el Id de la IA solo decide
    # entre opciones con el mismo texto ("Stock Company" está varias veces) o cuando el texto no está en el maestro.
    tipo_empresa = leg.get("tipoEmpresa")
    texto_empresa = normalizar(leg.get("tipoEmpresaTexto"))
    if plantilla == PLANTILLA_TURQUIA and texto_empresa:
        iguales = [r for r in m.t.get(44, []) if texto_empresa in (normalizar(r.get("string4")), normalizar(r.get("string1")))]
        if not iguales:
            sc.avisos.append(f"Tipo de empresa {leg.get('tipoEmpresaTexto')!r} no está tal cual en el maestro 44: queda el que eligió la IA")
        elif tipo_empresa not in [r["num1"] for r in iguales]:
            tipo_empresa = next((r for r in iguales if normalizar(r.get("string1")).startswith("sociedad")), iguales[0])["num1"]
    sin_columna = {k: ide.get(k) for k in ("tipoReporte", "analista", "traductor") if ide.get(k)}
    if sin_columna:  # están en el JSON; falta saber en qué tabla van
        sc.avisos.append("Sin columna definida, no se guardan: " + ", ".join(f"{k} {v}" for k, v in sin_columna.items()))

    # La aplicación muestra PEDIDO.Codigo como REFERENCE: lleva la referencia del documento; sin ella, un código propio
    codigo = ide.get("numeroReferencia") or "MIG-" + hashlib.sha1(origen.encode("utf-8")).hexdigest()[:12].upper()

    sc.add(f"-- Migración de informe histórico: {origen}")
    sc.add("-- Generado por generar_sql.py. Ejecutar con el cliente mysql (se detiene en el primer error).")
    sc.add("SET NAMES utf8mb4;")
    sc.add()
    sc.add("-- ===== Valores por definir con el equipo (revisar antes de ejecutar) =====")
    sc.add("SET @usuario          := 'migracion';")
    sc.add("SET @ahora            := NOW();")
    sc.add(f"SET @IdCliente        := {ID_CLIENTE_MIGRACION};    -- cliente exclusivo de la migración")
    sc.add("SET @NombreCliente    := NULL;")
    sc.add("SELECT Nombre INTO @NombreCliente FROM CLIENTE WHERE IdCliente = @IdCliente;")
    sc.add(f"SET @IdPlantilla      := {plantilla};     -- maestro 39 según la carpeta '{carpeta}'")
    # Idioma: el detectado en el documento (extraer_campos.py, "_idioma"); si no se pudo, el del cliente 55.
    idioma = d.get("_idioma") if d.get("_idioma") in m.ids(4) else None
    if idioma is not None:
        sc.add(f"SET @IdIdioma         := {idioma};     -- maestro 4, detectado en el documento")
    else:
        sc.add("SET @IdIdioma         := NULL;  -- no se detectó: el del cliente, o 1")
        sc.add("SELECT IdIdioma INTO @IdIdioma FROM CLIENTE WHERE IdCliente = @IdCliente;")
        sc.add("SET @IdIdioma         := IFNULL(@IdIdioma, 1);")
    sc.add("SET @IdClaseInforme   := 1;     -- siempre 1 en la migración")
    sc.add("SET @IdEstadoPedido   := 3;     -- maestro 40: 3 Aprobado")
    sc.add("SET @IdEstadoInforme  := 4;     -- maestro 53: 4 Aprobado")
    sc.add("SET @IdRol            := 4;     -- maestro 8 (ROLES)")
    sc.add("SET @IdFormatoFecha   := 2;     -- maestro 65: dd/MM/yyyy")
    sc.add("SET @OpExportacion    := 1;     -- IdTipoOperacion de INFORME_EXPORTACION_IMPORTACION: 1 exportación")
    sc.add("SET @OpImportacion    := 2;     -- 2 importación")
    sc.add(f"SET @origen          := {sc.lit(origen, 'INFORME.UrlDocumento')};")
    sc.add()
    sc.add("START TRANSACTION;")
    sc.add()
    sc.add("-- Idempotencia: si este archivo ya se migró, la consulta devuelve 2 filas y el script se detiene")
    sc.add("-- con 'Result consisted of more than one row'. Si no existe no devuelve nada y sigue.")
    sc.add("-- (SELECT ... INTO es lectura sin bloqueo; SET @x := (SELECT ...) bloquea cada fila que recorre)")
    sc.add("SET @ya_migrado := NULL;")
    sc.add("-- (ejecutar_sql.py ya revisó en memoria los informes existentes al arrancar; aquí solo mira los creados")
    sc.add("--  después, Id > @MaxIdInforme. Sin ejecutar_sql.py revisa toda la tabla.)")
    filtro = "IdInforme > IFNULL(@MaxIdInforme, 0) AND UrlDocumento = @origen AND IFNULL(SoftDelete,0) = 0"
    sc.add(f"SELECT IdInforme INTO @ya_migrado FROM (SELECT IdInforme FROM INFORME WHERE {filtro}"
           f" UNION ALL SELECT IdInforme FROM INFORME WHERE {filtro}) t;")
    sc.add()

    # ---- compañía investigada
    buscar_o_crear_compania(sc, "@IdCompania", {
        "nombre": ide.get("nombreEmpresa"), "nombreComercial": ide.get("nombreComercial"),
        "idTipoPersona": id_valido(ide.get("tipoPersona"), m.ids(1), "identificacion.tipoPersona", sc),
        "idTipoDocumento": tax_id_type, "numeroDocumento": ide.get("numeroIdentificacionFiscal"),
        "idPais": pais_informe, "telefono": ide.get("numeroTelefono"), "direccion": ide.get("direccionPrincipal"),
        "ciudad": ide.get("ciudadEstadoProvincia"), "codigoPostal": ide.get("codigoPostal"),
    }, m, marcar_informacion=True)
    sc.add()

    # ---- pedido
    sc.insert("PEDIDO", {
        "Codigo": codigo, "IdCliente": "@IdCliente", "NumeroDocumento": ide.get("numeroIdentificacionFiscal"),
        "NombreCliente": "@NombreCliente", "Investigado": ide.get("nombreEmpresa"), "IdPlantilla": "@IdPlantilla",
        "IdIdioma": "@IdIdioma", "IdClaseInforme": "@IdClaseInforme", "IdEstado": "@IdEstadoPedido",
        "NumReferencia": ide.get("numeroReferencia"),
        "FchDesde": fecha_informe if plantilla in (PLANTILLA_KRELLER, PLANTILLA_TURQUIA) else None,
        "FchHasta": fecha_informe if plantilla in (PLANTILLA_KRELLER, PLANTILLA_TURQUIA) else None,
        "Comentario": f"Migración de informe histórico ({origen})", "EsComplemento": 0,
        "UsuCre": "@usuario", "FchCre": (fecha_informe if plantilla in (PLANTILLA_EC_MEXICO, PLANTILLA_KRELLER, PLANTILLA_TURQUIA) else None) or "@ahora",
        "SoftDelete": 0,
    }, "Pedido de migración (uno por informe)")
    sc.add("SET @IdPedido := LAST_INSERT_ID();")
    sc.add()

    # ---- informe (cabecera)
    sc.insert("INFORME", {
        "IdPedido": "@IdPedido", "IdTipoPersona": id_valido(ide.get("tipoPersona"), m.ids(1), "tipoPersona", sc),
        "IdCompania": "@IdCompania", "Nombre": ide.get("nombreEmpresa"), "NombreComercial": ide.get("nombreComercial"),
        "IdPais": pais_informe, "TaxIdType": tax_id_type, "TaxNum": ide.get("numeroIdentificacionFiscal"),
        "Direccion": ide.get("direccionPrincipal"), "Ubigeo": ubigeo,
        "CodigoPostal": ide.get("codigoPostal"),
        "Telefono": ide.get("numeroTelefono"), "Fax": ide.get("numeroFax"), "Email": ide.get("correoElectronico"),
        "PaginaWeb": ide.get("paginaWeb"),
        "IdEstadoManual": id_valido(ide.get("estadoActual"), m.ids(7), "estadoActual", sc),
        "IdClasificacion": id_valido(ide.get("idCalificacion"), m.ids(83), "idCalificacion", sc),
        "IdExperienciaPago": id_valido(ide.get("idRecordPagos"), m.ids(84), "idRecordPagos", sc),
        "ObservacionesIdentificacion": ide.get("observacionesIdentificacion"),
        "IdTipoEmpresa": id_valido(tipo_empresa, m.ids(44), "tipoEmpresa", sc),
        "FechaConstitucion": leg.get("fechaConstitucion"), "CiudadRegistro": leg.get("ciudadRegistro"),
        "IdNotaria": leg.get("notaria"), "IdNotario": leg.get("notario"), "IdRegistro": leg.get("registro"),
        "IdPlazo": leg.get("condiciones"),
        "CapitalInicial": leg.get("capitalInicial"),
        "IdMonedaCapitalInicial": id_valido(leg.get("monedaCapitalInicial"), m.ids(12), "monedaCapitalInicial", sc),
        "ComentarioCapitalInicial": leg.get("comentarioCapitalInicial"),
        "CapitalPagado": leg.get("capitalDesembolsado"),
        "IdMonedaCapitalPagado": id_valido(leg.get("monedaCapitalDesembolsado"), m.ids(12), "monedaCapitalDesembolsado", sc),
        "FechaUltimoIncremento": leg.get("ultimaAmpliacion"), "IdTipoIncremento": tipo_incremento,
        "PatrimonioNeto": leg.get("patrimonioNeto"),
        "IdMonedaPatrimonioNeto": id_valido(leg.get("monedaPatrimonioNeto"), m.ids(12), "monedaPatrimonioNeto", sc),
        "ComentarioPatrimonioNeto": leg.get("comentarioPatrimonioNeto"),
        "TipoAcciones": leg.get("tipoAcciones"), "ValorAcciones": leg.get("valorAcciones"),
        "IdMonedaValorAcciones": id_valido(leg.get("monedaValorAcciones"), m.ids(12), "monedaValorAcciones", sc),
        "CotizaBolsa": bool01(leg.get("obligacionBolsa")), "TipoCambio": leg.get("tipoCambio"),
        "IdTipoCambio": id_valido(leg.get("monedaTipoCambio"), m.ids(12), "monedaTipoCambio", sc),
        "Antecedentes": leg.get("antecedentes"), "AspectosLegales": leg.get("aspectosLegales"),
        "ComentariosAspectoLegal": leg.get("comentariosEmpresasRelacionadas"),
        "IdSector": id_valido(ramo.get("sector"), m.ids(47), "sector", sc), "Actividad": ramo.get("actividad"),
        "IdIsicCategoria": cat, "IdIsicClase": clase, "CodigoNace": codigo_nace, "ActividadPrincipal": ramo.get("actividadPrincipal"),
        "VentasContado": ramo.get("ventasContadoPorcentaje"), "VentasContadoText": ramo.get("ventasContadoDetalle"),
        "VentasCredito": ramo.get("ventasCreditoPorcentaje"), "VentasCreditoText": texto_credito,
        "IdVentasCreditoTiempo": tiempo_venta, "TerritorioVentasText": ramo.get("territorioVentasDetalle"),
        "VentasNacionales": ramo.get("ventasNacionalesPorcentaje"), "VentasNacionalesText": ramo.get("ventasNacionalesDetalle"),
        "VentasInternacionales": ramo.get("ventasExtranjeroPorcentaje"),
        "VentasInternacionalesText": ramo.get("ventasExtranjeroDetalle"),
        "NumeroEmpleados": ramo.get("numeroEmpleados"), "NumeroEmpleadosText": ramo.get("numeroEmpleadosDetalle"),
        "ComentariosOperaciones": ramo.get("comentariosOperaciones"),
        "ComprasNacionales": ramo.get("comprasNacionalesPorcentaje"),
        "ComprasNacionalesText": ramo.get("comprasNacionalesDetalles") or ramo.get("comprasNacionalesDetalle"),
        "ComprasInternacionales": ramo.get("comprasExtranjeroPorcentaje"),
        "ComprasInternacionalesText": ramo.get("comprasExtranjeroDetalles") or ramo.get("comprasExtranjeroDetalle"),
        "ComprasContadoNacionales": ramo.get("comprasContadoNacionalesPorcentaje"),
        "ComprasContadoNacionalesText": ramo.get("comprasContadoNacionalesDetalle"),
        "ComprasCreditoNacionales": ramo.get("comprasCreditoNacionalesPorcentaje"),
        "ComprasCreditoNacionalesText": texto_cc_nac, "IdComprasCreditoNacionalesTiempo": tiempo_cc_nac,
        "ComprasContadoInternacionales": ramo.get("comprasContadoInternacionalesPorcentaje"),
        "ComprasContadoInternacionalesText": ramo.get("comprasContadoInternacionalesDetalle"),
        "ComprasCreditoInternacionales": ramo.get("comprasCreditoInternacionalesPorcentaje"),
        "ComprasCreditoInternacionalesText": texto_cc_int, "IdComprasCreditoInternacionalesTiempo": tiempo_cc_int,
        "Clientes": ramo.get("clientes"), "Competidores": ramo.get("competidores"),
        "ContenidoInformacionFinanciera": fin.get("contenido"),
        "ComentarioInformacionFinanciera": fin.get("comentariosFinancieros"),
        "ActivosFijos": fin.get("activosFijos"), "Seguros": fin.get("seguros"),
        "ComentarioProveedor": bp.get("comentariosProveedores"), "ReferenciaBanco": bp.get("referenciasBancos"),
        "Litigios": bp.get("litigios"), "RiesgoPrincipal": bp.get("riesgoPrincipal"),
        "Superintendecia": bp.get("superintendencia"),
        "InformacionGeneral": dg.get("informacionGeneral"), "OpinionCredito": dg.get("opinionCredito"),
        "FlgTieneInformacion": 1, "IdEstadoInforme": "@IdEstadoInforme", "IdRol": "@IdRol",
        "UrlDocumento": "@origen", "IdIdioma": "@IdIdioma", "IdFormatoFecha": "@IdFormatoFecha",
        "MigracionAprobado": 0, "UsuCre": "@usuario",
        "FchCre": (fecha_informe if plantilla in (PLANTILLA_EC_MEXICO, PLANTILLA_KRELLER, PLANTILLA_TURQUIA) else None) or "@ahora",
        "SoftDelete": 0,
    }, "Informe")
    sc.add("SET @IdInforme := LAST_INSERT_ID();")
    sc.insert("INFORME_PEDIDO", {"IdPedido": "@IdPedido", "IdInforme": "@IdInforme", "IdIdioma": "@IdIdioma",
                                 "IdEstado": "@IdEstadoInforme", "IdRol": "@IdRol", "UsuCre": "@usuario",
                                 "FchCre": "@ahora", "SoftDelete": 0})
    sc.add()

    # ---- campos extra (una fila por informe, solo si hay algún dato)
    extra = {
        "IdMonedaLineaRecomendada": id_valido(dg.get("monedaLineaCreditoRecomendada"), m.ids(12), "monedaLineaCreditoRecomendada", sc),
        "MontoLineaRecomendada": dg.get("lineaCreditoRecomendada"),
        "IdMonedaLineaMaxima": id_valido(dg.get("monedaLineaCreditoMaxima"), m.ids(12), "monedaLineaCreditoMaxima", sc),
        "MontoLineaMaxima": dg.get("lineaCreditoMaxima"), "Terminos": dg.get("terminos"),
        "DomicilioFiscal": leg.get("domicilioFiscal"), "ContactoInformacion": fin.get("contacto"),
        "HorasOficina": ramo.get("horasOficina")}
    if any(v not in (None, "") for v in extra.values()):
        sc.insert("INFORME_CAMPOS_EXTRA", {"IdInforme": "@IdInforme", **extra, "UsuCre": "@usuario", "FchCre": "@ahora",
                                           "SoftDelete": 0}, "Campos extra: línea de crédito, términos, domicilio fiscal, contacto y horario")
        sc.add()

    # ---- locales: uno por cada local del informe (los JSON anteriores traían un solo local suelto)
    locales = [x for x in (ramo.get("locales") or []) if isinstance(x, dict)]
    if not locales and (ramo.get("tipoLocal") is not None or ramo.get("comentario") or ramo.get("direccion")):
        locales = [{"tipoLocal": ramo.get("tipoLocal"), "direccion": ramo.get("direccion"), "comentario": ramo.get("comentario")}]
    for j, loc in enumerate(locales):
        if loc.get("tipoLocal") is None and not loc.get("direccion") and not loc.get("comentario"):
            continue
        comentario = " | ".join(str(x) for x in (loc.get("direccion"), loc.get("comentario")) if x) or None
        sc.insert("INFORME_LOCAL", {"IdInforme": "@IdInforme",
                                    "TipoLocal": id_valido(loc.get("tipoLocal"), m.ids(49), f"locales[{j}].tipoLocal", sc),
                                    "Comentario": comentario, "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0},
                  f"Local {j + 1} (TipoLocal guarda el Id del maestro 49; la dirección va al comentario porque no hay columna)")
    if locales:
        sc.add()

    # ---- exportaciones / importaciones
    for clave, op in (("exportaciones", "@OpExportacion"), ("importaciones", "@OpImportacion")):
        for i, x in enumerate(ramo.get(clave) or []):
            moneda = id_valido(x.get("operacionesDeCambio"), m.ids(12), f"{clave}[{i}].moneda", sc)
            if moneda is None:
                sc.avisos.append(f"{clave}[{i}] ({x.get('año')}): sin moneda, no se inserta (IdMoneda NOT NULL)")
                continue
            sc.insert("INFORME_EXPORTACION_IMPORTACION", {
                "IdInforme": "@IdInforme", "Anio": x.get("año"), "MesInicio": x.get("mes"), "MesFin": x.get("mes"),
                "IdMoneda": moneda, "Paises": x.get("paises"), "Monto": x.get("monto"), "Productos": x.get("productos"),
                "IdTipoOperacion": op, "NumOperaciones": x.get("operaciones"),
                "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0}, f"{clave} {x.get('año')}")
    sc.add()

    # ---- compañías relacionadas
    rel = leg.get("companiasRelacionadas") or {}
    for j, c in enumerate(rel.get("existentes") or []):
        sc.insert("INFORME_COMPANIA_RELACIONADA", {"IdInforme": "@IdInforme", "IdCompania": c.get("idCompania"),
                                                   "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0})
    for j, c in enumerate(rel.get("nuevas") or []):
        buscar_o_crear_compania(sc, f"@IdRel{j}", {
            "nombre": c.get("empresa"), "numeroDocumento": c.get("idFiscal"), "idPais": m.pais(c.get("pais")),
            "idTipoPersona": c.get("tipoPersona"), "idTipoDocumento": c.get("IdTipoDocumento"), "telefono": c.get("telefono")}, m)
        sc.insert("INFORME_COMPANIA_RELACIONADA", {"IdInforme": "@IdInforme", "IdCompania": f"@IdRel{j}",
                                                   "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0})
    sc.add()

    # ---- proveedores
    for j, p in enumerate(bp.get("proveedores") or []):
        id_pais = m.pais(p.get("pais"))
        if p.get("pais") and id_pais is None:
            sc.avisos.append(f"proveedor {p.get('nombre')}: país {p.get('pais')!r} no está en el maestro 2")
        tipo = id_valido(p.get("tipoProveedor"), {1, 2}, f"proveedor {p.get('nombre')}.tipoProveedor", sc)
        if tipo is None:  # IdTipoProveedor es NOT NULL: se deduce del país
            tipo = 1 if id_pais and id_pais == pais_informe else 2
        if p.get("idCompania"):
            sc.add(f"SET @IdProv{j} := {int(p['idCompania'])};  -- {p.get('nombre')} (coincidencia del backend)")
        else:
            buscar_o_crear_compania(sc, f"@IdProv{j}", {
                "nombre": p.get("nombre"), "idPais": id_pais, "idTipoPersona": p.get("tipoPersona"),
                "idTipoDocumento": p.get("idTipoDocumento"), "numeroDocumento": p.get("numeroIdentificacion"),
                "telefono": p.get("telefono")}, m)
        sc.insert("INFORME_PROVEEDOR", {
            "IdInforme": "@IdInforme", "IdTipoProveedor": tipo, "IdCompania": f"@IdProv{j}", "IdPais": id_pais,
            "IdTipoDocumento": id_valido(p.get("idTipoDocumento"), m.ids(25), "proveedor.idTipoDocumento", sc),
            "NumeroDocumento": p.get("numeroIdentificacion"),
            "IdMoneda": id_valido(p.get("operacionesCambioMoneda"), m.ids(12), "proveedor.moneda", sc),
            "IdLimiteCredito": id_valido(p.get("limiteCredito"), m.ids(58), "proveedor.limiteCredito", sc),
            "IdTiempoCredito": id_valido(p.get("idTiempoCredito"), m.ids(59), "proveedor.idTiempoCredito", sc),
            "CantidadLineaCredito": p.get("cantidadLineaCredito"), "PromedioMensual": p.get("promedioMensual"),
            "Productos": p.get("productos"),
            "IdCalificacion": id_valido(p.get("idCalificacion"), m.ids(26), "proveedor.idCalificacion", sc),
            "Comentarios": p.get("comentarios"), "NombreContacto": p.get("nombreContacto"), "Telefono": p.get("telefono"),
            "ComienzoNegociaciones": p.get("comienzoNegociaciones"),
            "EsTieneReferenciaComercial": bool01(p.get("referenciaComercial")), "TipoCambio": p.get("tipoCambio"),
            "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0})
        sc.add()

    # ---- bancos
    for j, b in enumerate(bp.get("bancos") or []):
        if not b.get("nombre"):  # JSON anterior: solo traía el idBanco del backend, que es de otra base
            sc.avisos.append(f"bancos[{j}]: idBanco {b.get('idBanco')} sin nombre, no se inserta (volver a extraer con --rehacer)")
            continue
        id_pais = m.pais(b.get("pais"))
        limpio = "".join(c for c in str(b["nombre"]) if not c.isspace() and not unicodedata.category(c).startswith("P"))
        sc.add(f"-- Banco: {' '.join(str(b['nombre']).split())}")
        bloquear(sc, f"banco:{limpio.lower()}|{id_pais or ''}")
        sc.add(f"SET @IdBanco{j} := NULL;")
        # sin espacios ni puntuación ("S.A." = "SA"); mayúsculas y tildes ya las iguala la collation
        sc.add(f"SELECT IdBanco INTO @IdBanco{j} FROM BANCO WHERE IFNULL(SoftDelete,0) = 0"
               f" AND REGEXP_REPLACE(Nombre, '[[:punct:][:space:]]', '') = {sc.lit(limpio)}"
               f"{f' AND (IdPais = {id_pais} OR IdPais IS NULL)' if id_pais else ''} ORDER BY IdPais IS NULL, IdBanco LIMIT 1;")
        columnas = {"IdPais": id_pais, "Nombre": b.get("nombre"), "Telefono": b.get("numerosTelefono"),
                    "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0}
        columnas = {k: v for k, v in columnas.items() if v is not None}
        sc.add(f"INSERT INTO BANCO ({', '.join(columnas)}) SELECT "
               f"{', '.join(sc.lit(v, f'BANCO.{k}') for k, v in columnas.items())} FROM DUAL WHERE @IdBanco{j} IS NULL;")
        sc.add(f"SET @IdBanco{j} := CAST(IFNULL(@IdBanco{j}, LAST_INSERT_ID()) AS UNSIGNED);")
        sc.insert("INFORME_BANCO", {"IdInforme": "@IdInforme", "IdBanco": f"@IdBanco{j}", "NumeroCuenta": b.get("numeroCuenta"),
                                    "Sectorista": b.get("sectoristaJefeCuenta"), "UsuCre": "@usuario", "FchCre": "@ahora",
                                    "SoftDelete": 0})
    sc.add()

    # ---- directorio: cada persona o empresa vive en DIRECTORIO_EJECUTIVO (se reutiliza entre informes)
    for j, e in enumerate(directorio):
        buscar_o_crear_directivo(sc, f"@IdDir{j}", e, j, m)
        sc.insert("INFORME_DIRECTORIO_EJECUTIVO", {
            "IdInforme": "@IdInforme", "IdDirectorioEjecutivo": f"@IdDir{j}", "Cargo": e.get("cargo"),
            "VinculadoDesde": e.get("vinculadoDesde"), "CompaniaAnterior": e.get("companiaAnterior"),
            "Participacion": e.get("porcentaje"), "Orden": e.get("orden"),
            "EsParticipanteDirectiva": bool01(e.get("esParteDirectorio")), "ApareceImpresoLista": bool01(e.get("lista")),
            "ImprimeDatosEjecutivos": bool01(e.get("detalleEjecutivo")),
            "UsuCre": "@usuario", "FchCre": "@ahora", "SoftDelete": 0})
        sc.add()

    # ---- balances: INFORME_BALANCE (cabecera del periodo) + una fila en la subtabla de su formato
    generar_balances(sc, d, m, plantilla)

    sc.add("COMMIT;")
    sc.add("DO RELEASE_ALL_LOCKS();  -- suelta los candados de compañías/directivos/bancos")
    sc.add()
    sc.add("SELECT @IdPedido AS IdPedido, @IdInforme AS IdInforme, @IdCompania AS IdCompania;")
    sc.add()
    # Verificación: filas esperadas (las que genera este script) contra las que quedaron en la base.
    esperado, esperado_balance = {}, {}
    for linea in sc.lineas:
        m_ = re.match(r"INSERT INTO (INFORME_\w+) ", linea)
        if m_ and m_.group(1) in TABLA_BALANCE.values():  # se enlazan por IdInformeBalance, no por IdInforme
            esperado_balance[m_.group(1)] = esperado_balance.get(m_.group(1), 0) + 1
        elif m_ and m_.group(1) != "INFORME_PEDIDO":
            esperado[m_.group(1)] = esperado.get(m_.group(1), 0) + 1
    sc.add("-- ===== Verificación: compara lo esperado con lo que quedó guardado (todas las filas deben decir OK) =====")
    partes = ["SELECT 'INFORME' AS tabla, 1 AS esperado, COUNT(*) AS insertado FROM INFORME"
              " WHERE IdInforme = @IdInforme AND UrlDocumento = @origen AND IdPedido = @IdPedido AND IdCompania = @IdCompania",
              "SELECT 'PEDIDO', 1, COUNT(*) FROM PEDIDO WHERE IdPedido = @IdPedido",
              "SELECT 'INFORME_PEDIDO', 1, COUNT(*) FROM INFORME_PEDIDO WHERE IdInforme = @IdInforme AND IdPedido = @IdPedido"]
    partes += [f"SELECT '{tabla}', {n}, COUNT(*) FROM {tabla} WHERE IdInforme = @IdInforme" for tabla, n in esperado.items()]
    partes += [f"SELECT '{tabla}', {n}, COUNT(*) FROM {tabla} s JOIN INFORME_BALANCE b ON b.IdInformeBalance = s.IdInformeBalance"
               f" WHERE b.IdInforme = @IdInforme" for tabla, n in esperado_balance.items()]
    sc.add("SELECT tabla, esperado, insertado, IF(esperado = insertado, 'OK', 'REVISAR') AS estado FROM (")
    sc.add("  " + "\n  UNION ALL ".join(partes))
    sc.add(") v;")
    return sc


def guardar_sql(datos: dict, origen: str, salida: Path, maestros: Path = CARPETA / "datos" / "maestros.json") -> Script:
    """Genera el script del informe y lo escribe en salida (avisos como comentarios al inicio)."""
    sc = generar(datos, origen, Maestros(maestros))
    cabecera = [f"-- AVISO: {x}" for x in sc.avisos]
    salida.write_text("\n".join(cabecera + ([""] if cabecera else []) + sc.lineas) + "\n", encoding="utf-8")
    return sc


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", required=True, help="salida de extraer_campos.py")
    ap.add_argument("--origen", required=True, help="ruta/key del archivo original (va a INFORME.UrlDocumento)")
    ap.add_argument("--maestros", default=str(CARPETA / "datos" / "maestros.json"))
    ap.add_argument("--salida", required=True)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    datos = json.loads(Path(a.json).read_text(encoding="utf-8"))
    sc = guardar_sql(datos, a.origen, Path(a.salida), Path(a.maestros))
    print(f"SQL guardado en {a.salida} ({len(sc.lineas)} líneas)")
    for x in sc.avisos:
        print("  aviso:", x)


if __name__ == "__main__":
    main()
