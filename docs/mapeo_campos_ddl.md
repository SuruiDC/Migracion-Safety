# Cruce: campos extraídos ↔ tablas INFORME_*

Base: DDL de `DDL INFORMES/` (maximilian_preprod) y la salida real del extractor (`secciones.json` + formateadores de `extraer_campos.py`).

Leyenda: ✅ directo · 🔁 necesita conversión · ⚠️ por confirmar · ❌ no tiene columna · ➕ columna sin dato extraído

## INFORME (cabecera, 1 fila por informe)

### identificacion
| Campo extraído | Columna | Estado |
|---|---|---|
| tipoPersona (int, lista 1) | IdTipoPersona | ✅ |
| nombreEmpresa | Nombre | ✅ |
| — | IdCompania | 🔁 buscar/crear la compañía investigada en COMPANIA (ver abajo) |
| nombreComercial | NombreComercial | ✅ |
| pais (texto, "Costa Rica") | IdPais (int) | 🔁 necesita tabla/lista de países |
| tipoIdentificacionFiscal (texto, "CJ") | TaxIdType (int) | 🔁 mapear a lista 25 (TIPO_DOCUMENTO) |
| numeroIdentificacionFiscal | TaxNum varchar(100) | ✅ |
| direccionPrincipal | Direccion | ✅ |
| ciudadEstadoProvincia | Ubigeo varchar(150) | ⚠️ ¿Ubigeo guarda texto o un código? |
| numeroTelefono / numeroFax / correoElectronico | Telefono / Fax / Email | ✅ |
| paginaWeb | PaginaWeb varchar(512) | ✅ |
| estadoActual (int, lista 7) | IdEstadoManual | ⚠️ confirmar que es la misma lista |
| observacionesIdentificacion | ObservacionesIdentificacion | ✅ (antes se pedía como `datosAdicionales`, sin definición en el prompt) |
| codigoPostal | CodigoPostal (también en COMPANIA nueva; en Kreller, Credit Export y Turquía, además, delante de la ciudad en Ubigeo) | ✅ |
| idCalificacion (int, lista 83) | IdClasificacion | ✅ |
| idRecordPagos (int, lista 84) | IdExperienciaPago | ✅ |
| numeroReferencia ("Reference", "TRACKING No.") | PEDIDO.Codigo (lo que la aplicación muestra como REFERENCE; sin referencia, MIG-…) y PEDIDO.NumReferencia varchar(32) | ✅ "INF." es el IdInforme de la base: no se extrae |
| tipoReporte / analista / traductor (Turquía) | — | ⚠️ quedan en el JSON; falta definir tabla (¿ASIGNACION?) |
| fechaInforme (AAAA-MM-DD) | Turquía, EC México y Kreller: PEDIDO.FchCre (la que imprime el SP) e INFORME.FchCre · Turquía y Kreller, además, PEDIDO.FchDesde/FchHasta · sin fecha en el documento: la del último guardado según los metadatos del archivo | ✅ en los demás modelos no se usa |

### legales
| Campo extraído | Columna | Estado |
|---|---|---|
| antecedentes / aspectosLegales | Antecedentes / AspectosLegales | ✅ |
| comentariosEmpresasRelacionadas | ComentariosAspectoLegal? | ⚠️ no hay columna obvia |
| capitalInicial | CapitalInicial | ✅ |
| capitalDesembolsado | CapitalPagado | ✅ |
| patrimonioNeto | PatrimonioNeto | ✅ |
| valorAcciones | ValorAcciones | ✅ |
| monedaCapitalInicial / Desembolsado / PatrimonioNeto / ValorAcciones | IdMoneda* (4 columnas) | ➕ el prompt los define pero secciones.json no los pide: hoy se pierden |
| comentarioCapitalInicial / comentarioPatrimonioNeto | ComentarioCapitalInicial / ComentarioPatrimonioNeto | ➕ igual: definidos, no pedidos |
| fechaConstitucion | FechaConstitucion varchar | ✅ |
| ciudadRegistro | CiudadRegistro | ✅ |
| notaria / notario / registro | IdNotaria / IdNotario / IdRegistro (varchar pese al nombre) | ✅ |
| condiciones ("Duración") | IdPlazo varchar(50) | ⚠️ probable; ojo con el largo 50 |
| obligacionBolsa ("No") | CotizaBolsa tinyint | 🔁 Sí/No → 1/0 |
| tipoAcciones | TipoAcciones | ✅ |
| tipoCambio | TipoCambio decimal(18,6) | ✅ |
| monedaTipoCambio | IdTipoCambio | ⚠️ probable |
| operacionesCambioDivisas | — | ❌ duplica monedaTipoCambio |
| tipoEmpresa (int, lista 44) | IdTipoEmpresa | ✅ |
| ultimaAmpliacion | FechaUltimoIncremento | ✅ |
| tipoIncremento (texto en inglés del maestro 5) | IdTipoIncremento | 🔁 |
| domicilioFiscal | INFORME_CAMPOS_EXTRA.DomicilioFiscal | ✅ |
| companiasRelacionadas | INFORME_COMPANIA_RELACIONADA | ver abajo |

