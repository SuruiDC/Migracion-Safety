"""Convierte el archivo descargado en texto plano, igual que las ramas del Switch del flujo n8n.

Las tablas se escriben como "ETIQUETA | valor", que es lo que esperan los prompts.
Devuelve None cuando el archivo necesita OCR (imagen o PDF escaneado): eso lo resuelve llm.py.
"""
from __future__ import annotations

import csv
import io
import re
import struct

MIME_PDF = "application/pdf"
MIME_DOC = "application/msword"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_XLS = "application/vnd.ms-excel"
MIMES_IMAGEN = {"image/png", "image/jpeg", "image/gif", "image/webp"}
MIMES_XML = {"text/xml", "application/xml"}
MIMES_SOPORTADOS = {MIME_PDF, MIME_DOC, MIME_DOCX, MIME_XLSX, MIME_XLS, "text/csv", "text/html", *MIMES_IMAGEN, *MIMES_XML}

# Menos caracteres que esto en un PDF = probablemente escaneado -> OCR.
MINIMO_TEXTO_PDF = 50


class FormatoNoSoportado(Exception):
    pass


def extraer_texto(datos: bytes, mime: str) -> str | None:
    if mime == MIME_PDF:
        texto = pdf_a_texto(datos)
        return texto if len(texto.strip()) >= MINIMO_TEXTO_PDF else None
    if mime == MIME_DOC:
        return doc_a_texto(datos)
    if mime == MIME_DOCX:
        return docx_a_texto(datos)
    if mime in MIMES_IMAGEN:
        return None
    if mime in MIMES_XML:
        return decodificar(datos)
    if mime == "text/html":
        return html_a_markdown(decodificar(datos))
    if mime == MIME_XLSX:
        return xlsx_a_texto(datos)
    if mime == MIME_XLS:
        return xls_a_texto(datos)
    if mime == "text/csv":
        return csv_a_texto(decodificar(datos))
    raise FormatoNoSoportado(mime)


def decodificar(datos: bytes) -> str:
    for codificacion in ("utf-8-sig", "cp1252"):
        try:
            return datos.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return datos.decode("latin-1")


# ---------------------------------------------------------------- tablas (común a .doc y .docx)

def renderizar_fila(celdas: list[list[str]]) -> list[str]:
    limpias = [[re.sub(r"\s+", " ", t).strip() for t in c if t and t.strip()] for c in celdas]
    con_texto = [c for c in limpias if c]
    if not con_texto:
        return []
    if len(con_texto) == 1:
        return con_texto[0]
    filas = max(len(c) for c in con_texto)
    if filas > 1 and all(len(c) == filas for c in con_texto):
        return [" | ".join(c[i] for c in con_texto) for i in range(filas)]
    return [" | ".join(" / ".join(c) for c in limpias)]


def _colapsar(lineas: list[str]) -> str:
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip()


# ---------------------------------------------------------------- PDF

def pdf_a_texto(datos: bytes) -> str:
    """Igual que 'Extract from .pdf (posiciones)': une las columnas de cada renglón con ' | '."""
    import pdfplumber

    paginas = []
    try:
        with pdfplumber.open(io.BytesIO(datos)) as pdf:
            for pagina in pdf.pages:
                palabras = pagina.extract_words(keep_blank_chars=False, use_text_flow=False)
                paginas.append("\n".join(_renglones_pdf(palabras)))
    except Exception:
        return _pdf_basico(datos)
    texto = "\n\n".join(paginas).strip()
    return texto or _pdf_basico(datos)


