# Analítica — arquitectura, fuentes y disponibilidad

## Arquitectura

La UI React consulta `/api/analytics/*`. FastAPI valida los parámetros y delega los cálculos a `AnalyticsService`. El servicio lee `planificacion_sop`, fuente consolidada producida por el planner, resuelve los nombres de campos disponibles y aplica filtros antes de agregar. Rankings y Pareto son funciones puras y verificables.

La arquitectura es multifuente. `planificacion_sop` sigue atendiendo métricas operacionales consolidadas, mientras los hechos mensuales independientes conservan venta, dinero, tienda e inventario sin joins entre granularidades distintas. El pipeline existente genera y carga estas tablas como una ampliación opcional: un fallo analítico no altera el planner.

## Fuentes verificadas en el repositorio

| Fuente | Granularidad | Uso |
|---|---|---|
| `dim_productos` | SKU | Maestra, clasificación, U/E, estado y parámetros de compra |
| `fact_ventas` | SKU y semanas en columnas | Sell Out reciente en unidades |
| `planificacion_sop` | SKU | Consolidado de ventas, inventario, tránsito, forecast y compra |
| `control_embarques` | línea de envío/SKU | Tránsito, ETA, proveedor y PI |
| `ordenes_compra_*` | OC y línea | Pedido, despacho y cumplimiento |
| `recetas_maquila*` | receta y componente | Familias, conversiones, tiempos y costos de maquila |
| `materiales_maquila` | material | Stock y costo de insumos |
| `inventario_kardex_movimientos` | movimiento | Trazabilidad de inventario |
| `analytics_sellout_mensual` | mes × SKU × tienda × canal | Unidades y venta neta real |
| `analytics_sellin_mensual` | mes × OC × SKU × tienda | Unidades informadas/confirmadas y montos reales |
| `analytics_inventario_tienda_mensual` | cierre mensual × SKU × tienda | Stock, precio y valor de stock |

## Auditoría de archivos y pérdidas detectadas

| Archivo/fuente original | Datos existentes | Transformación anterior | Resultado de esta fase |
|---|---|---|---|
| `data/raw/sellout_historico.csv` | Fecha, SKU, tienda, canal, cantidad, `Venta_Neta` | Agrupaba solo SKU/año/mes/unidades | Se conserva mensual por SKU/tienda/canal con CLP real |
| `data/raw/sellin_historico.csv` | OC, fecha, tienda, unidades, `Costo`, `Neto_OC`, `Monto_Neto` | Agrupaba solo SKU/año/mes/unidades confirmadas | Se conserva mensual por OC/SKU/tienda con campos monetarios |
| `data/raw/estado_inventario_hc.csv` | Fecha, SKU, tienda, stock disponible/físico, precio, valor stock, OC/TRF | Usaba solo fecha, SKU y stock físico; colapsaba tiendas | Se conserva el último snapshot mensual por SKU/tienda |
| Maestra Matrix Excel | Costo, lista por casepack, costo neto tienda y proveedor | El catálogo procesado conserva principalmente clasificación | Costos de maestra siguen pendientes de persistencia validada; no se mezclan con venta histórica |
| Inventario manual Excel | Stock actual y, en algunas versiones, valor/unidad | Carga operativa conserva solo stock | Analítica usa el inventario histórico de Matrix; campos auxiliares variables siguen fuera |

Los archivos RAW operacionales se encuentran fuera de Git. La auditoría estructural se realizó sin copiar valores comerciales al repositorio.

## Matriz de disponibilidad

