# Analítica — arquitectura e inventario inicial

## Arquitectura

La UI React consulta `/api/analytics/*`. FastAPI valida los parámetros y delega los cálculos a `AnalyticsService`. El servicio lee `planificacion_sop`, fuente consolidada producida por el planner, resuelve los nombres de campos disponibles y aplica filtros antes de agregar. Rankings y Pareto son funciones puras y verificables.

La primera entrega evita nuevas tablas y migraciones. Las cargas existentes actualizan `planificacion_sop`; por eso Analítica refleja el reprocesamiento sin una carga duplicada.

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

## Diccionario de métricas implementadas

- **Sell Out unidades:** primera fuente disponible entre `total_4_sem_verificado`, `ritmo_4_semanas_30d` y `sellout_mes_anterior_estimado`.
- **Inventario:** suma de `stock_act` sin joins adicionales.
- **Tránsito:** suma del campo consolidado de tránsito.
- **Cobertura semanal:** inventario dividido por Sell Out semanal equivalente (`ventas / 4,33`).
- **Participación:** valor del elemento dividido por el total del universo filtrado, calculado antes de Top N.
- **Pareto:** orden descendente de valores positivos e inclusión del elemento que alcanza o supera el umbral.

## Limitaciones explícitas

CLP, margen, rentabilidad, ventas por tienda, histórico versionado de forecast y geografía no se presentan como disponibles hasta que exista una fuente verificable con esa granularidad. La UI conserva operativas las métricas restantes y muestra la causa.

## Endpoints

- `GET /api/analytics/metadata`
- `POST /api/analytics/overview`
- `POST /api/analytics/ranking`
- `POST /api/analytics/pareto`
- `GET /api/analytics/quality`