def _renglones_pdf(palabras: list[dict]) -> list[str]:
    piezas = sorted(
        ({"t": p["text"], "x": p["x0"], "y": p["top"], "ancho": p["x1"] - p["x0"], "alto": (p["bottom"] - p["top"]) or 10}
         for p in palabras if p["text"].strip()),
        key=lambda p: (p["y"], p["x"]),
    )
    renglones: list[dict] = []
    for pieza in piezas:
        renglon = next((r for r in renglones if abs(r["y"] - pieza["y"]) <= max(2, pieza["alto"] * 0.35)), None)
        if renglon:
            renglon["piezas"].append(pieza)
        else:
            renglones.append({"y": pieza["y"], "piezas": [pieza]})

    salida = []
    for renglon in sorted(renglones, key=lambda r: r["y"]):
        linea, fin_anterior = "", None
        for pieza in sorted(renglon["piezas"], key=lambda p: p["x"]):
            if fin_anterior is not None:
                espacio = pieza["x"] - fin_anterior
                ancho_caracter = pieza["alto"] * 0.5
                if espacio > max(12, ancho_caracter * 3):
                    linea += " | "
                elif espacio > ancho_caracter * 0.2 and not linea.endswith(" "):
                    linea += " "
            linea += pieza["t"]
            fin_anterior = pieza["x"] + pieza["ancho"]
        linea = re.sub(r"[ \t]+", " ", linea).strip()
        if linea:
            salida.append(linea)
    return salida


def _pdf_basico(datos: bytes) -> str:
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(datos)) as pdf:
            return "\n\n".join((p.extract_text() or "") for p in pdf.pages).strip()
    except Exception:
        return ""


# ---------------------------------------------------------------- DOCX

def docx_a_texto(datos: bytes) -> str:
    from docx import Document
    from docx.oxml.ns import qn

    # Word guarda los cuadros de texto dos veces (mc:Choice y mc:Fallback): solo se lee el primero.
    fallback = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"

    def texto_parrafo(p) -> str:
        partes = []

        def recorrer(nodo):
            for hijo in nodo:
                if hijo.tag == fallback:
                    continue
                if hijo.tag == qn("w:t") and hijo.text:
                    partes.append(hijo.text)
                elif hijo.tag in (qn("w:tab"), qn("w:br"), qn("w:cr")):
                    partes.append(" ")
                recorrer(hijo)

        recorrer(p)
        return re.sub(r"\s+", " ", "".join(partes)).strip()

    def lineas_tabla(tbl) -> list[str]:
        salida = []
        for tr in tbl.findall(qn("w:tr")):
            celdas = []
            for tc in tr.findall(qn("w:tc")):
                celda = []
                for hijo in tc:
                    if hijo.tag == qn("w:p"):
                        celda.append(texto_parrafo(hijo))
                    elif hijo.tag == qn("w:tbl"):
                        celda.extend(lineas_tabla(hijo))
                celdas.append(celda)
            salida.extend(renderizar_fila(celdas))
        return salida

    documento = Document(io.BytesIO(datos))
    lineas: list[str] = []
    for hijo in documento.element.body:
        if hijo.tag == qn("w:p"):
            lineas.append(texto_parrafo(hijo))
        elif hijo.tag == qn("w:tbl"):
            lineas.extend(lineas_tabla(hijo))
            lineas.append("")
    return _colapsar(lineas)


# ---------------------------------------------------------------- DOC (Word 97-2003)

_CP1252_ALTO = "€\u0081‚ƒ„…†‡ˆ‰Š‹Œ\u008dŽ\u008f\u0090‘’“”•–—˜™š›œ\u009džŸ"


def doc_a_texto(datos: bytes) -> str:
    """Igual que 'Extract from .doc' + 'Clean Extraction1': Word binario con tablas; si no lo es, RTF/OLE."""
    try:
        parrafos = _extraer_doc(datos)
    except Exception:
        parrafos = None
    if parrafos is not None:
        return _texto_desde_parrafos(parrafos)
    return _limpiar_no_word(datos.decode("utf-8", errors="replace"))


def _u16(b, o): return struct.unpack_from("<H", b, o)[0]
def _u32(b, o): return struct.unpack_from("<I", b, o)[0]
def _i16(b, o): return struct.unpack_from("<h", b, o)[0]


