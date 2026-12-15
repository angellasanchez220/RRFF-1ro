# Analítica — integración y despliegue controlado

Fecha: 2026-12-15  
Rama preparada: `codex/analytics-bi`  
Base evaluada: `origin/main` (`b75e82f`)  
Commit de partida: `dae4614`

## Decisión de integración

`origin/main` es ancestro directo de la rama y está 22 commits detrás. El merge preparado es fast-forward; no existen commits divergentes ni conflictos por resolver.

La validación funcional y la conciliación de datos se realizarán después del despliegue controlado. Hasta completarlas, los resultados de Analítica deben considerarse **provisionales**. Esto no impide usar inmediatamente las fuentes operativas existentes (`planificacion_sop`, maestra, compras, PI y maquila); las métricas históricas cuya tabla no exista se muestran como no disponibles.

No ejecutar merge, push ni despliegue sin autorización explícita.

## Cambios de esquema y compatibilidad

El delta de migración automática agrega únicamente:

- Tabla `analytics_vistas`.
- Índice `idx_analytics_vistas_usuario`.
- Índice único parcial `idx_analytics_vista_default`.

El planner puede crear de forma aditiva `forecast_versiones` y `forecast_version_detalle` al completar una corrida. El backfill separado puede crear las tres tablas de hechos analíticos. No se eliminan ni renombran tablas/columnas operativas.

El código anterior puede volver a ejecutarse con estas tablas presentes: las ignora y no requiere rollback de esquema. No se deben eliminar tablas durante un rollback de aplicación.

La carga histórica fue retirada del flujo normal de `loader.py`. Ejecutar `loader.py` después del deploy no carga hechos analíticos. `analytics_backfill.py` continúa separado, en dry-run por defecto y protegido por `RRFF_ENV`, `ANALYTICS_ISOLATED_DB`, nombre seguro y marca interna PostgreSQL.

## 1. Merge local preparado — requiere autorización

Solo después de autorización:

```powershell
cd 'C:\Users\GH\.codex\worktrees\analytics-bi\RRFF-Consolidado'
git fetch origin
git merge-base --is-ancestor origin/main codex/analytics-bi
git log --oneline origin/main..codex/analytics-bi

# Ejecutar en el checkout de main, solo si está limpio:
git switch main
git pull --ff-only origin main
git merge --ff-only codex/analytics-bi
git push origin main
```

Si `origin/main` cambia antes de autorizar, detenerse y repetir compatibilidad/pruebas. No forzar el merge.

## 2. Inspección y backup previo en VPS

Entrar personalmente:

```bash
ssh root@217.71.200.221
cd /opt/rrff/deploy
git status --short
git rev-parse HEAD
docker compose ps
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
```

El árbol debe estar limpio. Identificar el contenedor PostgreSQL y asignarlo manualmente:

```bash
export PG_CONTAINER='REEMPLAZAR_CON_CONTENEDOR_POSTGRES_VERIFICADO'
docker inspect --format '{{.Name}} | {{.Config.Image}} | {{.State.Status}}' "$PG_CONTAINER"
docker exec "$PG_CONTAINER" sh -lc 'printf "database=%s\nuser=%s\n" "$POSTGRES_DB" "$POSTGRES_USER"'
docker exec "$PG_CONTAINER" sh -lc 'psql -X --no-password -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT current_database(), current_user, version(), pg_size_pretty(pg_database_size(current_database()));"'
df -h /opt/rrff /opt/rrff/data
docker exec "$PG_CONTAINER" df -h /tmp
```

Generar el backup consistente antes de cambiar código o contenedores:

```bash
export DEPLOY_UTC="$(date -u +%Y%m%dT%H%M%SZ)"
export PREVIOUS_COMMIT="$(git rev-parse HEAD)"
export BACKUP_NAME="rrff_pre_analytics_${DEPLOY_UTC}.dump"
export BACKUP_DIR='/opt/rrff/data/deploy-backups'
install -d -m 700 "$BACKUP_DIR"

printf '%s\n' "$PREVIOUS_COMMIT" | tee "$BACKUP_DIR/code_${DEPLOY_UTC}.commit"
docker exec -e BACKUP_NAME="$BACKUP_NAME" "$PG_CONTAINER" sh -lc 'pg_dump --no-password -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner --no-acl --file="/tmp/$BACKUP_NAME"'
docker exec -e BACKUP_NAME="$BACKUP_NAME" "$PG_CONTAINER" sh -lc 'pg_restore --list "/tmp/$BACKUP_NAME" >/dev/null'
docker cp "${PG_CONTAINER}:/tmp/${BACKUP_NAME}" "$BACKUP_DIR/$BACKUP_NAME"
sha256sum "$BACKUP_DIR/$BACKUP_NAME" | tee "$BACKUP_DIR/$BACKUP_NAME.sha256"
ls -lh "$BACKUP_DIR/$BACKUP_NAME" "$BACKUP_DIR/$BACKUP_NAME.sha256" "$BACKUP_DIR/code_${DEPLOY_UTC}.commit"
```

