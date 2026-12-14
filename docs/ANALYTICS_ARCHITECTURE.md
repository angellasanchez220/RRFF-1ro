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
| Forecast | Parcial | `planificacion_sop` y CSV procesados | Falta versionado histórico de ejecuciones |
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

## Limitaciones explícitas

Margen/rentabilidad, tránsito por tienda e histórico versionado de forecast permanecen bloqueados. CLP y ventas por tienda quedan habilitados después de reprocesar el pipeline y poblar las nuevas tablas. El archivo de inventario de casi 1 GB puede elevar el tiempo de sincronización; la transformación usa chunks y agrega antes de cargar PostgreSQL.

## Endpoints

- `GET /api/analytics/metadata`
- `POST /api/analytics/overview`
- `POST /api/analytics/ranking`
- `POST /api/analytics/pareto`
- `GET /api/analytics/quality`
- `POST /api/analytics/series`
- `POST /api/analytics/comparison`
- `POST /api/analytics/export-xlsx`

## Pruebas y riesgos

- Backend: reglas Top/Bottom, universo de participación, Pareto, ceros, faltantes, filtros, comparación temporal y XLSX numérico/metadata.
- Transformación: conservación de tienda, dinero y unidades informadas/confirmadas sin duplicar agregados.
- Frontend: filtros globales tipados e independencia inmutable entre tarjetas mediante `node:test`.
- Build React de producción verificado. El bundle general supera 500 kB (advertencia preexistente); conviene introducir code splitting antes de sumar visualizaciones pesadas.
- Validación contra PostgreSQL real pendiente porque la instancia local no estaba activa. Debe ejecutarse `src/loader.py` en un entorno con RAW y base disponibles antes de validar totales del servidor.