### ramoOperaciones
| Campo extraído | Columna | Estado |
|---|---|---|
| actividad | Actividad varchar(255) | ⚠️ el modelo devuelve párrafos: riesgo de exceder 255 |
| actividadPrincipal | ActividadPrincipal | ✅ |
| categoriaCiiu {codigo, descripcion} | IdIsicCategoria (int) | 🔁 codigo → Id del maestro ISIC (TABLA_MAESTRA) |
| claseCiiu {codigo, descripcion} | IdIsicClase (int) | 🔁 igual |
| sector (int, lista 47) | IdSector | ✅ |
| comentariosOperaciones | ComentariosOperaciones | ✅ |
| ventasContadoPorcentaje / Detalle | VentasContado / VentasContadoText | ✅ |
| ventasCreditoPorcentaje | VentasCredito | ✅ |
| ventasCreditoDetalle {creditoDetalle, creditoTiempo:"30 días"} | VentasCreditoText + IdVentasCreditoTiempo | 🔁 creditoTiempo es texto: mapear a lista 59 |
| ventasCreditoSeleccion | — | ❌ sin definición en el prompt |
| ventasExtranjeroPorcentaje / Detalle | VentasInternacionales / VentasInternacionalesText | ✅ |
| territorioVentasDetalle | TerritorioVentasText | ✅ |
| comprasNacionalesPorcentaje / Detalle(s) | ComprasNacionales decimal(5,2) / ComprasNacionalesText | ✅ (Detalle y Detalles duplicados) |
| comprasExtranjeroPorcentaje / Detalle(s) | ComprasInternacionales / ComprasInternacionalesText | ✅ (ídem) |
| numeroEmpleados / Detalle | NumeroEmpleados / NumeroEmpleadosText | ✅ |
| locales[] {tipoLocal (lista 49), direccion, comentario} | INFORME_LOCAL (una fila por local): TipoLocal = Id del maestro 49, Comentario = dirección \| comentario | ✅ INFORME_LOCAL no tiene columna de dirección |
| imagen / imagenTipo / imageUrl | INFORME_LOCAL_IMAGEN | ❌ no aplica a la migración (no se extraen imágenes) |
| exportaciones / importaciones | INFORME_EXPORTACION_IMPORTACION | ver abajo |
| clientes / competidores | Clientes / Competidores | ✅ |
| comprasContado{Nacionales,Internacionales}{Porcentaje,Detalle} | ComprasContado{Nacionales,Internacionales}(+Text) | ✅ |
| comprasCredito{Nacionales,Internacionales}Porcentaje / Detalle {creditoDetalle, creditoTiempo} | ComprasCredito…(+Text) + IdComprasCredito…Tiempo (maestro 59) | ✅ |
| codigoNace | CodigoNace varchar(10) | ✅ lo imprimen Credit Export y EC México |
| ventasNacionalesPorcentaje / ventasNacionalesDetalle | VentasNacionales(+Text) | ✅ |
| horasOficina | INFORME_CAMPOS_EXTRA.HorasOficina | ✅ |

### informacionFinanciera
| contenido → ContenidoInformacionFinanciera ✅ · comentariosFinancieros → ComentarioInformacionFinanciera ✅ · activosFijos → ActivosFijos ✅ · seguros → Seguros ✅ · contacto → INFORME_CAMPOS_EXTRA.ContactoInformacion ✅ |
|---|

