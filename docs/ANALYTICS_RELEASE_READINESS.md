# Analítica - Release Readiness (Fase 5B)

Fecha de evaluación: 2026-12-15
Rama: `codex/analytics-bi`  
Base comparada: `origin/main`  
Alcance ejecutado: Fase 5A técnica, aislada y sin acceso a producción.

## Veredicto

**GO CONDICIONADO para despliegue controlado; resultados analíticos provisionales.** La rama es un fast-forward limpio sobre `origin/main`, el esquema es aditivo y existe rollback de aplicación. El despliegue exige autorización y backup PostgreSQL verificado. La validación funcional y conciliación se aceptan después del despliegue; hasta completarlas, las métricas históricas no se consideran definitivas.

## Estado de Fase 5B

| Entregable | Estado | Evidencia |
|---|---|---|
| Compose aislado | PASS técnico | PostgreSQL 15.10, Python 3.11.4, Node 22/nginx; puertos loopback y volumen propio. Configuración, build de ambas imágenes y arranque temporal de PostgreSQL aprobados. |
| Credenciales/variables aisladas | PREPARED | `.env.example` sin secretos; `.env.staging`, backup, RAW y evidencia excluidos de Git. |
| Guardia anti-producción | PASS técnico | Verifica entorno, flag, host, nombre de base y marca interna PostgreSQL. Casos permitido/bloqueados cubiertos por tests. |
| Backup autorizado | PREPARED / NOT RUN | Script exige `-Authorized`, variables `PG*` y `PGPASSFILE`; no contiene destino ni contraseña. |
| Restauración | PREPARED / NOT RUN | Verifica formato con `pg_restore --list` y exige esquema público vacío. |
| Inventario RAW | COMPLETE | Matriz de fuentes, columnas, periodos, obligatoriedad y destino en `ANALYTICS_STAGING_SETUP.md`. |
| Conciliación multidimensional | PASS técnico / NOT RUN real | Compara global y por periodo, SKU, tienda y canal. Prueba detecta diferencias compensadas. |
| Auditoría PostgreSQL | PREPARED / NOT RUN | Versión, esquemas, extensiones, conteos y huérfanos respecto de maestra. |
| Datos históricos conciliados | DEFERRED | Se acepta validarlos después del despliegue controlado; resultados provisionales hasta entonces. |
| Validación funcional productiva | DEFERRED | Se ejecutará mediante smoke y revisión manual inmediatamente después del despliegue. |

El arranque vacío confirmó PostgreSQL 15.10, esquemas `public`/`staging_control`, extensión `plpgsql` y lectura válida de la marca interna. Los contenedores fueron detenidos sin aplicar migraciones ni cargar datos. En ese momento el build informó 14 vulnerabilidades npm preexistentes; la auditoría y resolución posterior se registran a continuación.

## Auditoría npm posterior

La comparación confirmó que `origin/main` y el commit `ac702d4` compartían exactamente el mismo `package-lock.json`; las 14 vulnerabilidades eran preexistentes. Trece correspondían exclusivamente a dependencias de desarrollo. La única dependencia afectada presente en el bundle era `xlsx@0.18.5`, utilizada para leer y generar PI.

Se aplicaron correcciones compatibles sin `--force`: Vite 8.4.4, ESLint 10.17.0 y transitivas corregidas. SheetJS se actualizó al tarball oficial fijo `0.20.3`; se agregó una prueba de creación, serialización, reapertura y parseo de PI. Resultado: `npm audit` y `npm audit --omit=dev` reportan 0 vulnerabilidades, 16/16 pruebas frontend pasan y el build de 594 módulos finaliza correctamente. Detalle completo: `docs/ANALYTICS_NPM_SECURITY_AUDIT.md`.

## Reconciliación del conteo Python

No se eliminó ni deshabilitó ninguna prueba. Los conteos correspondían a subconjuntos distintos:

- Fase 5A: 23 pruebas anteriores a staging.
- Informe 20/20 de Fase 5B: comando parcial que omitió 5 pruebas de `test_analytics_advanced` y 2 de `test_analytics_transformer`, mientras incluía 3 nuevas de staging y 1 nueva de conciliación.
- Suite específica preintegración: 27/27 en Python 3.11.4. La integración agrega una prueba del esquema mínimo; total final 28/28.

Comando ejecutado:

```text
python -m unittest tests.test_analytics_advanced tests.test_analytics_backfill tests.test_analytics_reconcile tests.test_analytics_service tests.test_analytics_staging tests.test_analytics_transformer tests.test_analytics_views -v
```

La guía de adquisición autorizada, fecha de corte, restauración y responsabilidades está en `docs/ANALYTICS_DATA_ACQUISITION_RUNBOOK.md`.

