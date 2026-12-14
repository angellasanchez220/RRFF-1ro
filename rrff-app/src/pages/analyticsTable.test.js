import test from 'node:test';
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { prepareTableRows } from './analyticsTable.js';

test('filtra, ordena y pagina sin recalcular participaciones', () => {
  const result = prepareTableRows([{ id: '10', name: 'Beta' }, { id: '2', name: 'Alfa' }],
    { search: 'a', sortKey: 'id', pageSize: 1 });
  assert.equal(result.totalCount, 2);
  assert.equal(result.filteredCount, 2);
  assert.equal(result.visible[0].id, '2');
  assert.equal(result.pages, 2);
});

for (const size of [100, 1_000, 10_000]) {
  test(`volumen de tabla ${size.toLocaleString('es-CL')} filas`, () => {
    const rows = Array.from({ length: size }, (_, index) => ({ id: `SKU-${size-index}`, name: `Producto ${index}`, value: index }));
    const started = performance.now();
    const result = prepareTableRows(rows, { search: 'producto', sortKey: 'id', page: 10, pageSize: 50 });
    const elapsedMs = performance.now() - started;
    assert.equal(result.filteredCount, size);
    assert.equal(result.visible.length, 50);
    assert.ok(elapsedMs < 1_000, `procesamiento tardó ${elapsedMs.toFixed(1)} ms`);
  });
}