| Métrica/dimensión | Estado | Fuente y columna | Limitación |
|---|---|---|---|
| Sell Out unidades | Implementada | `analytics_sellout_mensual.unidades` | Mensual para Analítica; semanal continúa en `fact_ventas` |
| Sell Out CLP | Implementada | `analytics_sellout_mensual.venta_neta` | Facturación real según archivo Matrix |
| Sell In unidades | Implementada | `analytics_sellin_mensual.unidades` | Usa unidades confirmadas |
| Sell In CLP | Implementada | `analytics_sellin_mensual.monto_neto` | Mantiene separado de Sell Out |
| Tienda/local | Implementada | `tienda_id`, `tienda` en hechos analíticos | Depende de ejecutar nuevamente loader |
| Inventario tienda | Implementada | `analytics_inventario_tienda_mensual.stock_fisico` | Snapshot, nunca suma meses |
| Valor inventario | Implementada | `valor_stock` | Valor reportado en origen; no revaloriza historia |
| Precio histórico | Disponible | `precio` en snapshot de inventario | No se usa para inventar ventas históricas |
| Forecast | Implementado desde Fase 3 | `planificacion_sop`, `forecast_versiones`, `forecast_version_detalle` | La historia comienza con la primera corrida posterior al cambio; no se inventan versiones anteriores |
| Tránsito | Parcial | `control_embarques`, `fact_transito` | No existe destino tienda verificable |
| Proveedor | Parcial | `control_embarques.proveedor`, maestra y OC | No existe una dimensión histórica consolidada única |
| Costos/margen | Parcial/bloqueada | costos de maestra, maquila y Sell In | Falta definir costo FEMACO histórico y precio de venta comparable |
| Cliente | Parcial | `ordenes_compra_registro.cliente` | No equivale automáticamente a tienda ni a venta histórica |

## Diccionario de métricas implementadas

- **Sell Out unidades:** suma de unidades de la fuente transaccional mensual; la vista operativa conserva el fallback de `planificacion_sop`.
- **Sell Out CLP:** suma de `Venta_Neta`; se identifica como dato real, no valorización.
- **Sell In CLP:** suma de `Monto_Neto`; no se agrega a Sell Out.
- **Inventario:** suma de `stock_act` sin joins adicionales.
- **Tránsito:** suma del campo consolidado de tránsito.
- **Cobertura semanal:** inventario dividido por Sell Out semanal equivalente (`ventas / 4,33`).
- **Participación:** valor del elemento dividido por el total del universo filtrado, calculado antes de Top N.
- **Pareto:** orden descendente de valores positivos e inclusión del elemento que alcanza o supera el umbral.

## Persistencia, correcciones y backfill

Las fuentes analíticas usan estas llaves naturales:

- Sell Out: periodo × SKU × tienda × canal.
- Sell In: periodo × OC × SKU × tienda.
- Inventario: periodo × SKU × tienda.

Una nueva versión de un archivo reemplaza únicamente las llaves presentes en esa carga. Una carga parcial no borra otras tiendas, SKU, fuentes ni periodos. Antes de insertar, la carga se normaliza, resuelve duplicados conservando la última fila y ejecuta borrado dirigido más inserción dentro de una sola transacción. Cualquier error provoca rollback completo.

El backfill es seguro por defecto:

```bash
python scripts/analytics_backfill.py --raw-dir data/raw
python scripts/analytics_backfill.py --raw-dir data/raw --apply
```

El primer comando es un dry-run y lista fuentes, periodos, filas y duplicados. `--apply` es obligatorio para escribir. Para conciliar después de cargar, sin modificar información:

```bash
python scripts/analytics_reconcile.py --raw-dir data/raw --output reconcile.json
```

El reporte compara llaves naturales, duplicados, filas y totales por unidades/CLP. Debe ejecutarse en el entorno con PostgreSQL y archivos RAW reales; no se ejecutó contra producción durante el desarrollo.

## Forecast versionado

`planificacion_sop` conserva exactamente su reemplazo operativo actual. Tras una corrida exitosa, se agrega una cabecera inmutable en `forecast_versiones` y su detalle normalizado en `forecast_version_detalle`, con SKU, mes proyectado, horizonte, métrica y valor. Un error en el historial se registra pero no interrumpe el planner operativo. La API permite listar versiones y comparar las dos últimas o dos identificadores explícitos.

## Limitaciones explícitas

Margen/rentabilidad y tránsito por tienda permanecen bloqueados porque no existe una fuente histórica comparable y verificada. CLP y ventas por tienda quedan habilitados después de reprocesar el pipeline y poblar las nuevas tablas. El archivo de inventario de casi 1 GB puede elevar el tiempo de sincronización; la transformación usa chunks y agrega antes de cargar PostgreSQL.

