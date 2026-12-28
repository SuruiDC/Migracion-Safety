# Migración de informes a SafetyReport

Lee informes comerciales históricos (Word, PDF, XML, Excel), extrae sus campos con Claude (Haiku 5.5) y genera,
por cada informe, un script SQL (MySQL) que lo inserta en las tablas de SafetyReport.

```
informe (.doc/.docx/.pdf/.xml)  ──►  extraer_campos.py  ──►  informe.json  ──►  generar_sql.py  ──►  informe.sql
                                     (8 llamadas a Claude                       (sin IA, no se conecta
                                      en paralelo + backend)                     a la base de datos)
```

`main.py` ejecuta las dos etapas en secuencia.

## Instalación

Necesitas Python 3.10 o superior.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Luego completa el `.env`.

### Cómo se llama a Claude: elige una opción

| `EXTRACCION_LLM_PROVIDER` | Qué necesitas | Notas |
|---|---|---|
| `claude-cli` (viene así en `.env.example`) | Tener [Claude Code](https://claude.com/claude-code) instalado y la sesión iniciada. | No necesitas API key: usa tu propia sesión y el consumo se descuenta de tu plan de Claude. No lee PDF escaneados ni imágenes. |
| `anthropic` | `ANTHROPIC_API_KEY` | Lee todo, incluidos los PDF escaneados y las imágenes (OCR). |
| `bedrock` | Credenciales de AWS y `AWS_REGION` | Igual que `anthropic`, vía Amazon Bedrock. |

Para usar tu Claude Code, comprueba antes que el comando `claude` responda en la misma terminal donde corres el
script; si nunca lo usaste, ejecútalo una vez para iniciar sesión:

```powershell
claude --version
```

### Resto de variables

| Variable | Para qué |
|---|---|
| `ANTHROPIC_API_KEY` | Clave de la API de Anthropic (solo con `anthropic`). |
| `EXTRACCION_API_URL` | URL base del backend de SafetyReport (pídela al equipo). |
| `EXTRACCION_API_TOKEN` | Token Bearer de Cognito del backend. **Vence cada ~1 hora.** Para las pruebas, genéralo iniciando sesión con un usuario de rol **Analista**. |
| `EXTRACCION_COGNITO_REFRESH_TOKEN` | Renovación automática: refresh token de la sesión del mismo usuario en el front de Safety (dura días). El script pide a Cognito un token nuevo cuando vence o si el backend responde 401; no pasa por el backend. Región y client id se leen del `EXTRACCION_API_TOKEN` (aunque esté vencido) o de `EXTRACCION_COGNITO_REGION` / `EXTRACCION_COGNITO_CLIENT_ID`. Para obtenerlo: inicia sesión en el front → F12 → Application → Local Storage → busca la clave que termina en `refreshToken`. |
| `EXTRACCION_API_ID_USUARIO`, `EXTRACCION_API_ID_ROL` | Usuario y rol con que se consulta el backend. Deben coincidir con el usuario del token: para el rol Analista, `EXTRACCION_API_ID_ROL=3`. |

El backend se usa para leer las listas maestras y buscar compañías o bancos que ya existen. Con el token vencido,
el modelo no tiene las listas e inventa IDs, por eso `main.py` comprueba el token antes de empezar.

## Uso

```powershell
# Un informe
python main.py "C:\informes\EC MEXICO - Ago26\OPEN SOUND LATAM COLOMBIA SAS.doc"

# Todos los informes de una carpeta
python main.py "C:\informes\KRELLER JUN-JUL-AGO26"

# Varios a la vez, extrayendo de nuevo aunque ya exista el .json
python main.py "C:\informes\EC MEXICO - Ago26" "C:\informes\Turquia - Ago26" --rehacer
```

Los resultados quedan en `salidas/<carpeta del informe>/<informe con extensión>.json` y `.sql` (ej.
`AGRIPEC S.A.C..doc.json`), así dos informes con el mismo nombre y distinta extensión no se pisan. Al final se muestran el costo
de cada informe y el total.

- **Deja cada informe en su carpeta original.** El nombre de la carpeta define la plantilla (maestro 39):
  `SAFETY` → Modelo Safety (1), `CREDIT EXPORT` → 2, `EC MEXICO` → 3, `KRELLER` → 4, `TURQUIA` o `TURK` → Modelo Turk (5).
  Una carpeta con otro nombre usa Modelo Safety (1) y el script lo avisa. Todos los informes se registran con el
  cliente 55 y con `IdClaseInforme` = 1.
- Si el `.json` ya existe no se vuelve a pagar la extracción: solo se regenera el `.sql`. Sirve cuando se cambia
  `generar_sql.py`.
- Se ignoran los temporales de Word (`~$...`). En Turquía, si un PDF y un XML tienen el mismo nombre, se procesa
  solo el PDF.
- Si un informe falla, los demás siguen.

## Registro en MongoDB

Si `EXTRACCION_MONGO_URI` tiene valor, `main.py` registra cada informe en MongoDB (base `migracion_safety`, colección
`informes`, configurables) con este formato:

```json
{ "_id": "3f9c2a6e-5b1d-4c47-9e0a-2d8f7c1b4a90",
  "nombre": "OPEN SOUND LATAM COLOMBIA SAS.doc",
  "ruta": "EC MEXICO - Ago26/OPEN SOUND LATAM COLOMBIA SAS.doc",
  "hash": "9b1e…",
  "estado": "procesado", "lote": 1 }
```

- `_id`: UUID generado la primera vez que se registra el informe.
- `hash`: SHA-256 del contenido del archivo. Es lo que identifica al informe: dos archivos con el mismo nombre y
  distinto contenido son dos registros, y el mismo archivo movido o renombrado sigue siendo el mismo registro.
- `ruta`: carpeta + archivo, el mismo valor que queda en `INFORME.UrlDocumento`.
- `estado`:

  | Estado | Significa | Qué pasa en la siguiente corrida |
  |---|---|---|
  | `procesando` | Empezó y no terminó (si la corrida ya acabó, se cortó: Ctrl+C, apagón). | Se procesa de nuevo. |
  | `procesado` | JSON y SQL generados con todas las secciones bien. **No** significa insertado en la BD. | Se salta. |
  | `parcial` | Alguna sección falló (sale `ERROR en <sección>` en consola y queda en `_errores` del JSON). El SQL se generó sin esa sección. | Se reintentan **solo** las secciones con error y se regenera el SQL. |
  | `error` | El informe entero falló (archivo ilegible, red, error al generar el SQL). Sale `FALLÓ: ...` en consola. | Se procesa de nuevo. |

  Para ver lo que falta de tu lote: `db.informes.find({ lote: 1, estado: { $ne: "procesado" } })`.
- `lote`: el valor de `EXTRACCION_LOTE` (1, 2 o 3) de quien lo procesó.
- Los informes que ya figuran como `procesado` se saltan en las siguientes corridas, aunque las haga otra persona.
  Con `--rehacer` se procesan de nuevo.

Sin URI, el script funciona igual y no registra nada.

## Regenerar los SQL tras actualizar el código (`regenerar_sql.py`)

Cuando cambia `generar_sql.py` (tras un `git pull`), los `.sql` que ya tenías quedan desactualizados. Para
rehacerlos a partir de tus `.json`, sin llamar a la IA y sin conectarse a la base:

```powershell
.\.venv\Scripts\python.exe regenerar_sql.py                 # todo salidas/
.\.venv\Scripts\python.exe regenerar_sql.py "salidas\CREDIT EXPORT"
```

Conserva el `@origen` de cada script (la clave que evita cargar un informe dos veces). Hazlo **antes** de
ejecutar los scripts en la base.

## Ejecutar el SQL en lote (`ejecutar_sql.py`)

Para cargar cientos de scripts. Corre cada `.sql` en su propia conexión y, si una sentencia falla, deshace
solo ese informe y sigue con el siguiente: nunca queda un informe a medias.

```powershell
.\.venv\Scripts\python.exe ejecutar_sql.py --probar          # todo salidas/: ejecuta y deshace, no guarda nada
.\.venv\Scripts\python.exe ejecutar_sql.py --limite 5        # guarda los 5 primeros (pide escribir SI)
.\.venv\Scripts\python.exe ejecutar_sql.py                   # guarda todo salidas/
.\.venv\Scripts\python.exe ejecutar_sql.py --reintentar salidas\ejecuciones\ejecucion_....csv
```

| Estado | Significa |
|---|---|
| `ok` | Guardado y la verificación del final cuadra. |
| `revisar` | Guardado, pero alguna tabla no tiene las filas esperadas: revísalo en la aplicación. |
| `ya_existia` | Ya hay un INFORME con ese `UrlDocumento`: no se ejecutó. Volver a correr todo es seguro. |
| `error` | MySQL rechazó alguna sentencia: se deshizo todo ese informe. El mensaje queda en el log. |
| `ok_prueba` / `revisar_prueba` | Lo mismo, en `--probar` (nada se guardó). |

**Búsqueda en memoria (por defecto).** Al arrancar, el ejecutor lee una sola vez las compañías, los directivos
y los informes existentes (lectura sin bloqueos, alrededor de un minuto) y le pasa a cada script los Id ya resueltos.
Así los scripts no recorren las ~730.000 compañías en cada búsqueda. Lo que se crea durante la carga (por ti o por
otra persona) lo siguen encontrando las consultas del script, pero solo entre los Id nuevos, usando la clave
primaria. La memoria se vuelve a leer cada 1.000 scripts.

```powershell
.\.venv\Scripts\python.exe ejecutar_sql.py --validar-memoria      # compara 40 búsquedas en memoria contra SQL (solo lee)
.\.venv\Scripts\python.exe ejecutar_sql.py --sin-memoria ...      # como antes: cada script recorre las tablas (lento)
```

Cada corrida deja un CSV en `salidas/ejecuciones/`. `--probar` encuentra los errores contra la base real sin
guardar nada; solo deja huecos en los AUTO_INCREMENT. Conexión en `.env`: `EXTRACCION_DB_HOST`,
`EXTRACCION_DB_PORT`, `EXTRACCION_DB_USER`, `EXTRACCION_DB_PASSWORD`, `EXTRACCION_DB_NAME`.

**Entre varias personas a la vez:**
- Si comparten la misma carpeta `salidas/`, cada una corre su parte: `--parte 1/3`, `--parte 2/3` y `--parte 3/3`.
  El reparto depende solo de la ruta del archivo, así que nunca se solapan y entre las tres cubren todo.
  Si cada persona generó sus propios scripts (su propio lote), no hace falta `--parte`.
- Nunca ejecuten el mismo script dos personas a la vez: la protección contra duplicados no alcanza a frenar dos
  ejecuciones simultáneas del mismo informe.
- Si dos informes de personas distintas crean la misma compañía, directivo o banco al mismo tiempo, los scripts
  usan candados (`GET_LOCK`): el segundo espera al primero y reutiliza lo que este creó. Si MySQL detecta que dos
  scripts se esperan mutuamente, uno falla con `error` y basta con `--reintentar`.

**Antes de la carga real:** respaldo de la base, `--probar` con todo, corregir los `error`, y revisar en la
aplicación unos cuantos informes de una carga de prueba (`--limite 5`).

## Ejecutar un SQL suelto en DBeaver

1. Abre el `.sql` en **una pestaña nueva**: las variables `@` quedan vivas en la sesión y se mezclarían con las
   de otro script.
2. Ejecútalo como script con **Alt+X**, no con Ctrl+Enter, que da error 1064.
3. Configura la ejecución con errores en **"Stop + rollback"**.
4. La última consulta compara lo esperado con lo insertado: todas las filas deben decir `OK`.

Cada script es una transacción. Además no se puede ejecutar dos veces: si `INFORME.UrlDocumento` ya tiene ese
informe, falla con "Result consisted of more than one row" y no inserta nada. Si el script falla a la mitad,
ejecuta `ROLLBACK;` y cierra la pestaña: así se sueltan los candados (`GET_LOCK`) que tomó y no hace esperar a
los demás.

Las líneas `-- AVISO:` al inicio del script señalan valores que quedaron en NULL o se recortaron. Revísalas.

## Archivos

| Archivo | Qué hace |
|---|---|
| `main.py` | Punto de entrada: extrae y genera el SQL de uno o varios informes. |
| `extraer_campos.py` | Etapa A: texto del informe → JSON. También se puede usar solo (`--archivo` + `--secciones`). |
| `generar_sql.py` | Etapa B: JSON → script SQL. También se puede usar solo (`--json`, `--origen`, `--salida`). |
| `extractores.py` | Saca el texto de Word, PDF, XML, Excel y HTML. |
| `ejecutar_sql.py` | Ejecuta en MySQL los `.sql` de `salidas/` en lote, con log y reintento de fallidos. |
| `regenerar_sql.py` | Rehace los `.sql` de `salidas/` desde los `.json` con el generador actual (sin IA ni base). |
| `memoria.py` | Lo usa `ejecutar_sql.py`: lee una vez las compañías, directivos e informes existentes y resuelve los Id en memoria. |
| `registro.py` | Registro de informes procesados en MongoDB. |
| `llm.py` | Llamadas a Claude (Anthropic, Bedrock o Claude Code local). |
| `prompts/*.md` | Un prompt por sección del informe. Se editan directamente. |
| `secciones.json` | Campos que se piden en cada sección. |
| `datos/maestros.json` | Copia de las listas maestras del backend, usada por `generar_sql.py` para validar IDs. |
| `docs/` | Costos (`costos.md`), mapeo campo ↔ columna (`mapeo_campos_ddl.md`) y diagrama del flujo (`.drawio`). |

## Costo

Con la API de Anthropic, unos US$0,007–0,03 por informe según su largo, procesándolos en secuencia para aprovechar la
caché. Con `claude-cli` no hay cobro aparte (se descuenta de tu plan de Claude) y el monto que muestra `main.py` es el
equivalente que informa Claude Code, algo mayor. Cada `.json` guarda el consumo del informe en `_consumo`.

Medición, desglose y mejoras posibles: [docs/costos.md](docs/costos.md).

## Pendiente de definir

Estos valores están marcados `POR CONFIRMAR` en `generar_sql.py`:

- Los `IdTipoOperacion` de exportación (1) e importación (2).
- `IdTipoEstadoFinanciero` (maestro 50): un periodo de menos de 12 meses va como Situacional (2); el resto, Cerrado (1).
  Los nombres de las columnas están cruzados con los de los maestros: `IdTipoBalance` lleva el maestro 51 "ESTADO FINANCIERO"
  (1 Desagregado, 2 Totalizado, 3 Banco, 4 Seguro, 5 Turquía).
- Ratios de balance (liquidez, endeudamiento, etc.): quedan en NULL hasta tener las fórmulas.