def _extraer_doc(datos: bytes):
    import olefile

    if not olefile.isOleFile(datos):
        return None
    ole = olefile.OleFileIO(datos)
    if not ole.exists("WordDocument"):
        return None
    wd = ole.openstream("WordDocument").read()
    if _u16(wd, 0) != 0xA5EC:
        return None
    nombre_tabla = "1Table" if _u16(wd, 0x0A) & 0x0200 else "0Table"
    if not ole.exists(nombre_tabla):
        return None
    tabla = ole.openstream(nombre_tabla).read()

    pos = 32
    csw = _u16(wd, pos); pos += 2 + csw * 2
    cslw = _u16(wd, pos); pos += 2
    base_lw = pos
    lw = lambda i: _u32(wd, base_lw + i * 4) if i < cslw else 0
    ccp_total = sum(lw(i) for i in range(3, 11))
    ccp_texto = lw(3)
    inicio_cuadros = sum(lw(i) for i in range(3, 9))
    pos += cslw * 4 + 2
    fc_lcb = lambda i: (_u32(wd, pos + i * 8), _u32(wd, pos + i * 8 + 4))

    fc_clx, lcb_clx = fc_lcb(33)
    p = fc_clx
    while p < fc_clx + lcb_clx and tabla[p] == 0x01:
        p += 3 + _i16(tabla, p + 1)
    if tabla[p] != 0x02:
        return None
    lcb_plc = _u32(tabla, p + 1)
    plc = p + 5
    n_piezas = (lcb_plc - 4) // 12

    caracteres = []  # (caracter, fc, cp)
    for i in range(n_piezas):
        cp_inicio = _u32(tabla, plc + i * 4)
        cp_fin = min(_u32(tabla, plc + (i + 1) * 4), ccp_total or float("inf"))
        if cp_fin <= cp_inicio:
            continue
        fc_bruto = _u32(tabla, plc + (n_piezas + 1) * 4 + i * 8 + 2)
        fc = fc_bruto & 0x3FFFFFFF
        cantidad = int(cp_fin - cp_inicio)
        if fc_bruto & 0x40000000:
            inicio = fc // 2
            for k, b in enumerate(wd[inicio:inicio + cantidad]):
                c = _CP1252_ALTO[b - 0x80] if 0x80 <= b <= 0x9F else chr(b)
                caracteres.append((c, inicio + k, cp_inicio + k))
        else:
            for k in range(cantidad):
                o = fc + k * 2
                if o + 2 > len(wd):
                    break
                caracteres.append((chr(_u16(wd, o)), o, cp_inicio + k))

    rangos = _propiedades_parrafo(wd, tabla, *fc_lcb(13))

    def propiedades_en(fc):
        bajo, alto = 0, len(rangos) - 1
        while bajo <= alto:
            medio = (bajo + alto) // 2
            r = rangos[medio]
            if fc < r[0]:
                alto = medio - 1
            elif fc >= r[1]:
                bajo = medio + 1
            else:
                return r[2], r[3]
        return False, False

    # Cuadros de texto (p. ej. títulos de sección de Kreller): se ubican por el ancla de su forma.
    cuadros = []
    try:
        caracter_por_cp = {cp: c for c, _, cp in caracteres}
        ancla_por_forma = {}
        fc_spa, lcb_spa = fc_lcb(40)
        if lcb_spa >= 30:
            n = (lcb_spa - 4) // 30
            for i in range(n):
                ancla_por_forma[_u32(tabla, fc_spa + (n + 1) * 4 + i * 26)] = _u32(tabla, fc_spa + i * 4)
        fc_txbx, lcb_txbx = fc_lcb(56)
        if lcb_txbx >= 26:
            n = (lcb_txbx - 4) // 26
            for i in range(n - 1):
                ancla = ancla_por_forma.get(_u32(tabla, fc_txbx + (n + 1) * 4 + i * 22 + 14))
                if ancla is None:
                    continue
                texto = ""
                desde = inicio_cuadros + _u32(tabla, fc_txbx + i * 4)
                hasta = inicio_cuadros + _u32(tabla, fc_txbx + (i + 1) * 4)
                for cp in range(desde, hasta):
                    c = caracter_por_cp.get(cp)
                    if c is None:
                        continue
                    if ord(c) in (0x0D, 0x0B, 0x07):
                        texto += "\n"
                    elif ord(c) >= 0x20 or ord(c) == 0x09:
                        texto += c
                lineas = [re.sub(r"\s+", " ", t).strip() for t in texto.split("\n")]
                lineas = [t for t in lineas if t]
                if lineas:
                    cuadros.append((ancla, lineas))
    except Exception:
        cuadros = []
    cuadros.sort(key=lambda x: x[0])

    parrafos = []  # dicts: texto, fin_celda, en_tabla, fin_fila
    actual = ""
    instruccion: list[bool] = []
    for c, fc, cp in caracteres:
        if cp >= ccp_texto:
            break
        while cuadros and cuadros[0][0] <= cp:
            if actual.strip():
                parrafos.append({"texto": actual, "fin_celda": False, "en_tabla": False, "fin_fila": False})
                actual = ""
            for linea in cuadros.pop(0)[1]:
                parrafos.append({"texto": linea, "fin_celda": False, "en_tabla": False, "fin_fila": False})
        code = ord(c)
        if code == 0x13:
            instruccion.append(True); continue
        if code == 0x14:
            if instruccion:
                instruccion[-1] = False
            continue
        if code == 0x15:
            if instruccion:
                instruccion.pop()
            continue
        if True in instruccion:
            continue
        if code in (0x0D, 0x07):
            en_tabla, fin_fila = propiedades_en(fc)
            parrafos.append({"texto": actual, "fin_celda": code == 0x07, "en_tabla": en_tabla, "fin_fila": fin_fila})
            actual = ""
            continue
        if code in (0x0B, 0x0C, 0x0E):
            actual += "\n"; continue
        if code == 0x1E:
            actual += "-"; continue
        if code in (0xA0, 0x09):
            actual += " "; continue
        if code < 0x20:
            continue
        actual += c
    if actual:
        parrafos.append({"texto": actual, "fin_celda": False, "en_tabla": False, "fin_fila": False})
    # Recompone pares sustitutos UTF-16 que quedaron sueltos al leer por unidades.
    for p in parrafos:
        p["texto"] = p["texto"].encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return parrafos