## Endpoints

- `GET /api/analytics/metadata`
- `POST /api/analytics/overview`
- `POST /api/analytics/executive`
- `POST /api/analytics/ranking`
- `POST /api/analytics/pareto`
- `GET /api/analytics/quality`
- `POST /api/analytics/series`
- `POST /api/analytics/comparison`
- `POST /api/analytics/export-xlsx`
- `POST /api/analytics/abc`, `/xyz`, `/abc-xyz`
- `POST /api/analytics/contribution`, `/heatmap`, `/alerts`
- `GET /api/analytics/product/{sku}`, `/store/{store}`
- `GET /api/analytics/forecast-versions`, `/forecast-comparison`
- `GET /api/analytics/purchases`, `/maquila` (consultas analíticas de solo lectura)

## Pruebas y riesgos

- Backend: reglas Top/Bottom, universo de participación, Pareto, ceros, faltantes, filtros, comparación temporal y XLSX numérico/metadata.
- Transformación: conservación de tienda, dinero y unidades informadas/confirmadas sin duplicar agregados.
- Frontend: filtros globales tipados e independencia inmutable entre tarjetas mediante `node:test`.
- Build React de producción verificado. El bundle general supera 500 kB (advertencia preexistente); conviene introducir code splitting antes de sumar visualizaciones pesadas.
- Validación contra PostgreSQL real pendiente porque la instancia local no estaba activa. Debe ejecutarse `src/loader.py` en un entorno con RAW y base disponibles antes de validar totales del servidor.

## Fase 4 - experiencia, personalización y presentación

### Arquitectura de componentes

La interfaz utiliza un único workspace y las mismas fuentes para tres modos:

- **Exploración:** filtros, comparaciones, drill-through, exportaciones y controles de cada tarjeta.
- **Edición:** catálogo, duplicación, títulos, drag-and-drop, tamaño, ocultamiento, recuperación y persistencia.
- **Presentación:** pantalla completa, contexto resumido de filtros, fecha de actualización y controles secundarios ocultos.

`analyticsDashboard.js` concentra el catálogo, los presets y las operaciones puras de estado. `Analytics.jsx` conserva los componentes analíticos y compone instancias mediante `instanceId`. Dos tarjetas del mismo tipo no comparten configuración mutable. El layout usa CSS Grid de 12 columnas, HTML5 Drag & Drop y controles de ancho/alto con mínimos definidos por tipo. No se agregó una biblioteca de layout: las APIs nativas cubren el alcance y evitan aumentar el bundle, que continúa por encima de 1,4 MB.

### Catálogo y vistas iniciales

El registro central declara tipo, nombre, descripción, sección, fuente, métricas, dimensiones, filtros, visualizaciones, tamaño inicial/mínimo y configuración predeterminada. Incluye tarjetas ejecutivas, series, ranking, Pareto, comparaciones, contribución, ABC/XYZ, heatmap, forecast, compras, maquila, alertas, calidad y fichas 360.

Las vistas de sistema son inmutables y se reconstruyen desde el catálogo:

- Gerencia.
- Controller.
- Comercial.
- Abastecimiento.
- Maquila.
- Personalizada.

Los indicadores sin fuente verificable no fueron agregados para rellenar presets.

### Persistencia de vistas

La migración aditiva `analytics_vistas` almacena únicamente configuración y referencias por usuario autenticado. No contiene resultados comerciales. El esquema incluye:

- `schemaVersion`.
- Identificador de vista e identificadores únicos de instancia.
- Filtros globales, de sección e individuales.
- Layout, visibilidad, preferencias y configuración visual.
- Fechas de creación y modificación.
- Vista predeterminada por usuario.

El backend valida unicidad de instancias, máximo de tarjetas, tamaño del JSON, versión compatible y ausencia de campos que intenten incrustar datasets. Una tarjeta desconocida se recupera como “no disponible” sin impedir la carga del resto de la vista.

Endpoints:

- `GET /api/analytics/views`
- `POST /api/analytics/views`
- `PUT /api/analytics/views/{view_id}`
- `DELETE /api/analytics/views/{view_id}`

