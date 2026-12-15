# Analítica — guía operativa para backup y RAW reales

Esta guía no ejecuta ninguna operación contra producción. Los comandos de inspección son de solo lectura. La generación/copia del backup y la extracción de RAW requieren autorización explícita de la administradora y deben ser ejecutadas personalmente.

## Rutas locales exactas

En Windows, dentro del worktree:

```text
C:\Users\GH\.codex\worktrees\analytics-bi\RRFF-Consolidado\data\staging\backups\
C:\Users\GH\.codex\worktrees\analytics-bi\RRFF-Consolidado\data\staging\raw\
C:\Users\GH\.codex\worktrees\analytics-bi\RRFF-Consolidado\data\staging\manual_uploads\
C:\Users\GH\.codex\worktrees\analytics-bi\RRFF-Consolidado\data\staging\evidence\source_manifest.csv
C:\Users\GH\.codex\worktrees\analytics-bi\RRFF-Consolidado\data\staging\evidence\backup_metadata.txt
```

Todo `data/staging/` está excluido de Git.

## A. Comandos a ejecutar personalmente en el VPS

### A1. Entrar y verificar el despliegue

Desde Windows:

```powershell
ssh root@217.71.200.221
```

Aceptar una huella SSH nueva solo después de compararla por un canal confiable. Ya en el VPS:

```bash
cd /opt/rrff/deploy
pwd
docker compose ps
docker compose config --services
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
```

No ejecutar `docker compose config` completo: puede imprimir secretos. Identificar visualmente los contenedores de backend y PostgreSQL y asignarlos sin suponer nombres:

```bash
export PG_CONTAINER='REEMPLAZAR_CON_CONTENEDOR_POSTGRES'
export BACKEND_CONTAINER='REEMPLAZAR_CON_CONTENEDOR_BACKEND'
docker inspect --format '{{.Name}} | {{.Config.Image}} | {{.State.Status}}' "$PG_CONTAINER"
docker inspect --format '{{.Name}} | {{.Config.Image}} | {{.State.Status}}' "$BACKEND_CONTAINER"
```

### A2. Verificar base, usuario y versión sin mostrar contraseñas

```bash
docker exec "$PG_CONTAINER" sh -lc 'printf "database=%s\nuser=%s\n" "$POSTGRES_DB" "$POSTGRES_USER"'
docker exec "$PG_CONTAINER" sh -lc 'psql -X -v ON_ERROR_STOP=1 --no-password -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT current_database(), current_user, version();"'
docker exec "$BACKEND_CONTAINER" python -c 'import os; from sqlalchemy.engine import make_url; u=make_url(os.environ["DATABASE_URL"]); print(f"host={u.host} port={u.port} database={u.database} user={u.username}")'
```

La base indicada por el backend debe coincidir con la verificada en PostgreSQL. Ningún comando imprime la contraseña.

### A3. Verificar espacio

```bash
df -h /opt/rrff /opt/rrff/data
docker exec "$PG_CONTAINER" df -h /tmp
docker system df
docker exec "$PG_CONTAINER" sh -lc 'psql -X --no-password -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT pg_size_pretty(pg_database_size(current_database()));"'
```

Debe existir espacio libre para al menos dos veces el tamaño estimado del dump entre `/tmp` del contenedor y `/opt/rrff/data`.

### A4. Registrar fecha de corte y generar backup

Este bloque requiere autorización explícita. `pg_dump -Fc` obtiene un snapshot consistente sin bloquear escrituras normales ni modificar filas.

```bash
export CUT_UTC="$(date -u +%Y%m%dT%H%M%SZ)"
export BACKUP_NAME="rrff_${CUT_UTC}.dump"
export EXPORT_DIR='/opt/rrff/data/analytics-staging-export'
install -d -m 700 "$EXPORT_DIR"

{
  echo "backup_name=$BACKUP_NAME"
  echo "host_start_utc=$(date -u --iso-8601=seconds)"
  docker exec "$PG_CONTAINER" sh -lc 'psql -X --no-password -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT current_database(); SHOW server_version; SHOW TimeZone; SELECT now(), pg_current_wal_lsn(), txid_current_snapshot();"'
} | tee "$EXPORT_DIR/backup_metadata.txt"

docker exec -e BACKUP_NAME="$BACKUP_NAME" "$PG_CONTAINER" sh -lc 'pg_dump --no-password -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner --no-acl --file="/tmp/$BACKUP_NAME"'
docker exec -e BACKUP_NAME="$BACKUP_NAME" "$PG_CONTAINER" sh -lc 'pg_restore --list "/tmp/$BACKUP_NAME" >/dev/null'
docker cp "${PG_CONTAINER}:/tmp/${BACKUP_NAME}" "$EXPORT_DIR/$BACKUP_NAME"

echo "host_end_utc=$(date -u --iso-8601=seconds)" | tee -a "$EXPORT_DIR/backup_metadata.txt"
sha256sum "$EXPORT_DIR/$BACKUP_NAME" | tee "$EXPORT_DIR/$BACKUP_NAME.sha256"
ls -lh "$EXPORT_DIR/$BACKUP_NAME" "$EXPORT_DIR/$BACKUP_NAME.sha256" "$EXPORT_DIR/backup_metadata.txt"
```