def _propiedades_parrafo(wd: bytes, tabla: bytes, fc: int, lcb: int):
    rangos = []
    if not lcb:
        return rangos
    n = (lcb - 4) // 8
    for i in range(n):
        pn = _u32(tabla, fc + (n + 1) * 4 + i * 4)
        pagina = wd[pn * 512: pn * 512 + 512]
        if len(pagina) < 512:
            continue
        crun = pagina[511]
        for j in range(crun):
            inicio = _u32(pagina, j * 4)
            fin = _u32(pagina, (j + 1) * 4)
            b_offset = pagina[(crun + 1) * 4 + j * 13] * 2
            en_tabla = fin_fila = False
            if b_offset:
                try:
                    cb = pagina[b_offset]
                    pos = b_offset + 1
                    if cb == 0:
                        cb = pagina[pos]; pos += 1
                    largo = cb * 2 - (0 if pagina[b_offset] == 0 else 1)
                    p = pos + 2
                    limite = min(pos + largo, 511)
                    while p + 2 <= limite:
                        sprm = _u16(pagina, p); p += 2
                        spra = sprm >> 13
                        tam = [1, 1, 2, 4, 2, 2, 0, 3][spra]
                        if spra == 6:
                            tam = (_u16(pagina, p) + 1) if sprm == 0xD608 else pagina[p] + 1
                        if sprm in (0x2416, 0x244B) and pagina[p]:
                            en_tabla = True
                        if sprm == 0x6649 and _u32(pagina, p) > 0:
                            en_tabla = True
                        if sprm in (0x2417, 0x244C) and pagina[p]:
                            fin_fila = True
                        p += tam
                except (IndexError, struct.error):
                    pass
            rangos.append((inicio, fin, en_tabla, fin_fila))
    return sorted(rangos, key=lambda r: r[0])