Las rutas reutilizan JWT y aíslan cada operación por `sub`; no se creó autenticación paralela.

### Interacciones y estado

- Los filtros globales se heredan salvo que una tarjeta declare filtros bloqueados.
- Los filtros individuales tienen precedencia.
- El cross-filtering está desactivado inicialmente y solo afecta tarjetas marcadas como vinculadas y fuentes compatibles.
- El filtro cruzado es temporal, puede limpiarse y no modifica filtros persistentes.
- Ranking permite Top 5/10/20/50 y Pareto 20/50/75/80/90.
- Drill-through abre ficha de producto o tienda y permite regresar al dashboard.
- La expansión vuelve a renderizar la misma instancia controlada y conserva cambios.
- Las tablas analíticas reutilizables incluyen búsqueda, orden, paginación, total del universo y cantidad visible.

Cada tarjeta mantiene su consulta y estado. Cambiar layout no consulta el backend. Ocultar una tarjeta evita montarla. La duplicación copia preferencias, no datos. Como riesgo pendiente, no existe todavía una capa general de caché con deduplicación y cancelación de red para todas las tarjetas.

### Exportaciones

- XLSX conserva el endpoint existente y sus metadatos.
- PNG serializa el SVG de la tarjeta, agrega título y renderiza a doble escala. Tarjetas sin SVG informan que deben usar PDF/XLSX.
- PDF utiliza la impresión estructurada del navegador con estilos `@media print`, saltos por tarjeta, encabezados de tabla repetibles, filtros/controles ocultos y selección de tarjeta o dashboard. No usa una captura única vertical.

La impresión del navegador fue elegida porque conserva texto vectorial y paginación sin introducir dependencias adicionales. La selección final de impresora o “Guardar como PDF” permanece bajo control del usuario.

### Accesibilidad y consistencia

Los modos usan botones etiquetados, `role="dialog"`, foco visible, textos además del color para estados, CLP localizado `es-CL`, fechas localizadas y controles accesibles por teclado. Presentación admite `Escape` y navegación lateral. No se agregaron gráficos 3D ni combinaciones de escalas incompatibles.

### Validación visual de Fase 4

Se utilizó `scripts/dev_analytics_fixture_server.py`, servidor exclusivamente local que sirve el build y respuestas sintéticas aisladas. No conecta ni escribe PostgreSQL.

Validado visualmente en navegador:

- Vista Gerencia y formato CLP.
- Modo edición y controles de layout.
- Catálogo y búsqueda.
- Duplicación: 6 a 7 instancias, conservando aviso de cambios sin guardar.
- Modo presentación con filtros resumidos y fecha de actualización.
- Tarjeta expandida.
- Tablas, gráficos y Pareto con fixtures.

El viewport efectivo permaneció en 2560×1440 pese al override solicitado; por lo tanto no se afirma validación visual de notebook/móvil. Compras, maquila, impresión PDF final y descarga PNG no se consideran validadas visualmente en esta ejecución. Build y CSS responsive sí fueron verificados técnicamente.

### Auditoría de regresión

Se ejecutó la misma suite con el mismo Python 3.14 en la rama y en una extracción limpia de `origin/main`:

| Resultado | `origin/main` | `codex/analytics-bi` |
|---|---:|---:|
| Tests ejecutados | 74 | 90 |
| Fallos funcionales | 4 | 4 |
| Errores de importación | 5 | 6 |

Los cuatro fallos funcionales coinciden exactamente y son preexistentes:

- `test_02_recent_trend_on_step_change`: ventana 32 fuera de 6/12/18.
- `test_05_holt_non_seasonal`: predicción `None`.
- `test_08_window_12m_beats_full_history`: ventana 36 mayor a 18.
- `test_6_sku_6_a_11_meses`: motivo `no_sellout_data_found` en vez de los motivos esperados.

Los errores de entorno provienen de `fastapi` y `openpyxl` ausentes en el intérprete local. La rama suma `test_analytics_service` al grupo que requiere `openpyxl`; no es un error funcional. No se modificaron pruebas ni fórmulas de Forecast para ocultar estas diferencias.

