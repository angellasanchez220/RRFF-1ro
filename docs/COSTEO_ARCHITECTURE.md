# Costeo, lotes y valorización de inventario

## Alcance implementado

Costeo usa FastAPI, PostgreSQL y React. La lógica financiera está centralizada en
`api/services/costing_engine.py` y utiliza `Decimal`. El frontend sólo presenta
resultados calculados por la API.

El importador reconoce encabezados equivalentes, celdas combinadas, valores
calculados por Excel, filas vacías y bloques múltiples. Conserva las líneas
originales y los SKU repetidos. En el PL de referencia distingue el detalle por
contenedor del consolidado posterior, por lo que ambos bloques nunca se suman.

El flujo operativo permite:

1. Previsualizar PL e Invoice antes de persistirlos.
2. Guardar documentos originales por hash, con metadatos y usuario.
3. Cruzar cantidades por SKU sin joins many-to-many.
4. Mantener correcciones auditadas y discrepancias bloqueantes.
5. Registrar pagos parciales y calcular el tipo de cambio efectivo ponderado.
6. Crear gastos fijos o porcentuales, en CLP o USD, incorporables o no.
7. Limitar cada gasto por línea, SKU o contenedor y distribuirlo por volumen.
8. Guardar borradores, estimaciones y versiones definitivas inmutables.
9. Exportar el costeo a XLSX con columnas dinámicas por gasto.
10. Confirmar recepciones parciales y generar lotes valorizados.
11. Consumir lotes mediante FIFO, conservando faltantes sin inventar costos.
12. Conservar snapshots de cada carga completa de inventario y su conciliación.
13. Valorizar liquidaciones confirmadas de maquila; una sugerencia nunca consume lotes.

## Persistencia

Las migraciones de `api/services/costing_schema.py` son exclusivamente aditivas.
Crean las familias `costeo_*`, `inventario_lotes_valorizados`,
`inventario_lote_movimientos`, `inventario_snapshots` e
`inventario_conciliaciones`. No alteran ni eliminan datos operacionales.

Los documentos no deben quedar dentro de la capa efímera del contenedor. En
producción se debe definir `COSTEO_DOCUMENT_DIR` sobre un volumen persistente,
por ejemplo `/app/data/costeo/documentos`. El máximo individual se controla con
`COSTEO_MAX_FILE_BYTES` y por defecto es 30 MiB.

## Precisión y asignación

El precio de adquisición permanece propio del SKU. Únicamente los gastos
comunes se distribuyen según el volumen elegible. La asignación monetaria usa
el método de mayor residuo a centavos; esto conserva exactamente el total del
gasto y evita redondeos prematuros del costo unitario.

Cuando un SKU está repetido en el PL, el valor agregado del Invoice se reparte
entre sus líneas según cantidades antes de aplicar gastos. Así se conserva el
detalle por contenedor sin multiplicar el valor de compra.

## Inventario y maquila

Cerrar un costeo no crea inventario. Una recepción definitiva y explícita crea
los lotes. Cada consumo registra movimientos idempotentes y bloquea las filas
FIFO durante la transacción. Una salida mayor al saldo valorizado deja un
faltante explícito.

Las cargas de inventario siguen actualizando `dim_productos.stock_act`, pero
ahora guardan un snapshot en la misma transacción. Un archivo idéntico se
reconoce por SHA-256 y no vuelve a crear movimientos. Las diferencias positivas
sin origen quedan pendientes; no se valorizan a cero.

La liquidación existente de maquila consume lotes de origen y crea un lote de
destino sólo cuando todo el origen tiene costo. Si falta valorización, registra
la transformación como `PENDIENTE_VALORIZACION` sin inventar un costo.

## Verificación

- Pruebas unitarias: `tests/test_costing_engine.py`.
- Compatibilidad real: variables `COSTEO_REAL_PL` y `COSTEO_REAL_INVOICE`.
- Validación visual aislada: `scripts/validate_costeo_visual.py`.
- El script visual intercepta la API y no escribe en PostgreSQL.

Los documentos comerciales de referencia no se copian ni versionan en Git.