Si `pg_dump` o `pg_restore --list` retorna error, detenerse: no copiar ni restaurar ese archivo.

### A5. Inspeccionar RAW sin descargarlos todavía

```bash
readlink -f /opt/rrff/data
find /opt/rrff/data -xdev -type f \( \
  -iname 'sellout_historico.csv' -o \
  -iname 'sellin_historico.csv' -o \
  -iname 'estado_inventario_hc.csv' -o \
  -iname 'maestro_productos.csv' -o \
  -iname 'ventas_semanales.csv' -o \
  -iname 'control_embarques.csv' \
\) -printf '%p\t%s bytes\t%TY-%Tm-%TdT%TH:%TM:%TS%TZ\n' | sort

docker inspect --format '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}' "$BACKEND_CONTAINER"
```

Para cada ruta encontrada, revisar solo la cabecera:

```bash
export RAW_FILE='/RUTA/CONFIRMADA/sellout_historico.csv'
head -n 1 "$RAW_FILE"
sha256sum "$RAW_FILE"
stat --printf='%n\t%s\t%y\n' "$RAW_FILE"
```

Repetir cambiando `RAW_FILE`. No usar búsquedas sobre `/` ni descargar carpetas completas.

Archivos que deben recuperarse del servidor si existen y cubren el corte:

| Archivo | Fuente | Periodo | Columnas mínimas | Obligatorio | Validación |
|---|---|---|---|---|---|
| `sellout_historico.csv` | Matrix Sell Out | Todo el histórico hasta el corte compatible | Fecha, SKU, Codigo_Femaco, Nombre_Producto, Local_ID, Local, Zona, Canal, Cantidad, Venta_Neta | Sí | SHA-256, cabecera, fechas, transformación dry-run |
| `sellin_historico.csv` | Matrix Sell In | Todo el histórico hasta el corte compatible | Fecha_emision_OC, OC, SKU, Codigo_Femaco, Nombre_Producto, Local_ID, Local, Zona, Unidades_Informadas, Unidades_Confirmadas, Costo, Neto_OC, Monto_Neto, Estado OC | Sí | SHA-256, cabecera, fechas, transformación dry-run |
| `estado_inventario_hc.csv` | Matrix inventario | Snapshots hasta el corte | Fecha Carga, SKU, Codigo_Femaco, Producto, Local_ID, Local, Zona, Formato, Stock Disponible, Stock Físico, OC_X_RECIBIR, TRF_POR_RECIBIR, Precio, Valor_Stock | Sí | SHA-256, cabecera, fecha de snapshot, claves |
| `maestro_productos.csv` | Maestra Matrix | Vigente al corte | SKU, código FEMACO, nombre, clasificación, estado, stock, U/E | Condicional | Solo si el backup no contiene una `dim_productos` íntegra |
| `ventas_semanales.csv` | Matrix ventas actuales | Semanas cerradas al corte | SKU, producto, columnas semanales | Condicional | Regresión Forecast/S&OP |
| `control_embarques.csv` | Control manual | PI/tránsito hasta el corte | nombre_archivo, código envío, ETA | Condicional | Solo si DB no conserva control completo |
| `*.xlsx`/`*.xls` OC | Órdenes originales | Periodo observado | código FEMACO, cantidades, ETA | Condicional | Pedir solo OCs faltantes tras auditar DB |

Maestra, compras, PI y maquila deben obtenerse primero del backup. No copiar Excel manuales hasta que la auditoría local identifique faltantes concretos.

### A6. Crear manifiesto en el VPS

Copiar la cabecera de `docs/templates/ANALYTICS_SOURCE_MANIFEST.csv` a `$EXPORT_DIR/source_manifest.csv` y completar una fila por archivo aprobado. Registrar ruta, fuente, periodo de datos, bytes, SHA-256, modificación UTC y observaciones. No incluir credenciales.

## B. Comandos a ejecutar personalmente en Windows

### B1. Crear destinos

```powershell
cd 'C:\Users\GH\.codex\worktrees\analytics-bi\RRFF-Consolidado'
New-Item -ItemType Directory -Force `
  data\staging\backups, `
  data\staging\raw, `
  data\staging\manual_uploads, `
  data\staging\evidence
```

### B2. Descargar backup y evidencia

Reemplazar únicamente el nombre confirmado:

```powershell
$BackupName = 'rrff_YYYYMMDDTHHMMSSZ.dump'
$RemoteBase = '/opt/rrff/data/analytics-staging-export'
scp "root@217.71.200.221:${RemoteBase}/${BackupName}" data\staging\backups\
scp "root@217.71.200.221:${RemoteBase}/${BackupName}.sha256" data\staging\backups\
scp "root@217.71.200.221:${RemoteBase}/backup_metadata.txt" data\staging\evidence\
scp "root@217.71.200.221:${RemoteBase}/source_manifest.csv" data\staging\evidence\
```

Usar clave SSH o ingreso interactivo. No escribir claves ni contraseñas en el comando o chat.

### B3. Verificar SHA-256 local

```powershell
$Expected = ((Get-Content "data\staging\backups\$BackupName.sha256").Trim() -split '\s+')[0].ToUpperInvariant()
$Actual = (Get-FileHash -Algorithm SHA256 "data\staging\backups\$BackupName").Hash.ToUpperInvariant()
if ($Expected -ne $Actual) { throw "SHA-256 no coincide: esperado=$Expected actual=$Actual" }
"SHA-256 verificado: $Actual"
```

### B4. Descargar solo los RAW obligatorios encontrados

Usar las rutas exactas registradas en el manifiesto:

```powershell
scp 'root@217.71.200.221:/RUTA/CONFIRMADA/sellout_historico.csv' data\staging\raw\
scp 'root@217.71.200.221:/RUTA/CONFIRMADA/sellin_historico.csv' data\staging\raw\
scp 'root@217.71.200.221:/RUTA/CONFIRMADA/estado_inventario_hc.csv' data\staging\raw\
```

Verificar cada hash contra `source_manifest.csv` antes de restaurar o transformar.

### B5. Preparar y restaurar staging

```powershell
Copy-Item deploy\staging\.env.example deploy\staging\.env.staging
# Editar .env.staging y reemplazar todos los valores CAMBIAR_... por secretos locales nuevos.
./scripts/staging_pipeline.ps1 -Action preflight
./scripts/staging_pipeline.ps1 -Action up-db
./scripts/staging_pipeline.ps1 -Action restore -BackupFile $BackupName
./scripts/staging_pipeline.ps1 -Action verify
```

La restauración local y, especialmente, `-Action apply`, requieren confirmación explícita. No usar credenciales productivas en `.env.staging`.

## C. Tareas que Codex ejecutará localmente cuando estén los archivos

Después de que el usuario confirme que los archivos están en las rutas anteriores y autorice la restauración/escritura en staging, Codex realizará:

1. Verificar SHA-256, tamaños, cabeceras, codificación y manifiesto.
2. Comparar inicio/fin del backup con fechas máximas y mínimas de cada RAW.
3. Rechazar periodos incompatibles y fijar el universo conciliable.
4. Restaurar o comprobar la restauración únicamente en PostgreSQL staging.
5. Auditar versión, extensiones, esquemas, tablas, conteos, duplicados y huérfanos.
6. Aplicar migraciones aditivas y volver a auditar.
7. Ejecutar backfill en dry-run y presentar el resultado antes de escribir.
8. Con autorización explícita, ejecutar backfill staging dos veces y comparar conteos/llaves para probar idempotencia.
9. Conciliar Sell In/Sell Out en unidades y CLP por total, mes, SKU, tienda y canal; inventario por snapshot y valorización.
10. Validar compras, PI, maquila, vistas, cross-filtering, exportaciones y Forecast.
11. Ejecutar las 28 pruebas Python específicas actuales, las 16 frontend, build y regresión histórica.
12. Generar evidencia e informe de aceptación GO/NO-GO.

Codex no accederá al VPS ni a producción sin una nueva autorización explícita.

## Fecha de corte y compatibilidad temporal

El manifiesto debe registrar:

- Inicio y fin UTC del `pg_dump`.
- Zona horaria PostgreSQL y del VPS.
- WAL LSN y snapshot informativo capturados antes del dump.
- Fecha de modificación, mínimo y máximo de la columna temporal de cada RAW.
- Si el último mes/semana está abierto o cerrado.
- Fecha exacta de cada snapshot de inventario.

Reglas:

- No comparar eventos RAW posteriores al fin del backup.
- Para totales mensuales, usar únicamente meses cerrados presentes completos en DB y RAW.
- Sell In usa `Fecha_emision_OC`; Sell Out usa `Fecha`; inventario usa `Fecha Carga` y no debe sumarse entre snapshots.
- Si las fuentes tienen máximos distintos, conciliar cada una hasta su propio corte compatible y declarar la diferencia.
- Compras, PI y maquila se validan contra su estado al corte del backup; archivos posteriores se excluyen.
