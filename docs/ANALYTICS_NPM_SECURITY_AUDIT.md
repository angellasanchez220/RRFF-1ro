# Analítica — auditoría de seguridad npm

Fecha: 2026-12-15  
Base comparada: `origin/main`  
Rama evaluada: `codex/analytics-bi`

## Resultado ejecutivo

Antes de la corrección, `origin/main` y la rama tenían el mismo `package-lock.json` y, por lo tanto, el mismo resultado: 14 paquetes reportados (1 crítico, 8 altos, 4 moderados y 1 bajo). La única diferencia en `package.json` era el script `test:analytics`; no incorporaba dependencias.

`npm audit --omit=dev` reducía el universo a un solo paquete: `xlsx@0.18.5`, alto y directo. Los otros 13 pertenecían exclusivamente al toolchain de build/lint y no se copiaban al artefacto nginx; el Dockerfile multi-stage solo copia `dist`.

Se ejecutó `npm audit fix` sin `--force`. Todas las correcciones permanecieron dentro de las versiones mayores declaradas. Después se reemplazó `xlsx@0.18.5` por el tarball oficial, fijo y versionado `xlsx@0.20.3`, siguiendo la instalación documentada por SheetJS. El `package-lock.json` registra URL e integridad.

Resultado final:

```text
npm audit --json             0 vulnerabilidades
npm audit --omit=dev --json  0 vulnerabilidades
```

No se usó `npm audit fix --force` ni se realizó una actualización mayor directa.

## Hallazgos y resolución

| Paquete anterior | Severidad npm | Avisos | Tipo y cadena principal | En `origin/main` | En artefacto desplegado | Exposición potencial | Resolución |
|---|---|---|---|---|---|---|---|
| `@babel/core@7.29.0` | Baja | GHSA-4x5r-pxfx-6jf8 | Transitiva: `eslint-plugin-react-hooks → @babel/core` | Sí | No | Lectura local durante tooling con source maps manipulados | `7.29.19` |
| `@eslint/config-array@0.23.5` | Moderada | Hereda `minimatch` | Transitiva: `eslint → @eslint/config-array` | Sí | No | DoS al analizar patrones de lint no confiables | `0.23.7` |
| `baseline-browser-mapping@2.10.29` | Moderada | GHSA-w5vr-8v7q-w6rv | Transitiva: Babel → Browserslist → paquete | Sí | No | Terminación del proceso de build con entrada inválida | `2.11.44` |
| `brace-expansion@5.0.6` | Alta | GHSA-3jxr-9vmj-r5cp, GHSA-mh99-v99m-4gvg, GHSA-rgw5-rvv9-x895, GHSA-q2hr-2g5m-vwhr, GHSA-qhr7-859c-m2p7, GHSA-6j4f-fj2g-mc7p | Transitiva: ESLint → minimatch → paquete | Sí | No | CPU, memoria o stack durante tooling con glob hostil | `5.1.4` |
| `browserslist@4.28.2` | Alta | GHSA-c83g-rgw3-j3cx, GHSA-73wf-gq98-2v4g | Transitiva: Babel → helper targets → paquete | Sí | No | OOM/prototype write durante build con estadísticas manipuladas | `4.29.6` |
| `cross-spawn@7.0.6` | Crítica | GHSA-ghv9-86vm-4v8m, GHSA-m6qr-m48x-3xhh, GHSA-w3gc-668g-rf8f | Transitiva: `eslint → cross-spawn` | Sí | No | Inyección de comandos al ejecutar tooling en Windows con argumentos no confiables | `7.1.2` |
| `eslint@10.3.0` | Moderada | Hereda `minimatch` | Directa de desarrollo | Sí | No | DoS durante lint; no existe en runtime | `10.17.0`, misma major |
| `minimatch@10.2.5` | Moderada | GHSA-g3hv-75wg-m249, GHSA-c859-jr93-m5j4 | Transitiva: ESLint/config-array | Sí | No | Amplificación de glob o escape incorrecto durante tooling | `11.0.13`; transitiva, API no consumida por RRFF |
| `nanoid@3.3.12` | Alta | GHSA-28wg-ghj8-5hjv, GHSA-2v37-7h3g-55p8 | Transitiva: Vite → PostCSS → paquete | Sí | No | Loop con tamaños inválidos durante build | `3.3.20` |
| `postcss@8.5.14` | Alta | GHSA-fxqj-rqcc-2cmp, GHSA-r28c-9q8g-f849 | Transitiva: `vite → postcss` | Sí | No | Lectura de source maps locales al construir CSS hostil | `8.5.35` |
| `source-map-js@1.2.1` | Alta | GHSA-68fv-2mgg-jv7q | Transitiva: Vite → PostCSS → paquete | Sí | No | DoS del event loop procesando source maps hostiles | `1.3.0` |
| `vite@8.0.12` | Alta | GHSA-v6wh-96g9-6wx3, GHSA-698v-4r3x-3vcv, GHSA-r825-w8mm-5pxw, GHSA-587h-7wmj-h5pm, GHSA-9jrq-w75r-8gcw, GHSA-rq7h-c2jc-7f22, GHSA-fx2h-pf6j-xcff | Directa de desarrollo | Sí | No; solo genera `dist` | Servidor dev/editor y acceso a archivos, principalmente en Windows | `8.4.4`, misma major |
| `xlsx@0.18.5` | Alta | GHSA-4r6h-8v6p-xvw6, GHSA-5pgg-2g8v-p4x9 | Directa de producción | Sí | Sí, embebida en JS | Prototype pollution/ReDoS al leer Excel PI suministrado por usuario autenticado | Tarball oficial `0.20.3`; prueba de roundtrip PI agregada |
| `zod@4.4.3` | Alta | GHSA-mrhx-c7xc-m3w5 | Transitiva: `eslint-plugin-react-hooks → zod` | Sí | No | Memoria durante validación de colecciones enormes en tooling | `4.6.7` |

## Compatibilidad y pruebas

- Vite y ESLint conservaron sus versiones mayores.
- SheetJS conserva el nombre de módulo `xlsx` y las APIs usadas: `read`, `write`, `writeFile`, `utils.book_new`, `utils.aoa_to_sheet`, `utils.json_to_sheet`, `utils.sheet_to_json` y `utils.book_append_sheet`.
- Se agregó una prueba que crea, serializa, reabre y analiza una PI tabular con `xlsx@0.20.3`.
- `npm run test:analytics`: 16/16.
- `npm run build`: aprobado, 594 módulos.
- Permanece la advertencia preexistente del chunk principal mayor a 500 kB; no es una vulnerabilidad.

Referencias de distribución:

- https://docs.sheetjs.com/docs/getting-started/installation/nodejs/
- https://cdn.sheetjs.com/

## Decisión

Los hallazgos npm ya no constituyen un bloqueador según `npm audit`. El lockfile debe revisarse nuevamente inmediatamente antes de un release porque la base de avisos cambia con el tiempo. El veredicto global continúa NO-GO por falta de conciliación con backup y RAW reales.
