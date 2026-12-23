"""Versión en Python del flujo n8n "[STAGING] Extracción de campos para investigación".

Uso:
    # Igual que el webhook: body con fileKey (S3), mimeType, secciones y prompt opcional
    python extraer_campos.py --request body.json

    # Probar con un archivo local (no toca S3)
    python extraer_campos.py --archivo informe.pdf --secciones secciones.json [--notas "..."]

El JSON resultante sale por stdout; el consumo de tokens, por stderr.

Variables de entorno (además de las de llm.py):
    EXTRACCION_S3_BUCKET      defecto maximilian-repositorio-staging
    EXTRACCION_API_URL        URL base del backend (lo que hoy hace el subflujo "Listado de Empresas [STAGING]")
    EXTRACCION_API_TOKEN      token Bearer fijo para el backend (pruebas; vence)
    EXTRACCION_OAUTH_TOKEN_URL, EXTRACCION_OAUTH_CLIENT_ID, EXTRACCION_OAUTH_CLIENT_SECRET, EXTRACCION_OAUTH_SCOPE
                              alternativa al token fijo: OAuth2 client credentials, se renueva solo
    EXTRACCION_API_ID_USUARIO / _ID_EMPRESA / _ID_ROL / _USERNAME
                              cabeceras que envía n8n; por defecto 32 / 1 / 5 / sistema.n8n
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from dotenv import load_dotenv

# Antes de importar llm, que lee sus variables al cargarse. No pisa variables ya definidas
# (en Lambda no hay .env y se usan las de la función).
load_dotenv(Path(__file__).parent / ".env")

import extractores  # noqa: E402
import llm  # noqa: E402

CARPETA_PROMPTS = Path(__file__).parent / "prompts"
SECCIONES = ["identificacion", "legales", "ramoOperaciones", "informacionFinanciera",
             "bancosProveedores", "datosGenerales", "directorioEjecutivo", "balances"]
IDS_LISTAS_MAESTRAS = [26, 58, 59, 83, 84, 1, 7, 25, 44, 47, 49, 52, 54, 55]
ID_MAESTRO_MONEDAS = 12
CAMPOS_MONEDA_LEGALES = ("operacionesCambioDivisas",)

# Respaldo si api/TablaMaestra/listaCorta falla (copiado del nodo "Code in JavaScript3").
RESPALDO_MONEDAS = "1|Nuevo Sol|PEN|S/.;2|Dólar Americano|USD|US$;3|Euro|EUR|€;4|Libra Esterlina|GBP|£;5|Yen Japonés|JPY|¥;6|Franco Suizo|CHF|Fr.;7|Dólar Canadiense|CAD|CA$;8|Dólar Australiano|AUD|A$;9|Yuan Chino|CNY|¥;10|Won Surcoreano|KRW|₩;11|Dólar de Singapur|SGD|S$;12|Dólar de Hong Kong|HKD|HK$;13|Peso Argentino|ARS|Ps$;14|Real Brasileño|BRL|R$;15|Peso Chileno|CLP|Ps$;16|Peso Colombiano|COP|Ps$;17|Peso Mexicano|MXN|Ps$;18|Boliviano|BOB|Bs.;19|Guaraní Paraguayo|PYG|₲;20|Peso Uruguayo|UYU|Ps$;21|Bolívar Venezolano|VES|Bs.S;22|Quetzal Guatemalteco|GTQ|Q;23|Lempira Hondureño|HNL|Lps;24|Córdoba Nicaragüense|NIO|C$;25|Colón Costarricense|CRC|C/.;26|Balboa Panameño|PAB|B/.;27|Peso Dominicano|DOP|RD$;28|Peso Cubano|CUP|Ps$;29|Gourde Haitiano|HTG|G;30|Dólar de Trinidad|TTD|TT$;31|Lek albanés|ALL|L;32|Afgano|AFN|؋;33|Florín antillano neerlandés|ANG|ƒ;34|Florín de Aruba|AWG|Afl.;35|Azerbaiyán Manat|AZN|₼;36|Marco convertible|BAM|KM;37|Dólar de Barbados|BBD|BDS$;38|Lev búlgaro|BGN|лв;39|Dólar Bermudeño|BMD|BD$;40|Dólar de Brunei|BND|$;41|Dólar de las Bahamas|BSD|$;42|Bitcoin|BTC|Ƀ;43|Pula|BWP|P;44|Rublo bielorruso|BYN|Br;45|Dólar de belice|BZD|BZ$;46|Corona checa (pl. Koruny)|CZK|Kč;47|Corona Danesa|DKK|Kr;48|Libra egipcia|EGP|£;49|Dólar Fiyiano|FJD|FJ$;50|Libra de las Islas Malvinas|FKP|£;51|Ghana Cedi|GHS|¢;52|Libra de gibraltar|GIP|£;53|Dólar Guyanés|GYD|G$;54|Kuna|HRK|kn;55|Forint|HUF|Ft;56|Rupia|IDR|Rp;57|Nuevo séquel israelí|ILS|₪;58|Rupia india|INR|₹;59|Rial iraní|IRR|﷼;60|Corona de Islandia|ISK|kr;61|Dólar Jamaicano|JMD|J$;62|Som|KGS|лв;63|Riel|KHR|៛;64|Won norcoreano|KPW|₩;65|Dólar de las Islas Caimán|KYD|CI$;66|Tenge|KZT|лв;67|Kip|LAK|₭;68|Libra Libanesa|LBP|£;69|Rupia de Sri Lanka|LKR|₨;70|Dólar liberiano|LRD|$;71|Denar|MKD|ден;72|Tugrik|MNT|₮;73|Rupia de Mauricio|MUR|₨;74|Ringgit malayo|MYR|RM;75|Metical mozambiqueño|MZN|MT;76|Dólar namibio|NAD|N$;77|Naira|NGN|₦;78|Corona noruega|NOK|kr;79|Rupia nepalesa|NPR|₨;80|Dolar de Nueva Zelanda|NZD|NZ$;81|Rial omaní|OMR|ر.ع.;82|Peso Filipino|PHP|₱;83|Rupia pakistaní|PKR|₨;84|Zloty|PLN|zł;85|Rial catarí|QAR|ر.ق;86|Leu rumano|RON|L;87|Dinar serbio|RSD|Дин.;88|Rublo|RUB|₽;89|Riyal saudí|SAR|ر.س;90|Dólar de las Islas Salomón|SBD|$;91|Rupia de las Seychelles|SCR|Rs;92|Corona sueca|SEK|kr;93|Libra de Santa Elena|SHP|£;94|Chelín somalí|SOS|Sh.So.;95|Dólar surinamés|SRD|Sr$;96|Colón Salvadoreño|SVC|C/.;97|Libra siria|SYP|ل.س;98|Baht|THB|฿;99|Lira turca|TRY|₺;100|Grivna|UAH|₴;101|Sum uzbeko|UZS|лв;102|Dong Vietnamita|VND|₫;103|Dólar del Caribe Oriental|XCD|EC$;104|Rial yemení|YER|﷼;105|Rand|ZAR|R;106|Bolívar Fuerte|VEF|Bs. F.;107|Inti|PEI|I/.;108|Austral|ARA|₳;109|Sucre|ECS|S/.;110|Escudo|CLE|E/.;111|Nuevo dólar taiwanés|TWD|NT$;112|Nuevo Peso Uruguayo|UYN|N$;113|Cruzeiro real|BRR|CR$;114|Franco guineano|GNF|FG;115|Bolívar digital|VED|Bs.D;116|Dírham de los Emiratos Árabes Unidos|AED|د.إ;117|Sol de oro|PES|S/.;118|Dólar taiwanés|TWS|NT$;119|Franco congoleño|CDF|FC;121|Peso mexicano (1861–1992)|MXP|Ps$;122|Peso argentino moneda nacional (1881–1969)|ARM|Ps$;123|Peso ley argentino (1970–1983)|ARL|Ps$;124|Peso uruguayo (1896–1975)|UYP|Ps$"

CUENTAS_BALANCE = {
    1: "efectivoEquivalente otrosActivosFinancierosCorriente cuentasCobrarCorriente inventariosCorriente activosBiologicosCorriente activosImpuestosGanancias otrosActivosNoFinancierosCorriente totalActivoCorriente otrosActivosFinancierosNoCorriente inversionesSubsidiarias cuentasCobrarNoCorriente inventariosNoCorriente activosBiologicosNoCorriente propiedadesInversion propiedadesPlantaEquipo intangibles activosImpuestosDiferidos activosImpuestosCorrientes plusvalia otrosActivosNoFinancierosNoCorriente totalActivoNoCorriente totalActivo otrosPasivosFinancierosCorriente cuentasPagarCorriente beneficiosEmpleadosCorriente otrasProvisionesCorriente impuestosGananciasCorriente otrosPasivosNoFinancierosCorriente totalPasivoCorriente otrosPasivosFinancierosNoCorriente cuentasPagarNoCorriente beneficiosEmpleadosNoCorriente otrasProvisionesNoCorriente impuestosDiferidosNoCorriente impuestosCorrientesNoCorriente otrosPasivosNoFinancierosNoCorriente totalPasivoNoCorriente totalPasivos capitalEmitido primasEmision accionesInversion accionesCartera otrasReservasCapital resultadosAcumulados otrasReservasPatrimonio totalPatrimonio totalPasivoPatrimonio ingresosOrdinarios costoVentas gananciaBruta gastosVentas gastosAdministracion otrosIngresosOperativos otrosGastosOperativos otrasGananciasPerdidas gananciaOperativa ingresosFinancieros ingresosIntereses gastosFinancieros deterioroValor otrosIngresosSubsidiarias diferenciasCambio gananciaAntesImpuestos ingresoGastoImpuesto operacionesDescontinuadas gananciaNeta".split(),
    2: "totalActivoCorriente totalActivoNoCorriente totalActivo totalPasivoCorriente totalPasivoNoCorriente totalPasivos totalPatrimonio totalPasivoPatrimonio ingresosOrdinarios gananciaNeta".split(),
    3: "disponible fondosInterbancarios inversionesValorRazonable carteraCreditos derivadosNegociacionActivo derivadosCoberturaActivo bienesRealizables participacionesSubsidiarias inmuebleMobiliarioEquipo impuestoRentaDiferido otrosActivos totalActivos obligacionesPublico fondosInterbancariosPasivo adeudosFinancieras derivadosNegociacionPasivo derivadosCoberturaPasivo cuentasPagarProvisiones totalPasivo capitalSocial reservas resultadosNoRealizados resultadoEjercicio totalPatrimonio totalPasivoPatrimonio ingresosIntereses utilidadEjercicio".split(),
    4: "efectivoDisponible inversionesFinancieras prestamosInteresesNetos primasCobrar deudasReaseguradores activosVenta propiedadesInversion propiedadPlantaEquipo otrosActivos totalActivos obligacionesAsegurados reservasSiniestros reservasTecnicas obligacionesReaseguradores obligacionesFinancieras cuentasPagar otrosPasivos totalPasivo capitalSocial aportesCapitalNoCapitalizados resultadosAcumulados patrimonioRestringido totalPatrimonio totalPasivoPatrimonio primasGanadasNetas utilidadNeta".split(),
    5: "tipoCambio efectivo existencias deudores totalCorriente bienesTongibles activosIntangibles activoFijoNeto totalActivos prestamos acreedores pasivosCorrientes pasivosNoCorrientes pasivosLargoPlazo totalPasivosNoCorrientes totalPasivos capital reservas resultadosAcumulados resultadoEjercicio otrasCuentas totalPatrimonio totalPasivosPatrimonio ventasNetas costoVentas costoMateriales gananciaBruta otrosGastosOperativos costoEmpleados depreciacion ingresosFinancieros gastosFinancieros interesesPagados plFinanciero ingresosExtraordinarios gastosExtraordinarios plExtraordinario gananciaAntesImpuestos impuestos gananciaNeta ebit ebitda ganancia".split(),
}
ENTEROS_TURQUIA = ["ano", "idMoneda", "duracionPeriodo", "idNivelConfiabilidad"]


class ErrorRequest(Exception):
    """Equivale a la respuesta 400 del flujo."""


# ---------------------------------------------------------------- entrada

def validar_request(body: dict) -> dict:
    if not isinstance(body, dict) or not body.get("fileKey") or not body.get("mimeType") or not body.get("secciones"):
        raise ErrorRequest("Faltan campos requeridos: fileKey, mimeType o secciones")
    secciones = {k: v for k, v in body["secciones"].items() if k in SECCIONES and isinstance(v, list) and v}
    if not secciones:
        raise ErrorRequest("No se solicitó ningún campo")
    if body["mimeType"] not in extractores.MIMES_SOPORTADOS:
        raise ErrorRequest(f"Tipo de archivo no soportado: {body['mimeType']}")
    return {"fileKey": body["fileKey"], "mimeType": body["mimeType"], "secciones": secciones, "notas": body.get("prompt") or ""}


def descargar_s3(file_key: str) -> bytes:
    import boto3

    bucket = os.getenv("EXTRACCION_S3_BUCKET", "maximilian-repositorio-staging")
    return boto3.client("s3").get_object(Bucket=bucket, Key=file_key)["Body"].read()


# ---------------------------------------------------------------- backend (subflujo "Listado de Empresas")

_token_oauth = {"valor": None, "vence": 0.0}
_lock_token = threading.Lock()


def _claims(token: str) -> dict:
    """Payload de un JWT sin verificar la firma (solo para leer región, client_id y vencimiento)."""
    import base64

    try:
        p = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    except Exception:
        return {}


def _token_refresh(refresh: str) -> str:
    """Renueva el access token del usuario con su refresh token (lo mismo que hace el front de Safety).
    Llama directo a Cognito; no necesita credenciales de AWS ni pasa por el backend."""
    viejo = _claims(os.getenv("EXTRACCION_API_TOKEN") or "")
    iss = str(viejo.get("iss") or "")
    region = os.getenv("EXTRACCION_COGNITO_REGION") or (iss.split(".")[1] if "cognito-idp." in iss else "")
    client_id = os.getenv("EXTRACCION_COGNITO_CLIENT_ID") or viejo.get("client_id")
    if not region or not client_id:
        raise RuntimeError("Para renovar el token falta EXTRACCION_COGNITO_REGION / EXTRACCION_COGNITO_CLIENT_ID "
                           "(o un EXTRACCION_API_TOKEN, aunque esté vencido, de donde sacarlos)")
    r = requests.post(
        f"https://cognito-idp.{region}.amazonaws.com/",
        headers={"Content-Type": "application/x-amz-json-1.1",
                 "X-Amz-Target": "AWSCognitoIdentityProviderService.InitiateAuth"},
        json={"AuthFlow": "REFRESH_TOKEN_AUTH", "ClientId": client_id, "AuthParameters": {"REFRESH_TOKEN": refresh}},
        timeout=30,
    )
    if r.status_code != 200:
        tipo = (r.json() if r.headers.get("content-type", "").startswith("application/") else {}).get("__type", r.status_code)
        raise RuntimeError(f"Cognito no renovó el token ({tipo}). Si el refresh token venció, copia uno nuevo a "
                           "EXTRACCION_COGNITO_REFRESH_TOKEN")
    res = r.json()["AuthenticationResult"]
    if res.get("RefreshToken"):  # rotación de refresh tokens activada: el anterior deja de servir
        from dotenv import set_key

        os.environ["EXTRACCION_COGNITO_REFRESH_TOKEN"] = res["RefreshToken"]
        set_key(str(Path(__file__).parent / ".env"), "EXTRACCION_COGNITO_REFRESH_TOKEN", res["RefreshToken"])
    return res["AccessToken"]


def _token_backend(forzar: bool = False) -> str | None:
    """Token para el backend, en este orden:
    - OAuth2 client credentials (EXTRACCION_OAUTH_TOKEN_URL), como la credencial del nodo HTTP en n8n;
    - token de usuario renovado con EXTRACCION_COGNITO_REFRESH_TOKEN;
    - token fijo EXTRACCION_API_TOKEN (vence en ~1 hora).
    Los dos primeros se guardan en memoria y se renuevan solos un minuto antes de vencer."""
    url_token = os.getenv("EXTRACCION_OAUTH_TOKEN_URL")
    refresh = os.getenv("EXTRACCION_COGNITO_REFRESH_TOKEN")
    if not url_token and not refresh:
        return os.getenv("EXTRACCION_API_TOKEN") or None
    with _lock_token:
        if not forzar and _token_oauth["valor"] and time.time() < _token_oauth["vence"] - 60:
            return _token_oauth["valor"]
        if not url_token:
            fijo = os.getenv("EXTRACCION_API_TOKEN") or ""
            if not forzar and fijo and time.time() < _claims(fijo).get("exp", 0) - 60:
                token = fijo  # el token fijo aún sirve: no se gasta una renovación
            else:
                token = _token_refresh(refresh)
            _token_oauth.update(valor=token, vence=float(_claims(token).get("exp") or time.time() + 3000))
            return token
        datos = {"grant_type": "client_credentials"}
        if os.getenv("EXTRACCION_OAUTH_SCOPE"):
            datos["scope"] = os.environ["EXTRACCION_OAUTH_SCOPE"]
        r = requests.post(url_token, data=datos, timeout=30,
                          auth=(os.environ["EXTRACCION_OAUTH_CLIENT_ID"], os.environ["EXTRACCION_OAUTH_CLIENT_SECRET"]))
        r.raise_for_status()
        resp = r.json()
        _token_oauth.update(valor=resp["access_token"], vence=time.time() + int(resp.get("expires_in", 3600)))
        return _token_oauth["valor"]


def backend(verbo: str, endpoint: str, query: dict | None = None, body=None):
    url = os.environ["EXTRACCION_API_URL"].rstrip("/") + "/" + endpoint
    # Mismas cabeceras que el nodo "CONSTANTES" del subflujo "Listado de Empresas [STAGING]".
    cabeceras = {
        "idUsuario": os.getenv("EXTRACCION_API_ID_USUARIO", "32"),
        "idEmpresa": os.getenv("EXTRACCION_API_ID_EMPRESA", "1"),
        "idRol": os.getenv("EXTRACCION_API_ID_ROL", "5"),
        "username": os.getenv("EXTRACCION_API_USERNAME", "sistema.n8n"),
    }
    token = _token_backend()
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    renovado = False
    for intento in range(3):  # reintenta caídas de red, timeouts y errores 5xx del backend
        try:
            r = requests.request(verbo, url, params=query, json=body, headers=cabeceras, timeout=30)
            if r.status_code == 401 and not renovado and (os.getenv("EXTRACCION_COGNITO_REFRESH_TOKEN")
                                                          or os.getenv("EXTRACCION_OAUTH_TOKEN_URL")):
                renovado = True  # token rechazado antes de tiempo: se pide uno nuevo y se repite una vez
                cabeceras["Authorization"] = f"Bearer {_token_backend(forzar=True)}"
                r = requests.request(verbo, url, params=query, json=body, headers=cabeceras, timeout=30)
            if r.status_code < 500 or intento == 2:
                break
        except (requests.ConnectionError, requests.Timeout):
            if intento == 2:
                raise
        time.sleep(2 * (intento + 1))
    r.raise_for_status()
    resp = r.json()
    # Nodo "Consulta exitosa": solo idTipoMensaje 1 o 2 cuentan como éxito.
    if isinstance(resp, dict) and resp.get("idTipoMensaje") not in (None, 1, 2):
        raise RuntimeError(f"{endpoint}: idTipoMensaje={resp.get('idTipoMensaje')} {resp.get('mensaje') or ''}".strip())
    return resp


def _aviso_mensaje(resp, endpoint: str, avisos: list) -> None:
    """idTipoMensaje 1 pasa como éxito en n8n, pero el backend lo usa también para avisos como
    'El usuario no tiene permiso...'. Se registra para que no pase desapercibido."""
    if isinstance(resp, dict) and resp.get("idTipoMensaje") == 1 and resp.get("mensaje"):
        aviso = f"{endpoint}: {resp['mensaje']}"
        if aviso not in avisos:
            avisos.append(aviso)


def _formatear_registros(registros) -> str:
    lineas = []
    for r in registros:
        num1, s1 = r.get("num1", r.get("Num1")), r.get("string1", r.get("String1"))
        if num1 is None or not s1:
            continue
        partes = [f"- {num1} = {s1}"] + [v for v in (r.get("string2", r.get("String2")), r.get("string3", r.get("String3"))) if v not in (None, "")]
        lineas.append(" / ".join(str(p) for p in partes))
    return "\n".join(lineas)


def cargar_listas(avisos: list) -> tuple[dict, str]:
    listas = {i: "" for i in IDS_LISTAS_MAESTRAS}
    try:
        resp = backend("GET", "api/TablaMaestra/listar", query={"idsMaestro": ",".join(map(str, IDS_LISTAS_MAESTRAS))})
        _aviso_mensaje(resp, "api/TablaMaestra/listar", avisos)
        grupos = (resp.get("result") or {}).get("lstTablaMaestra") or resp.get("lstTablaMaestra") or []
        for g in grupos:
            listas[int(g.get("idMaestro", g.get("IdMaestro")))] = _formatear_registros(g.get("items") or g.get("Items") or [])
        vacias = [i for i, v in listas.items() if not v]
        if vacias:
            avisos.append(f"El backend devolvió vacías las listas maestras {vacias}: esos campos quedarán en null")
    except Exception as e:
        avisos.append(f"Listas maestras no disponibles: {e}")
    listas = {k: v or "(sin opciones disponibles: devolver null)" for k, v in listas.items()}

    monedas = ""
    try:
        resp = backend("POST", "api/TablaMaestra/listaCorta", body={"idMaestro": ID_MAESTRO_MONEDAS})
        _aviso_mensaje(resp, "api/TablaMaestra/listaCorta", avisos)
        registros = resp if isinstance(resp, list) else next((v for v in resp.values() if isinstance(v, list)), [])
        monedas = _formatear_registros(registros)
    except Exception as e:
        avisos.append(f"Lista de monedas no disponible, se usa la de respaldo: {e}")
    if not monedas.strip():
        if not any("monedas" in a for a in avisos):
            avisos.append("El backend devolvió vacía la lista de monedas, se usa la de respaldo")
        monedas = "\n".join(f"- {i} = {n} / {c} / {s}" for i, n, c, s in (f.split("|") for f in RESPALDO_MONEDAS.split(";")))
    return listas, monedas


def coincidencias(endpoint: str, cuerpo: list, avisos: list) -> list:
    """Devuelve result[] alineado por posición con 'cuerpo' (así lo asume el flujo n8n)."""
    try:
        resp = backend("POST", endpoint, body=cuerpo)
        _aviso_mensaje(resp, endpoint, avisos)
        resultado = resp.get("result") if isinstance(resp, dict) else None
        return resultado if isinstance(resultado, list) else []
    except Exception as e:
        avisos.append(f"{endpoint} falló, todos quedan como nuevos: {e}")
        return []


# ---------------------------------------------------------------- prompts

def cargar_prompt(nombre: str, listas: dict, monedas: str) -> str:
    texto = (CARPETA_PROMPTS / f"{nombre}.md").read_text(encoding="utf-8")
    texto = texto.replace("{{MONEDAS}}", monedas)
    return re.sub(r"\{\{LISTA_(\d+)\}\}", lambda m: listas.get(int(m.group(1)), "(sin opciones disponibles: devolver null)"), texto)


# ---------------------------------------------------------------- formateo por sección (nodos "Format ...")

def _vacio_a_none(v):
    return None if v is None or v == "" else v


def _filtrar(datos, seccion: str, campos: list) -> dict:
    plano = datos.get(seccion, datos) if isinstance(datos, dict) else {}
    plano = plano if isinstance(plano, dict) else {}
    return {c: _vacio_a_none(plano.get(c)) for c in campos}


def _validador_monedas(monedas: str):
    ids = {int(m) for m in re.findall(r"^- (\d+) =", monedas, re.M)}
    por_codigo = {c.upper(): int(i) for i, c in re.findall(r"^- (\d+) = [^\n]*? / ([A-Za-z]{3}) ", monedas, re.M)}

    def validar(v):
        if v is None:
            return None
        if isinstance(v, str) and not v.strip().lstrip("-").isdigit():
            return por_codigo.get(v.strip().upper())
        try:
            return int(v) if int(v) in ids else None
        except (TypeError, ValueError):
            return None
    return validar


def formatear_legales(datos, campos, monedas, avisos) -> dict:
    plano = datos.get("legales", datos) if isinstance(datos, dict) else {}
    # El flujo intercambia estos dos campos a propósito (ver dudas en la respuesta).
    cruce = {"monedaTipoCambio": "operacionesCambioDivisas", "operacionesCambioDivisas": "monedaTipoCambio"}
    legales = {c: _vacio_a_none(plano.get(cruce.get(c, c))) for c in campos}
    validar = _validador_monedas(monedas)
    for c in legales:
        if c.startswith("moneda") or c in CAMPOS_MONEDA_LEGALES:
            legales[c] = validar(legales[c])

    companias = legales.get("companiasRelacionadas")
    if isinstance(companias, list) and companias:
        ids = coincidencias("api/Compania/obtenerCoincidencias", [{"NombreCompleto": c.get("empresa")} for c in companias], avisos)
        existentes, nuevas = [], []
        for i, c in enumerate(companias):
            id_compania = (ids[i] or {}).get("idCompania") if i < len(ids) else None
            if id_compania is not None:
                existentes.append({"idCompania": id_compania})
            else:
                nuevas.append({k: c.get(k) for k in ("empresa", "idFiscal", "pais", "tipoPersona", "IdTipoDocumento", "telefono")})
        legales["companiasRelacionadas"] = {"existentes": existentes, "nuevas": nuevas}
    return legales


def _normalizar_nombre(texto) -> str:
    t = unicodedata.normalize("NFD", str(texto or ""))
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).lower()
    t = re.sub(r"\band\b", "&", t.replace("&amp;", "&"))
    return re.sub(r"[^a-z0-9&]+", " ", t).strip()


def _unir_proveedores(base: dict, otro: dict) -> dict:
    r = dict(base)
    for k, v in otro.items():
        if r.get(k) in (None, "") and v not in (None, ""):
            r[k] = v
        elif k == "referenciaComercial" and v is True:
            r[k] = True
        elif k == "comentarios" and v not in (None, "") and r.get(k) not in (None, "") and str(v) not in str(r[k]):
            r[k] = f"{r[k]}. {v}"
    return r


def formatear_bancos_proveedores(datos, campos, monedas, avisos) -> dict:
    bp = _filtrar(datos, "bancosProveedores", campos)

    proveedores = bp.get("proveedores")
    if isinstance(proveedores, list):
        unicos, indice = [], {}
        for p in proveedores:
            clave = _normalizar_nombre((p or {}).get("nombre"))
            if clave and clave in indice:
                unicos[indice[clave]] = _unir_proveedores(unicos[indice[clave]], p)
            else:
                if clave:
                    indice[clave] = len(unicos)
                unicos.append(p)
        validar = _validador_monedas(monedas)
        for p in unicos:
            if isinstance(p, dict) and "operacionesCambioMoneda" in p:
                p["operacionesCambioMoneda"] = validar(p["operacionesCambioMoneda"])
        if unicos:
            ids = coincidencias("api/Compania/obtenerCoincidencias", [{"NombreCompleto": (p or {}).get("nombre")} for p in unicos], avisos)
            unicos = [{**p, "idCompania": (ids[i] or {}).get("idCompania") if i < len(ids) else None} for i, p in enumerate(unicos)]
        bp["proveedores"] = unicos

    bancos = bp.get("bancos")
    if isinstance(bancos, list) and bancos:
        ids = coincidencias("api/Banco/obtenerCoincidencias", [{"Nombre": b.get("nombre"), "Pais": b.get("pais")} for b in bancos], avisos)
        salida = []
        for i, b in enumerate(bancos):
            id_banco = (ids[i] or {}).get("idBanco") if i < len(ids) else None
            comunes = {k: b.get(k) for k in ("numeroCuenta", "sectoristaJefeCuenta", "numerosTelefono")}
            salida.append({"idBanco": id_banco, **comunes} if id_banco is not None else {"nombre": b.get("nombre"), "pais": b.get("pais"), **comunes})
        bp["bancos"] = salida
    return bp


def formatear_datos_generales(datos, campos, monedas, avisos) -> dict:
    dg = _filtrar(datos, "datosGenerales", campos)
    validar = _validador_monedas(monedas)  # el flujo no validaba estas monedas; aquí sí
    for c in dg:
        if c.startswith("moneda"):
            dg[c] = validar(dg[c])
    return dg


# El prompt del directorio usa sus propias llaves (las del flujo n8n); el modelo las recibe a ellas y
# formatear_directorio las traduce a los nombres que pide secciones.json.
CAMPOS_MODELO_DIRECTORIO = ["ejecutivo", "tipoPersona", "cargo", "vinculadoDesde", "companiaAnterior", "participacion",
                            "formaParteDirectorioEjecutivo", "figuraListadoEjecutivos", "existenDetallesEjecutivo", "datosPersona"]
# nombre pedido -> llave del modelo. Banderas -> INFORME_DIRECTORIO_EJECUTIVO:
# esParteDirectorio = EsParticipanteDirectiva, lista = ApareceImpresoLista, detalleEjecutivo = ImprimeDatosEjecutivos.
ALIAS_DIRECTORIO = {"esParteDirectorio": "formaParteDirectorioEjecutivo", "lista": "figuraListadoEjecutivos",
                    "detalleEjecutivo": "existenDetallesEjecutivo", "porcentaje": "participacion", "nombreCompleto": "ejecutivo"}
BANDERAS_DIRECTORIO = {"esParteDirectorio", "lista", "detalleEjecutivo"}
# Lo que se guarda de la persona en DIRECTORIO_EJECUTIVO (sirve también para buscarla al cargar).
DATOS_PERSONA = ["pais", "nacionalidad", "idTipoDocumento", "numeroDocumento", "idTipoIdFiscal", "numeroIdFiscal",
                 "direccion", "ciudad", "codigoPostal", "fechaNacimiento", "idEstadoCivil", "profesion", "referenciaAdicional"]


def _booleano(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "si", "sí", "yes", "1"):
            return True
        if s in ("false", "no", "0"):
            return False
    return None


def _item_directorio(item: dict, campos: list, posicion: int) -> dict:
    persona = item.get("datosPersona") if isinstance(item.get("datosPersona"), dict) else {}
    salida = {}
    for c in campos:
        llave = ALIAS_DIRECTORIO.get(c, c)
        v = item.get(llave) if llave in item else item.get(c)
        if c == "pais" and v in (None, ""):
            v = persona.get("pais")
        if c in BANDERAS_DIRECTORIO:
            v = _booleano(v)
        if c == "porcentaje":
            v = _numero(v)
        if c == "orden" and _entero(v) is None:
            v = posicion
        salida[c] = _vacio_a_none(v)
    salida["datosPersona"] = {k: _vacio_a_none(persona.get(k)) for k in DATOS_PERSONA}
    return salida


def formatear_directorio(datos, campos, monedas, avisos) -> list:
    if isinstance(datos, list):
        fuente = datos
    elif isinstance(datos.get("directorioEjecutivo"), list):
        fuente = datos["directorioEjecutivo"]
    elif isinstance(datos.get("ejecutivos"), list):
        fuente = datos["ejecutivos"]
    elif isinstance(datos.get("directorioEjecutivo"), dict):
        fuente = [datos["directorioEjecutivo"]]
    else:
        fuente = [datos]
    items = [item for item in fuente if isinstance(item, dict) and (item.get("ejecutivo") or item.get("nombreCompleto"))]
    return [_item_directorio(item, campos, i) for i, item in enumerate(items, 1)]


def _numero(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v.strip()):
        return float(v) if "." in v else int(v)
    return None


def _entero(v):
    n = _numero(v)
    return None if n is None else int(n)


def _fecha(v):
    return v.strip() if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()) else None


def formatear_balances(datos, campos, monedas, avisos) -> list:
    origen = datos if isinstance(datos, list) else datos.get("balances") if isinstance(datos.get("balances"), list) else []
    balances = []
    for item in origen:
        if not isinstance(item, dict):
            continue
        tipo = _entero(item.get("tipoEstadoFinanciero"))
        if tipo not in CUENTAS_BALANCE:
            continue
        cuentas_origen = item.get("cuentaBalance") if isinstance(item.get("cuentaBalance"), dict) else {}
        cuenta = {k: _numero(cuentas_origen.get(k)) for k in CUENTAS_BALANCE[tipo]}
        cuenta = {k: v for k, v in cuenta.items() if v is not None}
        if not any(v for k, v in cuenta.items() if k != "tipoCambio"):  # sin montos o todos en 0: no es un balance
            continue
        fecha = _fecha(item.get("fechaBalance")) or _fecha(cuentas_origen.get("fechaBalance"))
        id_moneda = _entero(item.get("idMoneda")) if _entero(item.get("idMoneda")) is not None else _entero(cuentas_origen.get("idMoneda"))
        tipo_cambio = _numero(item.get("tipoCambio")) if _numero(item.get("tipoCambio")) is not None else _numero(cuentas_origen.get("tipoCambio"))
        duracion = _entero(item.get("duracionPeriodo")) if _entero(item.get("duracionPeriodo")) is not None else _entero(cuentas_origen.get("duracionPeriodo"))
        id_tipo_balance = 2 if _entero(item.get("idTipoBalance")) == 2 else 1
        if tipo == 5:
            for k in ENTEROS_TURQUIA:
                if _entero(cuentas_origen.get(k)) is not None:
                    cuenta[k] = _entero(cuentas_origen.get(k))
            if fecha:
                cuenta["fechaBalance"] = fecha
                cuenta.setdefault("ano", int(fecha[:4]))
            if id_moneda is not None:
                cuenta.setdefault("idMoneda", id_moneda)
            if duracion is not None:
                cuenta.setdefault("duracionPeriodo", duracion)
            if tipo_cambio is not None:
                cuenta.setdefault("tipoCambio", tipo_cambio)
            es_c = str(cuentas_origen.get("tipoBalanceTurquia") or "").upper() == "C" or id_tipo_balance == 2
            cuenta["tipoBalanceTurquia"] = "C" if es_c else "I"
        balances.append({
            "idTipoEstadoFinanciero": tipo, "fechaBalance": fecha, "fechaEstimada": item.get("fechaEstimada") is True,
            "periodo": fecha[:4] if fecha else "",
            "duracionPeriodo": duracion, "idMoneda": id_moneda, "tipoCambio": tipo_cambio, "idTipoBalance": id_tipo_balance,
            "tipoBalanceDescripcion": "Balance Consolidado" if id_tipo_balance == 2 else "Balance General",
            "cuentaBalance": cuenta,
        })
    return balances


FORMATEADORES = {
    "legales": formatear_legales,
    "bancosProveedores": formatear_bancos_proveedores,
    "datosGenerales": formatear_datos_generales,
    "directorioEjecutivo": formatear_directorio,
    "balances": formatear_balances,
}


def formatear(seccion, datos, campos, monedas, avisos):
    if seccion in FORMATEADORES:
        return FORMATEADORES[seccion](datos if isinstance(datos, (dict, list)) else {}, campos, monedas, avisos)
    return _filtrar(datos, seccion, campos)


# ---------------------------------------------------------------- orquestación

# Idioma del documento original, sin IA: palabras frecuentes de cada idioma (maestro 4: 1 Español, 2 Inglés, 3 Portugués).
PALABRAS_IDIOMA = {
    1: "de la el los las del que por con para una como su sus fue esta empresa sociedad ventas proveedores".split(),
    2: "the of and to in is with for by was this company its are from has sales suppliers".split(),
    3: "da do dos das em para com uma não são pela pelo empresa sociedade vendas fornecedores".split(),
}


def detectar_idioma(texto: str):
    """Devuelve el Id del maestro 4 si un idioma domina claramente; None si no se puede decidir."""
    palabras = re.findall(r"[a-záéíóúãõçñ]+", texto.lower())
    if len(palabras) < 200:
        return None
    cuenta = {i: sum(1 for w in palabras if w in set(lista)) for i, lista in PALABRAS_IDIOMA.items()}
    orden = sorted(cuenta.items(), key=lambda x: x[1], reverse=True)
    (mejor, n1), (_, n2) = orden[0], orden[1]
    return mejor if n1 >= 30 and n1 >= 1.5 * n2 else None


def procesar(peticion: dict, datos_archivo: bytes) -> tuple[dict, dict]:
    """peticion = salida de validar_request. Devuelve (resultado, uso de tokens)."""
    avisos: list[str] = []
    uso = llm.Uso()
    cliente = llm.crear_cliente()

    texto = extractores.extraer_texto(datos_archivo, peticion["mimeType"])
    if texto is None:  # imagen o PDF escaneado
        texto = llm.transcribir(cliente, datos_archivo, peticion["mimeType"],
                                (CARPETA_PROMPTS / "ocr.md").read_text(encoding="utf-8"), uso)
    if not texto.strip():
        raise ErrorRequest("No se pudo extraer texto del archivo")

    listas, monedas = cargar_listas(avisos)
    secciones = [s for s in SECCIONES if s in peticion["secciones"]]

    por_seccion: dict[str, dict] = {}

    def una(seccion):
        campos = peticion["secciones"][seccion]
        uso_seccion = llm.Uso()
        try:
            campos_modelo = CAMPOS_MODELO_DIRECTORIO if seccion == "directorioEjecutivo" else campos
            crudo = llm.extraer_json(cliente, texto, cargar_prompt(seccion, listas, monedas), campos_modelo, peticion["notas"], uso_seccion)
            return seccion, formatear(seccion, crudo, campos, monedas, avisos), None
        except Exception as e:
            return seccion, None, f"{type(e).__name__}: {e}"
        finally:
            uso.absorber(uso_seccion)
            por_seccion[seccion] = uso_seccion.como_dict()

    with ThreadPoolExecutor(max_workers=len(secciones)) as pool:
        resultados = list(pool.map(una, secciones))

    salida, errores = {}, {}
    for seccion, valor, error in resultados:
        salida[seccion] = valor
        if error:
            errores[seccion] = error
    if errores:
        salida["_errores"] = errores
    salida["_idioma"] = detectar_idioma(texto)  # null = no se pudo decidir (generar_sql usa el del cliente)
    if avisos:
        salida["_avisos"] = avisos
    consumo = uso.como_dict()
    consumo["por_seccion"] = {s: por_seccion[s] for s in secciones if s in por_seccion}
    return salida, consumo


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--request", help="JSON con el body del webhook (fileKey, mimeType, secciones, prompt)")
    ap.add_argument("--archivo", help="archivo local en lugar de S3")
    ap.add_argument("--mime", help="mimeType del archivo local (por defecto se deduce de la extensión)")
    ap.add_argument("--secciones", help="JSON con las secciones y campos, si se usa --archivo")
    ap.add_argument("--notas", default="", help="notas adicionales del usuario")
    ap.add_argument("--salida", help="guardar el JSON en este archivo (UTF-8) en vez de imprimirlo")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # en Windows la consola usa cp1252 y el JSON saldría mal codificado
    sys.stderr.reconfigure(encoding="utf-8")

    try:
        if args.request:
            peticion = validar_request(json.loads(Path(args.request).read_text(encoding="utf-8")))
            datos = Path(args.archivo).read_bytes() if args.archivo else descargar_s3(peticion["fileKey"])
        elif args.archivo and args.secciones:
            mime = args.mime or mimetypes.guess_type(args.archivo)[0] or ""
            peticion = validar_request({
                "fileKey": args.archivo, "mimeType": mime, "prompt": args.notas,
                "secciones": json.loads(Path(args.secciones).read_text(encoding="utf-8")),
            })
            datos = Path(args.archivo).read_bytes()
        else:
            ap.error("usa --request, o --archivo junto con --secciones")
    except ErrorRequest as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        sys.exit(2)
    except FileNotFoundError as e:
        print(f"No existe el archivo: {e.filename}", file=sys.stderr)
        sys.exit(2)

    if llm.PROVEEDOR == "anthropic" and not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
        print("Aviso: no hay ANTHROPIC_API_KEY. Ponla en .env, o usa EXTRACCION_LLM_PROVIDER=claude-cli para probar "
              "con tu sesión de Claude Code.", file=sys.stderr)
    try:
        resultado, uso = procesar(peticion, datos)
    except llm.anthropic.AuthenticationError:
        print("Error: la API key de Anthropic falta o no es válida.", file=sys.stderr)
        sys.exit(1)
    texto = json.dumps(resultado, ensure_ascii=False, indent=2)
    if args.salida:
        Path(args.salida).write_text(texto, encoding="utf-8")
        print(f"Resultado guardado en {args.salida}", file=sys.stderr)
    else:
        print(texto)
    secciones_uso = uso.pop("por_seccion", {})
    print(f"Consumo: {json.dumps(uso)}  modelo={llm.MODELO}", file=sys.stderr)
    for seccion, u in secciones_uso.items():
        entrada = u["entrada"] + u["cache_escritura"] + u["cache_lectura"]
        print(f"  {seccion:<22} llamadas={u['llamadas']}  entrada={entrada:>6} (caché leída {u['cache_lectura']:>6})"
              f"  salida={u['salida']:>5}" + (f"  US${u['costo_usd']:.4f}" if "costo_usd" in u else ""), file=sys.stderr)


if __name__ == "__main__":
    main()