| Área | Estado | Severidad | Evidencia / decisión |
|---|---|---:|---|
| Caché global y carreras | PASS | P0 | Claves normalizadas, contexto de autenticación y versión de datos; deduplicación, TTL, limpieza, invalidación, reintento acotado y cancelación de consumidor. 5 pruebas Node específicas. |
| Aislamiento entre usuarios | PASS técnico | P0 | La clave no guarda el token, pero incluye una huella estable; vistas consultan y mutan siempre por `username`. Prueba real multiusuario en PostgreSQL: BLOCKED. |
| Build frontend | PASS | P0 | Vite completó 594 módulos. Advertencia no bloqueante: chunk principal de 1.449 MB (406 KB gzip). |
| Regresión equivalente | PASS sin regresión nueva | P0 | Ejecución final: 104 tests, 4 fallos + 5 errores; son los mismos fallos históricos ya reproducidos en `origin/main`. |
| Pruebas específicas Analítica Python | PASS | P0 | 23/23 con `unittest`. |
| Pruebas específicas frontend | PASS | P0 | 15/15 con `node --test`. |
| XLSX real | PASS | P1 | Paquete ZIP íntegro, hojas `Datos` y `Metadata`, valores numéricos tipados, filtros y metadatos preservados. |
| PNG real | PASS | P1 | Exportación a doble escala inspeccionada; se corrigió recorte de ejes mediante `viewBox` con margen. |
| PDF real | PASS | P1 | A4, 3 páginas, gráficos completos, tarjetas sin cortes y numeración 1/3-3/3. Se corrigió el shell de 100vh que truncaba el informe. |
| Responsive | PASS con fixtures | P1 | 1440x900, 1280x720 y 390x844, sin overflow horizontal. La página ahora posee scroll interno dentro del shell. |
| Tablas 100/1.000/10.000 | PASS | P1 | 2,2 ms / 10,4 ms / 73,7 ms en la ejecución final; límite de prueba 1.000 ms. |
| Persistencia y permisos reales | POST-DEPLOY | P1 | Se validará con usuarios autorizados durante smoke; no bloquea el despliegue con backup. |
| Migraciones y rollback reales | READY | P0 | Migración aditiva, verificación de esquema y rollback de código documentados; falta ejecutarlos con autorización. |
| Backfill y conciliación RAW | DEFERRED | P1 | Separado del deploy inicial y protegido. No se consideran definitivas las métricas hasta ejecutarlo. |
| Reglas comerciales con datos reales | POST-DEPLOY | P1 | No se afirma conciliación; se acepta validación posterior controlada. |
| Lint global histórico | FAIL preexistente | P2 | ESLint global reporta 34 errores y 1 warning en módulos ajenos a Analítica. El lint acotado de Analítica pasa. |
| Python local | FAIL de entorno | P2 | El host tiene Python 3.14.2; producción declara 3.11.4. `pytest` completo sufrió un fallo nativo de `greenlet`; `unittest` permitió la comparación equivalente. |

## Cambios de estabilización

### Consultas y estado

- `analyticsQueryClient.js` centraliza las consultas de tarjetas.
- Las claves ordenan objetos y filtros de conjunto, incorporan método, URL, cuerpo, huella de autenticación y versión de datos.
- Respuestas equivalentes reutilizan caché sin compartir objetos mutables.
- Solicitudes simultáneas se deduplican.
- TTL predeterminado: 30 segundos; hay limpieza de expirados e invalidación explícita.
- Solo se reintentan errores de red o HTTP 429/502/503/504; los 4xx funcionales no se reintentan.
- Una cancelación de consumidor no cancela una solicitud compartida; una invalidación sí aborta la entrada subyacente.
- Se corrigieron dos carreras detectadas por validación real: invocación desacoplada de `window.fetch` y auto-cancelación del primer montaje bajo React.

### Seguridad

- Las rutas de Analítica heredan `require_authenticated` desde el router principal.
- Los IDs de vistas deben ser UUID válidos.
- Los nombres vacíos después de `strip()` se rechazan.
- La validación de configuraciones detecta datasets comerciales incrustados también en niveles anidados.
- CRUD de vistas mantiene `id + username` en lectura/escritura/borrado.
- No se registran ni persisten tokens completos en claves de caché.
- No se detectó construcción SQL desde parámetros libres en las rutas auditadas; nombres de tablas provienen de registros internos.

### Backfill seguro

`scripts/analytics_backfill.py` continúa en dry-run por defecto y ahora informa ruta/tamaño de fuente, columnas, SKU distintos, claves nulas, periodos, duplicados y totales numéricos. `--apply` se niega salvo que exista `ANALYTICS_ISOLATED_DB=1`. Esa variable es una barrera adicional, no una autorización para producción.

## Regresión histórica

La comparación se ejecutó con el mismo intérprete, dependencias y comando:

```text
python -m unittest discover -s tests -v
```

| Resultado | `origin/main` | `codex/analytics-bi` |
|---|---:|---:|
| Ejecutados | 74 | 104 |
| Fallos funcionales | 4 | 4 |
| Errores de entorno | 5 | 5 |