def _texto_desde_parrafos(parrafos) -> str:
    lineas: list[str] = []
    celda: list[str] = []
    fila: list[list[str]] = []
    for p in parrafos:
        if p["en_tabla"] or p["fin_celda"]:
            if p["fin_fila"]:
                if celda:
                    fila.append(celda)
                lineas.extend(renderizar_fila(fila))
                fila, celda = [], []
                continue
            celda.append(p["texto"])
            if p["fin_celda"]:
                fila.append(celda)
                celda = []
            continue
        if fila or celda:
            if celda:
                fila.append(celda)
            lineas.extend(renderizar_fila(fila))
            fila, celda = [], []
        lineas.append(re.sub(r"[ \t]+", " ", p["texto"]).strip())
    if celda:
        fila.append(celda)
    if fila:
        lineas.extend(renderizar_fila(fila))
    return _colapsar(lineas)


# ---------------------------------------------------------------- RTF / OLE no-Word (Clean Extraction1)

_GRUPOS_RTF_DESCARTAR = {
    "pict", "shppict", "nonshppict", "object", "objdata", "bin", "fonttbl", "colortbl", "stylesheet", "info",
    "header", "footer", "headerf", "footerf", "headerl", "footerl", "headerr", "footerr", "listtable",
    "listoverridetable", "rsidtbl", "generator", "themedata", "colorschememapping", "latentstyles", "datafield",
    "xmlnstbl", "filetbl", "revtbl", "protusertbl",
}


def _quitar_grupos_rtf(s: str) -> str:
    out, i, n = [], 0, len(s)
    while i < n:
        if s[i] == "{":
            m = re.match(r"\{\\(?:\*\\)?([a-zA-Z]+)", s[i:i + 40])
            if m and m.group(1) in _GRUPOS_RTF_DESCARTAR:
                profundidad, j = 1, i + 1
                while j < n and profundidad > 0:
                    if s[j] == "\\" and j + 1 < n:
                        j += 2; continue
                    if s[j] == "{":
                        profundidad += 1
                    elif s[j] == "}":
                        profundidad -= 1
                    j += 1
                i = j
                continue
        out.append(s[i]); i += 1
    return "".join(out)


