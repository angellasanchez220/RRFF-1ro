# Analítica — entorno aislado de staging

Fecha de preparación: 2026-12-15  
Rama: `codex/analytics-bi`  
Commit base: `99c89cd`

## Alcance y garantías

Este entorno permite restaurar una copia **autorizada** de PostgreSQL y montar RAW reales sin conectarse automáticamente a producción. Usa PostgreSQL 15.10, Python 3.11.4, Node 22, puertos locales, credenciales propias y un volumen Docker exclusivo. Python utiliza `deploy/staging/constraints.txt`; Node utiliza el `package-lock.json` existente.

Ningún secreto está versionado. `deploy/staging/.env.staging` está ignorado. Los RAW, backups y evidencias se mantienen en `data/staging/`, también ignorado. Los RAW se montan de solo lectura.

Una escritura analítica exige simultáneamente:

1. `RRFF_ENV=staging`.
2. `ANALYTICS_ISOLATED_DB=1`.
3. Nombre de base que contenga `staging`, `test`, `sandbox` o `isolated`.
4. Host distinto de los destinos productivos bloqueados.
5. Tabla `staging_control.environment_guard` dentro de la propia base y marca coincidente.

La variable por sí sola ya no autoriza `--apply`.

## Preparación local

Requisitos: Docker Desktop con Compose v2, PowerShell 7 o Windows PowerShell, al menos 10 GB libres más el tamaño descomprimido del backup.

```powershell
Copy-Item deploy/staging/.env.example deploy/staging/.env.staging
# Editar exclusivamente .env.staging y reemplazar los tres valores CAMBIAR_...
New-Item -ItemType Directory -Force data/staging/raw,data/staging/backups,data/staging/evidence
./scripts/staging_pipeline.ps1 -Action preflight
./scripts/staging_pipeline.ps1 -Action up-db
```

Puertos predeterminados, ligados solamente a loopback:

| Servicio | Puerto host | Puerto contenedor |
|---|---:|---:|
| PostgreSQL | 55432 | 5432 |
| FastAPI | 58000 | 8000 |
| React/nginx | 55173 | 80 |

No usar en `.env.staging` nombres, claves ni URLs de producción.

## Información que debe proporcionar la administradora

No enviar contraseñas por chat ni almacenarlas en el repositorio.

- Autorización explícita para generar y usar la copia.
- Versión exacta del servidor PostgreSQL (`SHOW server_version`).
- Host, puerto, base, usuario de backup de solo lectura y modo SSL.
- `PGPASSFILE` local protegido, o un canal secreto equivalente.
- Esquemas incluidos y lista de extensiones (`SELECT extname, extversion FROM pg_extension`).
- Fecha/hora y zona horaria del corte; indicar si hubo escrituras durante el backup.
- Archivo `.dump` custom, tamaño y SHA-256.
- Confirmación de que la copia puede contener los datos personales/comerciales presentes.
- Directorio RAW autorizado, manifiesto de archivos, periodos y SHA-256.
- Dos usuarios ficticios o autorizados de staging para validar aislamiento de vistas; nunca claves productivas.

## Backup consistente (ejecución manual y autorizada)

El script no tiene valores de conexión y se niega sin `-Authorized`. La administradora configura en su sesión `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGSSLMODE=require` y `PGPASSFILE`. El archivo indicado por `PGPASSFILE` queda fuera del repositorio.

```powershell
./scripts/backup_postgres_authorized.ps1 `
  -Authorized `
  -OutputFile C:\ruta-segura\rrff_2026-12-15.dump
```

Equivalente auditable:

```text
psql --no-password -Atc "SHOW server_version;"
pg_dump --no-password --format=custom --no-owner --no-acl --file rrff_FECHA.dump
pg_restore --list rrff_FECHA.dump
```

`pg_dump --format=custom` obtiene un snapshot consistente de una base. Si existen blobs o requisitos especiales, deben constar en la autorización. Nunca incorporar la contraseña a la URL ni a la línea de comandos.

## Restauración en staging

Copiar el `.dump` y su checksum a `data/staging/backups`. La restauración se rechaza si el esquema `public` ya contiene tablas; así no sobrescribe una restauración anterior. El esquema `staging_control` es independiente.

```powershell
Get-FileHash -Algorithm SHA256 data/staging/backups/rrff_FECHA.dump
./scripts/staging_pipeline.ps1 -Action restore -BackupFile rrff_FECHA.dump
./scripts/staging_pipeline.ps1 -Action verify
```

`verify` registra versión, esquemas, extensiones, tablas, cantidades y huérfanos básicos en `data/staging/evidence/staging-audit.json`. Para repetir desde cero se debe crear deliberadamente otro `COMPOSE_PROJECT_NAME`; no se incluye un borrado automático de volúmenes.

## Inventario de fuentes RAW

Solo los tres históricos marcados “Analítica” son imprescindibles para el backfill mensual. Maestra, compras, PI y maquila se recuperan del backup si están completas; sus archivos solo se solicitan si la auditoría demuestra que la persistencia no contiene el universo requerido.