Fallos funcionales idénticos y preexistentes:

1. `test_02_recent_trend_on_step_change`: ventana 32, esperaba 6/12/18.
2. `test_05_holt_non_seasonal`: predicción `None`.
3. `test_08_window_12m_beats_full_history`: ventana 36, esperaba <=18.
4. `test_6_sku_6_a_11_meses`: `no_sellout_data_found`, esperaba motivo de familia insuficiente o hueco.

Errores idénticos y preexistentes: cinco módulos históricos importan `api.db` sin `DATABASE_URL`/`DB_PASS`. No se inventó una conexión para hacerlos pasar.

## Validación de artefactos

- PNG: se ejecutó el botón real de la tarjeta y se inspeccionó la imagen resultante.
- PDF: se imprimió el dashboard con Chromium/Edge, se inspeccionó con `pdfinfo`, se renderizaron sus 3 páginas mediante Poppler y se revisaron visualmente.
- XLSX: se generó mediante `AnalyticsService.export_xlsx`, se verificó la integridad ZIP y se reabrió con `openpyxl` en modo lectura.
- Fixtures: `scripts/dev_analytics_fixture_server.py`; no accede a PostgreSQL.
- La validación mediante navegador integrado no pudo alcanzar el `localhost` del sandbox. La validación efectiva se hizo con Edge headless contra un fixture local del host y produjo cero errores de consola.

## Procedimiento de Fase 5B (preparado, no ejecutado con datos reales)

Prerequisitos obligatorios:

1. Copiar `deploy/staging/.env.example`, cambiar secretos y crear PostgreSQL temporal mediante Compose, sin conectividad hacia producción.
2. Restaurar un backup anonimizado o autorizado y registrar checksum, fecha y origen.
3. Copiar RAW a un directorio aislado de solo lectura y registrar checksums.
4. Verificar que host, puerto y nombre de base no correspondan a producción.
5. Ejecutar migraciones aditivas y capturar esquema antes/después.
6. Ejecutar dry-run y revisar duplicados, nulos, periodos, totales y volumen.
7. Solo después: definir `ANALYTICS_ISOLATED_DB=1` y ejecutar `--apply`.
8. Repetir el apply para demostrar idempotencia.
9. Ejecutar `analytics_reconcile.py` y conciliar por fuente, periodo, SKU, tienda, canal y métrica.
10. Ejecutar auditoría de compras, PI, maquila, relaciones y duplicidades; luego los flujos funcionales.
11. Conservar evidencia y retirar la instancia mediante un procedimiento autorizado; no hay borrado automático en los scripts.

Los comandos exactos, requisitos administrativos y matriz RAW están en `docs/ANALYTICS_STAGING_SETUP.md`.

## Plan futuro de despliegue y rollback

No ejecutado en esta fase.

Orden propuesto:

1. Backup PostgreSQL y verificación de restauración.
2. Desplegar backend compatible con migraciones aditivas.
3. Ejecutar smoke tests de autenticación, metadata, ranking, vistas y exportaciones.
4. Desplegar frontend.
5. Invalidar caché cliente mediante nueva versión de datos/asset.
6. Observar errores HTTP, latencia p95, uso de memoria y tamaño de respuestas.
7. Ejecutar backfill únicamente como tarea separada y reversible.

Rollback:

- Revertir frontend al asset anterior.
- Revertir backend al contenedor anterior; las columnas/tablas aditivas pueden permanecer sin uso.
- No eliminar tablas durante el rollback de aplicación.
- Si un backfill aislado o autorizado fuera incorrecto, restaurar el backup verificado o revertir por las claves naturales registradas; nunca usar un borrado amplio improvisado.

## Pendientes priorizados

- **P0:** obtener y verificar backup PostgreSQL inmediatamente antes del despliegue autorizado.
- **P0:** ejecutar migración, verificación de esquema y smoke sin fallos.
- **P1:** probar permisos de vistas con dos usuarios autorizados y cierre/reapertura de sesión después del deploy.
- **P1:** medir endpoints con volúmenes representativos y registrar p50/p95/p99 de backend.
- **P1:** agregar virtualización solo si la medición DOM real supera el presupuesto; 10.000 filas de preparación pura no la justifican por sí solas.
- **P2:** dividir el chunk principal mediante rutas/importaciones realmente diferidas.
- **P2:** sanear los errores históricos de ESLint en una iniciativa separada.
- **P2:** normalizar el harness histórico para que importar rutas no exija credenciales de base.

## Criterio de salida

Fase 5A: **PASS con limitaciones documentadas**.  
Fase 5B preparación técnica: **PASS**.
Validación histórica con datos reales: **DEFERRED / resultados provisionales**.
Despliegue controlado: **GO CONDICIONADO** a autorización, backup verificado, migración y smoke.