### bancosProveedores (parte de cabecera)
| comentariosProveedores → ComentarioProveedor ✅ · referenciasBancos → ReferenciaBanco ✅ · litigios → Litigios ✅ · riesgoPrincipal → RiesgoPrincipal ✅ · superintendencia → Superintendecia ✅ (la columna tiene el typo) |
|---|

### datosGenerales
| informacionGeneral → InformacionGeneral ✅ · opinionCredito → OpinionCredito ✅ · lineaCreditoRecomendada/Maxima + moneda → INFORME_CAMPOS_EXTRA.MontoLinea…/IdMonedaLinea… ✅ · terminos → INFORME_CAMPOS_EXTRA.Terminos ✅ |
|---|

### Columnas obligatorias que no vienen del informe
| Columna | Qué poner |
|---|---|
| IdPedido NOT NULL | crear un PEDIDO por informe (ver abajo) |
| UsuCre / FchCre NOT NULL | usuario de migración / fecha de carga |
| FlgTieneInformacion NOT NULL | ⚠️ definir |
| IdEstadoInforme (default 3), IdRol, IdIdioma, IdFormatoFecha | ⚠️ definir valores para históricos |
| MigracionAprobado | ya existe con índice: usarla para marcar lo migrado |
| UrlDocumento varchar(500) | key de S3 del archivo original → sirve de llave de idempotencia |

## Tablas hijas

### INFORME_PROVEEDOR ← bancosProveedores.proveedores[]
| Campo | Columna | Estado |
|---|---|---|
| tipoProveedor | IdTipoProveedor NOT NULL | 🔁 si viene null hay que poner un valor por defecto |
| nombre | — (solo IdCompania) | ⚠️ crítico: sin coincidencia hay que crear la COMPANIA |
| idCompania | IdCompania | ✅ |
| pais (texto) | IdPais | 🔁 lista de países |
| tipoPersona | — | va a COMPANIA, no aquí |
| idTipoDocumento / numeroIdentificacion | IdTipoDocumento / NumeroDocumento | ✅ |
| operacionesCambioMoneda | IdMoneda | ✅ |
| limiteCredito | IdLimiteCredito | ✅ |
| idTiempoCredito / idCalificacion | IdTiempoCredito / IdCalificacion | ✅ |
| cantidadLineaCredito / promedioMensual / tipoCambio | CantidadLineaCredito / PromedioMensual / TipoCambio | ✅ |
| productos / comentarios | Productos / Comentarios | ✅ |
| nombreContacto / telefono | NombreContacto / Telefono varchar(255) | ✅ |
| comienzoNegociaciones | ComienzoNegociaciones varchar(255) | ✅ |
| referenciaComercial (bool) | EsTieneReferenciaComercial tinyint | 🔁 bool → 1/0 |

### INFORME_BANCO ← bancosProveedores.bancos[]
| nombre + pais → IdBanco NOT NULL ✅ se busca en BANCO de la base de carga (sin puntuación ni espacios) y, si no existe, se crea (ver abajo); ya no se usa el idBanco del backend, que puede ser de otra base · numeroCuenta → NumeroCuenta ✅ · sectoristaJefeCuenta → Sectorista ✅ · numerosTelefono ⚠️ solo se guarda al crear el BANCO; si ya existe, el informe muestra BANCO.Telefono · `sector` (en secciones.json) ❌ sin columna |
|---|

### INFORME_COMPANIA_RELACIONADA ← legales.companiasRelacionadas
| existentes[].idCompania → IdCompania ✅ · nuevas[] ⚠️ crear primero en COMPANIA (ver abajo) |
|---|

### INFORME_EXPORTACION_IMPORTACION ← ramoOperaciones.exportaciones[] / importaciones[]
| Campo | Columna | Estado |
|---|---|---|
| (lista de origen) | IdTipoOperacion NOT NULL | 🔁 export/import → Id (1 exportación, 2 importación) |
| año | Anio | ✅ (la llave lleva ñ) |
| mes (uno solo) | MesInicio / MesFin | ⚠️ el modelo da un mes; la tabla un rango |
| operacionesDeCambio | IdMoneda NOT NULL | 🔁 si viene null falla el insert |
| monto / paises / productos | Monto / Paises / Productos | ✅ |
| operaciones | NumOperaciones | ✅ |

