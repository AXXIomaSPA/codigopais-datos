# codigopais-datos

**Cocina de datos de [Código País](https://codigopais.cl).** Aquí se descargan, verifican y procesan los datos públicos que usa la sección *¿En qué se gasta la plata?*. El método es abierto: cualquiera puede revisar cómo se calcula cada cifra.

## Qué hay

| Carpeta | Contenido |
|---|---|
| `cocina/` | Scripts que descargan y procesan cada fuente (solo biblioteca estándar de Python). |
| `salida/gasto/` | Resultados en JSON que lee el sitio: `resumen.json`, `ministerios.json`, `programas/<partida>.json` y `control.json` (resultado de los controles de calidad). |
| `.github/workflows/` | Automatización diaria (GitHub Actions). |

## Fuentes

| Dato | Fuente | Licencia |
|---|---|---|
| Ley de Presupuestos y ejecución del Gobierno Central | Dirección de Presupuestos (DIPRES), en [datos.gob.cl](https://datos.gob.cl/organization/direccion_de_presupuestos) | CC0 1.0 |
| IPC (para comparar en pesos de hoy) | Instituto Nacional de Estadísticas (INE) | Datos públicos |

Desde fines de noviembre de 2026, datos.gob.cl pide una verificación antibots en las descargas directas de archivos. La cocina del presupuesto no la salta: lee el mismo recurso desde la API de datos del portal (`/datastore/dump/<id>`). Si un mes pasado no está en la API, ese mes queda en blanco en la serie mensual.

Además: compras con factura de los municipios (Presupuesto Abierto), población por comuna (Censo 2024, INE) y órdenes de compra de los municipios (ChileCompra, ver más abajo).

## Reglas de cálculo

- Los archivos de origen vienen en **miles de pesos**; aquí se publican en **pesos**.
- **Gasto** = personal (21), bienes y servicios (22), prestaciones de seguridad social (23), transferencias corrientes (24), íntegros (25), otros gastos corrientes (26), activos no financieros (29), iniciativas de inversión (31), transferencias de capital (33) e **intereses de la deuda** (34, ítems 03 a 06).
- **No es gasto**, y se informa aparte como *operaciones financieras*: adquisición de activos financieros (30), préstamos (32), amortización de la deuda (34.01 y 34.02) y deuda flotante (34.07, pago de obligaciones de años anteriores). Mezclarlas con el gasto infla la cifra. Por ejemplo, en 2026 el Tesoro invirtió $5 billones en activos financieros con un presupuesto de $0,3 billones.
- El aporte fiscal (27 y 28) es un traspaso del Tesoro a los ministerios y no se suma. El 35, saldo final de caja, tampoco es gasto.
- El **total del país** se toma del archivo nacional consolidado. Nunca se suman las partidas: el Tesoro Público traspasa el "aporte fiscal" a los ministerios y se contaría dos veces.
- Por **ministerio** se usa el archivo de partida, ya consolidado dentro de cada ministerio. Para el Tesoro Público se excluyen los subtítulos 27 y 28 (aporte fiscal).
- Cada ministerio incluye lo que transfiere a otros organismos. Por eso la suma de ministerios supera en torno a 3 % el total del país.
- El detalle por **programa** es bruto: incluye transferencias entre servicios del mismo ministerio.
- El archivo de la ley por programa trae subtotales por subtítulo y además el desglose por ítem. Se usa solo el nivel más agregado, para no sumar dos veces. Sus códigos vienen sin cero inicial ("2" en vez de "02") y se normalizan.
- Las comparaciones con el año anterior usan el mismo mes y se expresan en pesos de hoy, con la variación oficial del IPC en 12 meses.
- Si la variación real de un ministerio supera ±40 %, se marca como *no comparable* (`comparable: false`) y requiere revisión editorial antes de mostrarse: suele deberse a servicios nuevos, traspasados o fusionados. Por ejemplo, el Ministerio de Seguridad Pública se creó en 2025.

## Controles de calidad

Antes de publicar, la cocina verifica que:

- el total sea plausible;
- la ejecución no supere el presupuesto;
- la suma de ministerios esté entre 1,00 y 1,08 veces el total consolidado;
- la serie mensual cuadre;
- ningún ministerio supere el 120 % de ejecución, sin contar los íntegros al Fisco (subtítulo 25). Cuando un ministerio recibe más ingresos de los previstos, los traspasa enteros al Tesoro y su ejecución pasa del 100 % sin que gaste más; en ese caso se publica con un aviso que explica el traspaso;
- haya al menos 20 ministerios y 300 programas;
- al menos el 90 % de los programas con presupuesto tenga ejecución (los códigos de ley y ejecución coinciden);
- los programas de cada ministerio sumen entre 0,98 y 3,5 veces su total. Salud ronda 2,5, porque FONASA transfiere a los Servicios de Salud.

**Si un control falla, no se publica nada** y se mantiene el último dato bueno. El resultado de cada control queda en `salida/gasto/control.json`.

## Municipios

`cocina/municipios.py` procesa el **Monitor de Gasto Municipal** de Presupuesto Abierto: las facturas electrónicas (documentos tributarios aceptados por el SII) emitidas al RUT de cada municipalidad, de 2017 a la fecha. Corre cada lunes.

- **Son compras con factura, no el gasto total del municipio.** No incluyen sueldos, transferencias ni compras de corporaciones municipales con RUT propio.
- **Monto por habitante** = compras del último año completo / población censada 2024 (INE). La población por comuna la calcula `cocina/censo_poblacion.py` desde los microdatos del INE, una sola vez. Controles: el total cuadra exacto con 18.480.432 y cada región con su cifra oficial.
- **Pesos de hoy:** cada año se lleva a pesos del último año completo con el IPC promedio del año (INE).
- **Comparación justa:** cada comuna se compara con la **mediana** de las comunas de su tramo de población (menos de 10 mil, 10–30 mil, 30–100 mil, 100–250 mil y más de 250 mil), no con el promedio nacional.
- **Rubros:** actividad económica de los proveedores, según el SII.
- **Años incompletos en la fuente:** un año con monto ≤ 0 (más notas de crédito que facturas) o con menos de un cuarto de las facturas de un año normal de esa comuna se marca `"incompleto": true`, no se ajusta por IPC y no se usa para comparar. Ejemplos: Guaitecas 2018 (monto negativo), Arica e Illapel 2019 (1 factura).
- **Controles:** al menos 340 comunas con datos en el año base; todas con población; los rubros suman el total de cada comuna (±0,5 %); el total anual es plausible frente al año anterior; no hay montos negativos en el año base; menos del 5 % de los años son incompletos; los deflactores del IPC están disponibles.

## Licencia

Código: MIT. Datos procesados en `salida/`: CC BY 4.0, citando a Código País y a la fuente original.

## Voz vecinal (método)

La carpeta `metodo/voz-vecinal/` publica las reglas de la sección Voz vecinal de Código País: temas, preguntas cerradas y la tabla que une cada tema ciudadano con el gasto público, con su prueba sobre un mes real de compras municipales. Ver `metodo/voz-vecinal/README.md`.

## Compras públicas de los municipios (ChileCompra)

`cocina/chilecompra.py` procesa las **órdenes de compra** que publica la Dirección ChileCompra como datos abiertos (`transparenciachc.blob.core.windows.net/oc-da/AAAA-M.zip`, sin clave). Corre cada martes, rehace los dos meses más recientes y publica los **últimos 12 meses completos** en `salida/compras/`: `indice.json` (una fila por comuna), `comunas/<código>.json` (ficha), `resumen.json` y `control.json`.

- **Son órdenes de compra: compromisos, no pagos.** Un contrato de varios años puede emitirse en una sola orden. Por eso se publican 12 meses y no un mes suelto.
- **Monto neto, sin IVA, sumando cada ítem.** No se usa el total del encabezado de la orden, que a veces viene mal digitado. Ejemplo de septiembre de 2026: un seguro de $472.739 con un encabezado de $23.000 millones.
- **Moneda extranjera (UF, dólares, euros, UTM):** se convierte con la mediana del tipo de cambio de todas las órdenes del mes en esa moneda, no con la de cada orden. Septiembre de 2026: UF $40.884, dólar $937, UTM $71.721.
- **Comuna de cada compra:** se asignan a la comuna la municipalidad y sus corporaciones (educación, salud, desarrollo social). Algunos compradores escriben el nombre distinto (Coyhaique, Til Til, Paihuano) y se resuelven con la tabla `ALIAS`. Control: menos del 3 % del monto municipal puede quedar sin comuna.
- **Tema de cada compra:** se usa la tabla pública `metodo/voz-vecinal/equivalencias.json`, en este orden: unidad compradora, palabras del nombre, categoría del producto, funcionamiento del municipio y, al final, sin clasificar. El porcentaje sin clasificar siempre se informa y nunca se reparte. En septiembre de 2026 fue 26 %, sobre todo obras cuyo nombre no dice qué se construye.
- **Tipo de compra:** licitación pública o privada, compra ágil, convenio marco y trato directo, este último con su causal.
- **Personas naturales:** los proveedores con RUT bajo 50 millones se publican como "Persona natural", sin nombre.
- **Revisión editorial:** toda orden de $1.000 millones o más queda listada en `control.json`, con su enlace oficial, antes de destacarse en el sitio. Un valor atípico puede ser un error o una práctica que merece investigarse.
- **Comparación justa:** monto por habitante (Censo 2024) contra la mediana de las comunas del mismo tramo de población.

**Controles:** el total del mes debe ser plausible, al menos 330 comunas deben tener compras y menos del 3 % del monto municipal puede quedar sin comuna. **Si un control falla, no se publica nada.**

## Compras municipales · modelo v2 (`cocina/compras_modelo.py`)

Cada orden de compra municipal de los últimos 12 meses con sus dimensiones: para qué (función, con método, evidencia y confianza), cuenta presupuestaria, quién paga, cómo se compró, competencia, horizonte y equivalente anual, naturaleza, ejecución y marcas de calidad. Modelo descrito en `codigo-pais/modelo-datos-compras/MODELO-DATOS-COMPRAS.md` (repositorio del sitio).

- `python cocina/compras_modelo.py actualizar`: flujo semanal. Baja de ChileCompra solo lo que falta (licitaciones desde 2023, órdenes de 12 meses), procesa y publica si pasan los controles.
- Salida en `salida/compras/v2/`: `resumen.json` (país), `indice.json` (comunas), `comunas/<CUT>.json` (consolidado por comuna) y `control.json`.
- Las órdenes por comuna (`ordenes/<CUT>.json.gz`, ~37 MB) no van a `main`. Se publican en la rama `publicacion`, que se reemplaza cada semana sin historia.
- Cachés en `actions/cache` (no van al repositorio): `datos/compras/v2/licitaciones` y `datos/compras/v2/ordenes`.
- Automatización: `.github/workflows/cocina-compras-v2.yml` (martes). La primera ejecución baja todo y toma cerca de una hora.