Si falla `pg_dump`, `pg_restore --list` o SHA-256, no desplegar.

## 3. Actualización controlada del VPS — requiere autorización

No ejecutar `loader.py`, `planner.py` ni backfill en el despliegue inicial.

```bash
cd /opt/rrff/deploy
git fetch origin
git log --oneline HEAD..origin/main
git pull --ff-only origin main

# Construir sin reemplazar todavía los servicios activos.
docker compose build backend frontend

# Ejecutar migración aditiva y verificarla usando la imagen nueva.
docker compose run --rm backend python -c 'from api.db import run_migrations; run_migrations()'
docker compose run --rm backend python scripts/analytics_schema_check.py

# Activar las imágenes nuevas.
docker compose up -d backend frontend
docker compose ps
docker compose logs --tail=100 backend
```

La verificación de esquema debe devolver `"ok": true`. Las tablas históricas aparecen como opcionales y pueden estar ausentes o vacías en este primer despliegue.

## 4. Smoke posterior al despliegue

El script solicita usuario y clave de manera interactiva, no imprime token ni contraseña y solo usa endpoints de lectura:

```bash
cd /opt/rrff/deploy
docker compose exec backend python scripts/post_deploy_smoke.py
```

Valida:

- Health y autenticación.
- Dashboard/S&OP y categorías.
- Embarques/PI.
- Compras.
- Maquila y materiales.
- Metadata, overview, ejecutivo y vistas de Analítica.

Luego verificar manualmente en navegador:

1. Dashboard existente.
2. Compras y creación/descarga de PI sin guardar cambios reales.
3. Maquila, materiales y órdenes.
4. Analítica: carga, filtros, rankings y disponibilidad explícita.
5. Exportación XLSX de Analítica.

No interpretar métricas históricas como conciliadas en esta etapa.

## 5. Rollback de aplicación

Si falla esquema, no activar los contenedores nuevos. Si falla después de activarlos:

```bash
cd /opt/rrff/deploy
export ROLLBACK_FILE="$(ls -1t /opt/rrff/data/deploy-backups/code_*.commit | head -n 1)"
export PREVIOUS_COMMIT="$(cat "$ROLLBACK_FILE")"
git switch --detach "$PREVIOUS_COMMIT"
docker compose up -d --build backend frontend
docker compose ps
docker compose logs --tail=100 backend
```

El rollback no elimina tablas nuevas: el código anterior las ignora. Esta es la vía normal y conserva datos posteriores al deploy.

Para volver a intentar más tarde:

```bash
git switch main
git pull --ff-only origin main
```

Restaurar el dump completo solo corresponde a corrupción de datos confirmada y requiere una autorización adicional. Debe restaurarse primero en una base nueva para verificarla; no sobrescribir la base operativa durante un rollback normal.

## 6. Backfill posterior y separado

No ejecutar en el despliegue inicial:

```text
python scripts/analytics_backfill.py --apply
```

El loader operativo tampoco realiza esa carga. Primero se valida funcionalmente el módulo con datos existentes. Después, con autorización específica, se ejecuta dry-run/conciliación en el destino permitido por las guardias. Las protecciones no deben desactivarse ni simularse mediante variables productivas.

## Bloqueadores reales

No hay bloqueadores de código ni conflictos Git conocidos. Antes del despliegue efectivo faltan únicamente:

1. Autorización de merge y push.
2. Árbol limpio en `/opt/rrff/deploy`.
3. Backup PostgreSQL verificado con `pg_restore --list` y SHA-256.
4. Autorización explícita de despliegue.

La conciliación histórica completa deja de ser prerrequisito del despliegue controlado, pero sigue siendo prerrequisito para considerar definitivos los resultados analíticos.

## Evidencia de regresión final

- Suite específica Python 3.11.4: 28/28 (incluye verificación nueva del esquema mínimo sin tablas históricas).
- Frontend: 16/16.
- Build Vite: aprobado, 594 módulos.
- Build Docker backend/frontend: aprobado.
- Suite histórica completa: 104 ejecutados, 4 fallos funcionales y 5 errores de entorno.

Los cuatro fallos de Forecast y los cinco imports que exigen credenciales PostgreSQL coinciden con la línea base ya verificada de `origin/main`; no son regresiones de integración. No se modificaron fórmulas ni pruebas para ocultarlos.