| Patrón esperado | Fuente | Periodo | Columnas mínimas | Formato | Obligatorio | Destino |
|---|---|---|---|---|---|---|
| `sellout_historico.csv` | Matrix Sell Out | Todo el periodo a conciliar | Fecha, SKU, Codigo_Femaco, Nombre_Producto, Local_ID, Local, Zona, Canal, Cantidad, Venta_Neta | CSV `;`, UTF-8 BOM | Sí, Analítica | `data/staging/raw/` |
| `sellin_historico.csv` | Matrix Sell In | Todo el periodo a conciliar | Fecha_emision_OC, OC, SKU, Codigo_Femaco, Nombre_Producto, Local_ID, Local, Zona, Unidades_Informadas, Unidades_Confirmadas, Costo, Neto_OC, Monto_Neto, Estado OC | CSV `;`, UTF-8 BOM | Sí, Analítica | `data/staging/raw/` |
| `estado_inventario_hc.csv` | Matrix inventario histórico | Snapshots a conciliar | Fecha Carga, SKU, Codigo_Femaco, Producto, Local_ID, Local, Zona, Formato, Stock Disponible, Stock Físico, OC_X_RECIBIR, TRF_POR_RECIBIR, Precio, Valor_Stock | CSV `;`, UTF-8 BOM | Sí, Analítica | `data/staging/raw/` |
| `maestro_productos.csv` | Maestra Matrix | Vigente al corte | SKU, código FEMACO, producto, categoría/subcategoría/familia, estado, stock, U/E y atributos usados | CSV `;` | Condicional: solo si `dim_productos` no basta | `data/staging/raw/` |
| `ventas_semanales.csv` | Matrix ventas actuales | Semanas cerradas del corte | SKU, producto y columnas semanales originales | CSV `;` | Condicional para regresión de Forecast/S&OP | `data/staging/raw/` |
| OC `*.xlsx`/`*.xls` | Órdenes originales | Periodo de compras validado | código FEMACO, cantidad, ETA y campos originales | Excel | Condicional si faltan detalle/archivos en backup | `data/staging/manual_uploads/ordenes_compra/` |
| `control_embarques.csv` | Control manual histórico | Periodo PI/tránsito | nombre_archivo, código envío, ETA | CSV | Condicional | `data/staging/manual_uploads/` |
| Inventarios manuales `*.xlsx` | Respaldos cargados | Cortes bajo prueba | SKU/código FEMACO, stock y fecha | Excel | Condicional | `data/staging/manual_uploads/` |

Tablas del backup que deben revisarse antes de pedir archivos: `dim_productos`, `fact_ventas`, `fact_transito`, `control_embarques`, `ordenes_compra_registro`, `ordenes_compra_detalle`, `recetas_maquila`, `receta_maquila_componentes`, `materiales_maquila`, `ordenes_maquila`, `orden_maquila_detalle` y `analytics_vistas`.

## Ejecución reproducible

```powershell
# 1-3. DB, restauración y aislamiento
./scripts/staging_pipeline.ps1 -Action up-db
./scripts/staging_pipeline.ps1 -Action restore -BackupFile rrff_FECHA.dump
./scripts/staging_pipeline.ps1 -Action verify

# 4. Migraciones aditivas existentes
./scripts/staging_pipeline.ps1 -Action migrate
./scripts/staging_pipeline.ps1 -Action verify

# 5-6. Simulación e inspección
./scripts/staging_pipeline.ps1 -Action dry-run | Tee-Object data/staging/evidence/backfill-dry-run.json

# 7. Escritura solo tras revisión explícita
./scripts/staging_pipeline.ps1 -Action apply -Confirmation APLICAR_SOLO_EN_STAGING |
  Tee-Object data/staging/evidence/backfill-apply-1.json

# 8. Segunda ejecución: debe reportar upserts estables y no duplicar llaves
./scripts/staging_pipeline.ps1 -Action apply -Confirmation APLICAR_SOLO_EN_STAGING |
  Tee-Object data/staging/evidence/backfill-apply-2.json

# 9-10. Conciliación y regresión
./scripts/staging_pipeline.ps1 -Action reconcile
./scripts/staging_pipeline.ps1 -Action test

# 11-13. Aplicación y smoke
./scripts/staging_pipeline.ps1 -Action up
./scripts/staging_pipeline.ps1 -Action smoke
```

El smoke usa `STAGING_ADMIN_USER` y `STAGING_ADMIN_PASSWORD` solo dentro del contenedor y no imprime token ni contraseña. Comprueba metadata, resumen, ranking, Pareto, series, comparación, ABC/XYZ, mapa de calor, alertas, compras, maquila, versiones de Forecast y vistas mediante operaciones de lectura.

La conciliación compara totales y desgloses por mes, SKU, tienda y canal cuando existe en la fuente. La auditoría comprueba relaciones con maestra y cantidades de compras/PI/maquila. La comprobación funcional de reglas y endpoints requiere después los flujos descritos en `ANALYTICS_RELEASE_READINESS.md`; un health check no los reemplaza.

## Evidencia y aceptación

Conservar, sin versionar datos comerciales:

- SHA-256 y manifiesto del backup/RAW.
- `staging-audit.json` antes y después de migraciones.
- dry-run y las dos aplicaciones.
- `reconciliation.json`.
- salida completa de pruebas y build.
- capturas/exports de la validación visual.
- tabla de discrepancias con responsable y resolución.

No declarar conciliación aprobada si falta una fuente, aparece `dimension_unavailable`, existen huérfanos/duplicados no explicados o no se ejecutó con datos reales.

## Bloqueadores actuales

A la fecha de este documento no se entregaron backup autorizado ni RAW reales. Por ello se preparó y probó la lógica aislada, pero no se restauró PostgreSQL, no se aplicó backfill, no se ejecutó conciliación real y no se cambió el veredicto productivo.