### INFORME_DIRECTORIO_EJECUTIVO ← directorioEjecutivo[]
| Campo | Columna | Estado |
|---|---|---|
| ejecutivo / nombreCompleto / pais / tipoPersona | IdDirectorioEjecutivo = DIRECTORIO_EJECUTIVO.IdDirectorioEjecutivo | 🔁 buscar/crear en DIRECTORIO_EJECUTIVO |
| cargo / vinculadoDesde / companiaAnterior | Cargo / VinculadoDesde / CompaniaAnterior varchar(255) | ✅ |
| porcentaje | Participacion decimal(18,8) | ✅ |
| orden | Orden | ✅ |
| esParteDirectorio | EsParticipanteDirectiva | 🔁 bool → 1/0 |
| lista (bool) | ApareceImpresoLista tinyint | 🔁 bool → 1/0 |
| detalleEjecutivo (bool) | ImprimeDatosEjecutivos tinyint | 🔁 bool → 1/0 |
| datosPersona {pais, nacionalidad, idTipoDocumento (lista 54), numeroDocumento, idTipoIdFiscal (lista 25), numeroIdFiscal, direccion, ciudad, codigoPostal, fechaNacimiento, idEstadoCivil (lista 55), profesion (lista 56), referenciaAdicional} | DIRECTORIO_EJECUTIVO | IdPais, IdNacionalidad, IdTipoDocumento, NumeroDocumento, TaxIdType, TaxNum, Direccion, Ubigeo, CodigoPostal, FechaNacimiento, IdEstadoCivil, IdProfesion, Referencias, Cargos |

### Balances (INFORME_BALANCE + 5 subtablas)
Activo (sección `balances` en secciones.json). Por cada periodo: INFORME_BALANCE (Fecha NOT NULL ← fechaBalance, IdMoneda, TipoCambio,
IdTipoBalance, IdTipoEstadoFinanciero) y la subtabla según tipo: 1 → DESAGREGADO, 2 → TOTALIZADO, 3 → BANCO, 4 → SEGURO, 5 → TURQUIA.
Los nombres de cuentas coinciden 1:1 con las columnas.
- Fecha: el prompt completa fechas parciales ("01/25" → 2025-01-01, "2024" → 2024-12-31) y, si el periodo no tiene fecha, usa el 31/12 del
  año anterior a la emisión del informe con `fechaEstimada: true` (queda comentado en el SQL). Sin fecha ni emisión, el periodo se salta.
- **Nombres cruzados:** `IdTipoBalance` guarda el maestro 51 "ESTADO FINANCIERO" (1 Desagregado … 5 Turquía; es también el que elige la subtabla) e `IdTipoEstadoFinanciero` guarda el maestro 50 "TIPO_BALANCE" (1 Cerrado, 2 Situacional, 3 Resultados). Confirmado el lado de `IdTipoBalance`; el de `IdTipoEstadoFinanciero` se deduce del cruce.
- IdTipoEstadoFinanciero (maestro 50): menos de 12 meses → 2 Situacional; si no, 1 Cerrado. POR CONFIRMAR.
- Ratios (IndiceLiquidez, CapitalTrabajo, RatioEndeudamiento, RatioRentabilidad): quedan NULL hasta tener las fórmulas.
- Informes sin estados financieros → `balances: []`; periodos sin montos o en 0 se descartan.

### Tablas que no se alimentan de la extracción
INFORME_PEDIDO, INFORME_ENVIO, INFORME_OBSERVACION (flujo de la app). INFORME_ARCHIVO puede guardar el .doc/.docx original (IdTipoArchivo NOT NULL). INFORME_CAMPOS_EXTRA sí se llena: línea recomendada/máxima, Terminos, DomicilioFiscal, ContactoInformacion y HorasOficina.

## Tablas que se crean o buscan antes del informe