### Pruebas específicas y limitaciones

Aprobadas:

- Validación backend de configuración: esquema, IDs únicos y prohibición de datos comerciales.
- Crear/restaurar dashboard de cinco tarjetas.
- Duplicación e independencia de ranking.
- Dos Pareto con umbrales independientes.
- Reordenamiento, tamaño, ocultamiento y recuperación.
- Filtros bloqueados y cross-filter temporal sin mutación.
- Recuperación de tarjeta incompatible.
- ESLint de archivos de Analítica.
- Build Vite de producción.

No ejecutadas de extremo a extremo por ausencia de PostgreSQL/dependencias o limitación visual:

- Persistencia real después de cerrar y abrir sesión.
- PDF guardado e inspeccionado página a página.
- PNG descargado e inspeccionado.
- Responsive visual en notebook/móvil.
- Permisos contra usuarios reales de PostgreSQL.

Permanecen como trabajo posterior: caché/deduplicación global de consultas, virtualización de tablas muy extensas, selección libre de columnas, PDF generado completamente en servidor y más tipos alternables de gráficos por tarjeta.

## Estabilización de Fase 5

La capa de consultas se extrajo a `analyticsQueryClient.js`. Su caché es global al módulo, pero las claves incorporan una huella del contexto autenticado y la versión de datos. Normaliza filtros, deduplica promesas, clona resultados, aplica TTL, limpia entradas vencidas, permite invalidación explícita y limita los reintentos a fallos transitorios. Las mutaciones de vistas permanecen fuera de esta caché.

El procesamiento reutilizable de tablas se aisló en `analyticsTable.js`; búsqueda, orden y paginación no recalculan participaciones comerciales. Las pruebas de 100, 1.000 y 10.000 filas establecen una línea base antes de considerar virtualización.

La impresión conserva texto/vector y ahora libera las restricciones `100vh/overflow` del shell durante `@media print`. El dashboard validado ocupa tres páginas A4 sin cortar tarjetas. La exportación PNG clona el SVG con un `viewBox` ampliado para evitar recortes de ejes. La página Analítica posee scroll propio dentro del shell y mantiene diseño responsive sin overflow horizontal.

La persistencia reforzó UUID, nombres no vacíos y detección recursiva de datos comerciales incrustados. El backfill exige una marca explícita de aislamiento para `--apply` y el dry-run expone evidencia de fuentes, llaves, periodos y totales.

El estado de preparación, pruebas, riesgos y procedimiento de Fase 5B está en `docs/ANALYTICS_RELEASE_READINESS.md`. No se ejecutó PostgreSQL ni RAW productivo.

## Entorno aislado de Fase 5B

La topología reproducible se define en `deploy/staging/compose.yml`: PostgreSQL, FastAPI y frontend/nginx comparten una red exclusiva y publican puertos únicamente en loopback. El volumen PostgreSQL, el proyecto Compose y las credenciales son independientes. RAW y backups se montan en modo lectura; la evidencia posee un volumen de escritura separado.

`scripts/analytics_staging_guard.py` constituye la frontera de seguridad para operaciones analíticas mutables. Verifica identidad lógica del entorno, URL de destino, nombre seguro y una marca consultada dentro de `staging_control.environment_guard`. `analytics_backfill.py` aplica esta validación antes de crear el engine y nuevamente contra la base conectada. Esta barrera no reemplaza la autorización humana ni convierte una copia en productiva.

`scripts/staging_pipeline.ps1` ordena preflight, restauración sobre esquema público vacío, auditoría, migración, dry-run, aplicación confirmada, repetición, conciliación, regresión y smoke. `scripts/analytics_staging_audit.py` es de solo lectura y registra versión, esquemas, extensiones, conteos y huérfanos respecto de la maestra. La conciliación ahora compara además por periodo, SKU, tienda y canal disponible para detectar diferencias que se compensen en el total.

El procedimiento, inventario de RAW y requisitos de la administradora están en `docs/ANALYTICS_STAGING_SETUP.md`. Los resultados comerciales permanecen pendientes hasta recibir y restaurar backup/RAW autorizados.