def _limpiar_rtf(s: str) -> str:
    for _ in range(3):
        s = _quitar_grupos_rtf(s)
    s = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) % 65536), s)
    s = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("cp1252", "replace"), s)
    # Marcadores que no son espacios: si fueran "\n" o "\t", el borrado de "\comando " de abajo
    # se los comería (pasaba en el flujo n8n y las celdas quedaban pegadas: "COMPANY NAMEACME").
    salto, celda = "\ue000", "\ue001"
    for patron, reemplazo in ((r"\\par\b", salto), (r"\\line\b", salto), (r"\\cell\b", celda), (r"\\row\b", salto), (r"\\tab\b", " ")):
        s = re.sub(patron, reemplazo, s)
    s = re.sub(r"\\[a-zA-Z]+-?\d*\s?", "", s)
    s = re.sub(r"\\[^a-zA-Z]", "", s)
    s = re.sub(r"[{}]", "", s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", "", s)
    s = s.replace("\r", "").replace("\n", "")  # en RTF los saltos de línea del archivo no son texto
    s = re.sub(rf"\s*{celda}\s*(?={salto}|$)", "", s)  # última celda de la fila
    return s.replace(celda, " | ").replace(salto, "\n")


_BASURA = [re.compile(p, re.I) for p in (
    r"^bjbj", r"Microsoft Word", r"Normal\.dot", r"WordDocument", r"CompObj", r"SummaryInformation",
    r"Times New Roman", r"Calibri", r"Adobe Systems", r"Copyright \d{4}", r"theme/theme", r"themeManager",
    r"schemas\.openxmlformats", r"xmlns:", r"<\?xml", r"datastoreItem", r"clrMap", r"<a:", r"<ds:", r"\.xmlPK$",
    r"\.rels$", r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", r"Root Entry", r"R o o t {2,}E n t r y",
)]


def _bloques_prosa(s: str) -> list[str]:
    tramos = re.findall(r"[\w áéíóúÁÉÍÓÚñÑüÜ¿¡.,;:()\-/\"'\n\r\t°%&+=*<>\[\]{}!?#@$\\|~`^]{25,}", s)
    expandidos = []
    for t in tramos:
        if len(t) > 500:
            for parte in re.split(r"\n{2,}", t):
                expandidos.extend(parte.split("\n") if len(parte) > 1000 else [parte])
        else:
            expandidos.append(t)

    def sesgado(t):
        return max(t.count(c) for c in set(t)) / len(t) > 0.6

    def volcado_hex(t):
        compacto = re.sub(r"\s", "", t)
        return len(compacto) >= 40 and len(re.findall(r"[0-9a-f]", compacto)) / len(compacto) > 0.85

    def parece_prosa(t):
        letras = len(re.findall(r"[A-Za-zÁÉÍÓÚáéíóúñÑ]", t))
        if letras / len(t) < 0.55 or not re.search(r"[A-Za-zÁÉÍÓÚáéíóúñÑ]{4,}", t):
            return False
        return len(re.findall(r"[À-ÿ]", t)) / len(t) <= 0.15

    limpios = []
    for t in (x.strip() for x in expandidos):
        if len(t) < 25 or sesgado(t) or volcado_hex(t) or not parece_prosa(t) or any(p.search(t) for p in _BASURA):
            continue
        t = re.sub(r"[ \t]+", " ", re.sub(r"\r\n?", "\n", t)).strip()
        if not limpios or limpios[-1] != t:
            limpios.append(t)
    return limpios


def _limpiar_no_word(crudo: str) -> str:
    if not crudo:
        return ""
    es_rtf = crudo.lstrip().startswith("{\\rtf")
    return "\n\n".join(_bloques_prosa(_limpiar_rtf(crudo) if es_rtf else crudo))


# ---------------------------------------------------------------- HTML, hojas de cálculo

def html_a_markdown(html: str) -> str:
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    sopa = BeautifulSoup(html, "html.parser")
    for etiqueta in sopa.find_all(["img", "figure", "script", "style"]):
        etiqueta.decompose()
    return markdownify(str(sopa)).strip()


def _filas_a_texto(filas, titulo: str | None = None) -> list[str]:
    salida = [f"## {titulo}"] if titulo else []
    for fila in filas:
        celdas = ["" if v is None else str(v).strip() for v in fila]
        linea = " | ".join(c for c in celdas if c)
        if linea:
            salida.append(linea)
    return salida


def xlsx_a_texto(datos: bytes) -> str:
    from openpyxl import load_workbook

    libro = load_workbook(io.BytesIO(datos), read_only=True, data_only=True)
    varias = len(libro.worksheets) > 1
    lineas = []
    for hoja in libro.worksheets:
        lineas.extend(_filas_a_texto(hoja.iter_rows(values_only=True), hoja.title if varias else None))
    return "\n".join(lineas)


def xls_a_texto(datos: bytes) -> str:
    import xlrd

    libro = xlrd.open_workbook(file_contents=datos)
    varias = libro.nsheets > 1
    lineas = []
    for hoja in libro.sheets():
        lineas.extend(_filas_a_texto((hoja.row_values(i) for i in range(hoja.nrows)), hoja.name if varias else None))
    return "\n".join(lineas)


def csv_a_texto(texto: str) -> str:
    try:
        dialecto = csv.Sniffer().sniff(texto[:5000], delimiters=",;\t|")
    except csv.Error:
        dialecto = csv.excel
    return "\n".join(_filas_a_texto(csv.reader(io.StringIO(texto), dialecto)))