### COMPANIA (empresa investigada, proveedores nuevos, compañías relacionadas nuevas)
| Columna | Investigada (identificacion) | Proveedor nuevo | Relacionada nueva |
|---|---|---|---|
| NombreCompleto varchar(255) | nombreEmpresa | nombre | empresa |
| NombreComercial | nombreComercial | — | — |
| IdTipoPersona | tipoPersona | tipoPersona | tipoPersona |
| IdTipoDocumento | tipoIdentificacionFiscal → lista 25 🔁 | idTipoDocumento | IdTipoDocumento |
| NumeroDocumento varchar(255) | numeroIdentificacionFiscal | numeroIdentificacion | idFiscal |
| IdPais | pais → maestro de países 🔁 | pais 🔁 | pais 🔁 |
| Telefono varchar(128) | numeroTelefono ⚠️ varios teléfonos pueden pasar de 128 | telefono | telefono |
| Direccion varchar(255) | direccionPrincipal ⚠️ en INFORME es text, aquí 255 | — | — |
| CiudadProvinciaEstado | ciudadEstadoProvincia | — | — |
| CodigoPostal | ➕ no se extrae | — | — |
| ExisteInformacion | 1 al cargar el informe | ⚠️ ¿0? | ⚠️ ¿0? |

Búsqueda: `SP_Compania_ObtenerCoincidencias` compara `NombreCompleto` exacto (la collation ignora mayúsculas y tildes, no la puntuación: "CAPRIS SA" ≠ "CAPRIS S.A."). COMPANIA no tiene índice en NombreCompleto ni en NumeroDocumento (≈709K filas).
Propuesta para la carga: 1) buscar por NumeroDocumento (+ IdPais) si hay id fiscal; 2) si no, por nombre normalizado; 3) si no, crear. En orden, un informe tras otro, para no duplicar.

### BANCO (bancos sin coincidencia)
Nombre NOT NULL ← nombre · IdPais ← pais 🔁 · Telefono varchar(128) ← numerosTelefono (aquí sí tiene columna, pero a nivel banco, no por informe) · UsuCre/FchCre NOT NULL.

### PEDIDO (uno por informe histórico; los AUTO_INCREMENT de PEDIDO 147432 e INFORME 147435 sugieren que ya es 1 a 1)
| Columna | Valor |
|---|---|
| Codigo varchar(50) NOT NULL | ⚠️ formato del código (¿lo genera un SP?) |
| IdCliente NOT NULL | ✅ siempre 55 (cliente de la migración); NombreCliente se toma de la tabla CLIENTE |
| NombreCliente | nombre del cliente |
| Investigado | nombreEmpresa |
| NumeroDocumento | numeroIdentificacionFiscal |
| IdPlantilla NOT NULL | ✅ según la carpeta (maestro 39): Safety 1, Credit Export 2, EC Mexico 3, Kreller 4, Turk 5 |
| IdIdioma NOT NULL | ⚠️ idioma del informe |
| IdClaseInforme NOT NULL | ✅ siempre 1 |
| IdEstado NOT NULL | ⚠️ estado "terminado/entregado" |
| NumReferencia varchar(32) | ✅ numeroReferencia |
| FchDesde / FchHasta | ✅ Kreller y Turquía: fechaInforme; los demás, NULL |
| FchCre | ✅ Turquía, EC México y Kreller: fechaInforme; los demás, fecha de carga |
| EsComplemento | 0 |
| UsuCre / FchCre NOT NULL | usuario de migración |

Además INFORME_PEDIDO (IdPedido, IdInforme, IdIdioma, IdEstado NOT NULL) probablemente hace falta para que el informe aparezca en la app.

### Directorio → DIRECTORIO_EJECUTIVO
IdDirectorioEjecutivo apunta a DIRECTORIO_EJECUTIVO (DDL de maximilian_staging, AUTO_INCREMENT ≈262K). La consulta del 16/12 contra COMPANIA no probaba nada: COMPANIA llega a ≈709K, así que todo Id del directorio existe también ahí. Cada persona se busca por documento o ID fiscal, luego por nombre + país, y si no existe se crea; se reutiliza entre informes.

## Reglas para el generador de SQL
- Cortar o rechazar textos que excedan varchar(255) / (50) / (100) / (150) y dejar aviso.
- Convertir bool → 1/0 y "Sí"/"No" → 1/0.
- Validar todo Id contra su lista antes de insertar.
- Países e ISIC salen de TABLA_MAESTRA (exportar una vez junto con las otras listas).
