# Costo de la extracción

Medido el 17/12/2026 con 3 informes reales, corridos en secuencia con `main.py` (proveedor `claude-cli`, modelo Haiku 5.5).
Precios de Claude Haiku 5.5 consultados ese día en la [página oficial de precios](https://platform.claude.com/docs/en/about-claude/pricing).

## Resumen

| | Informe corto | Informe largo |
|---|---|---|
| `claude-cli` (medido) | US$0,011 – 0,035 | US$0,048 |
| API de Anthropic, con caché (estimado) | US$0,007 – 0,009 | US$0,030 |
| API + Batch API (estimado) | US$0,003 – 0,004 | US$0,015 |

Para los ~15.000 informes, con la API: **entre US$100 y US$450** según cuántos sean largos. Con Batch API, la mitad.
Son estimaciones hechas con solo 3 informes. Cada informe guarda su consumo real en el campo `_consumo` de su `.json`,
así que el número fino se puede calcular con las primeras corridas.

## Medición

| Informe | Largo | Llamadas | Tokens de salida | `claude-cli` | API frío | API con caché | API batch + caché |
|---|---|---|---|---|---|---|---|
| OPEN SOUND LATAM COLOMBIA SAS (1°, caché vacía) | ~2.000 tokens | 8 | 9.415 | US$0,0348 | US$0,0204 | US$0,0086 | US$0,0043 |
| CARNIVAL CORPORATION | ~5.000 tokens | 9 | 38.569 | US$0,0483 | US$0,0432 | US$0,0297 | US$0,0148 |
| ATENCIO MARTINEZ EDWIN ALEXANDER (sin balances) | ~1.500 tokens | 8 | 8.411 | US$0,0110 | US$0,0186 | US$0,0068 | US$0,0034 |

- **API frío:** sin caché (primer informe de una corrida o después de una pausa de más de 5 minutos).
- **API con caché:** del segundo informe en adelante.
- **Llamadas:** son 8, una por sección. CARNIVAL hizo una más: la respuesta de bancosProveedores no era JSON válido y se
  repitió, generando de nuevo toda la salida. Esa sección sola costó US$0,018 de los US$0,048.

## A dónde se va el dinero

Por cada informe se hacen 8 llamadas. Cada una lleva:

| Parte | Tokens por informe | Cómo se cobra (API) |
|---|---|---|
| Prompts de sistema (instrucciones + listas maestras) | ~102.000 | Primer informe: escritura de caché (US$0,125/M). Siguientes: lectura de caché (US$0,01/M). |
| Documento (se envía en las 8 llamadas) | 15.000 – 90.000 | Precio normal (US$0,10/M). |
| Respuesta del modelo | 8.000 – 40.000 | US$0,50/M: **la parte más cara, 55-65% del total con caché.** |

- **Prompts:** son largos, pero no son el problema. Son idénticos en todos los informes, así que desde el segundo informe
  se cobran al 10%. Recortar 10.000 tokens de prompt ahorraría ~US$0,0001 por informe.
- **Respuesta:** pesa sobre todo por los campos narrativos que se piden traducidos completos al español (antecedentes,
  comentarios de operaciones, referencias, litigios…). En los informes largos, ramoOperaciones y bancosProveedores son
  las secciones que más generan.
- **`claude-cli` cuesta más que la API** en el mismo informe: también guarda el documento en caché y no aplica el
  ajuste de effort. Sirve para probar; la migración real conviene hacerla con la API.

## Para que la caché funcione

- **Procesar los informes uno tras otro**, como hace `main.py`: la caché dura 5 minutos y se renueva con cada uso.
  Si pasan más de 5 minutos entre informes, el siguiente vuelve a pagar la escritura (~US$0,013 extra).
- **No modificar los prompts ni las listas maestras en medio de una corrida:** cualquier cambio invalida la caché.
- **Ojo con los informes muy largos:** Haiku 5.5 cobra 5 veces más si una llamada pasa de 100.000 tokens. La sección
  legales ya ocupa ~27.000, así que ocurriría con documentos de más de ~70.000 tokens (unas 150 páginas). No se vio en
  las pruebas.

## Mejoras posibles (pendientes de decidir)

| Mejora | Ahorro esperado | Riesgo |
|---|---|---|
| **Batch API** (envío por lotes, resultados en hasta 24 h) | 50% de todo | Cambia la forma de ejecutar; dentro de un lote la caché no está garantizada. |
| Cargar las listas maestras una sola vez por corrida | Evita perder la caché si el backend cambia el orden | Ninguno. |
| Pedir la respuesta en JSON compacto (sin sangría) | Parte de los tokens de salida; hay que medirlo | Bajo. |
| Evitar reintentos por JSON inválido (como el de CARNIVAL) | Lo que cuesta cada reintento | Bajo. |
| Quitar la lista de monedas duplicada en 3 prompts | Casi nada (~3.400 tokens que ya van en caché) | Ninguno. |
| Bajar effort, apagar el razonamiento o acortar las traducciones | Parte de la salida | Puede bajar la calidad: requiere un conjunto de prueba. |
