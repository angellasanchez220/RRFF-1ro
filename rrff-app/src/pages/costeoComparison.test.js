import test from 'node:test';
import assert from 'node:assert/strict';
import { compareDocumentLines } from './costeoComparison.js';

test('muestra el SKU y diferencia sin buscar entre tablas', () => {
  const rows = compareDocumentLines(
    [{ sku: 'A', quantity: 100, boxes: 10, source_row: 9 }, { sku: 'B', quantity: 20, boxes: 2, source_row: 10 }],
    [{ sku: 'A', quantity: 90, boxes: 10, source_row: 11 }, { sku: 'B', quantity: 20, boxes: 2, source_row: 12 }],
  );
  assert.equal(rows[0].sku, 'A');
  assert.equal(rows[0].status, 'Cantidad distinta');
  assert.equal(rows[0].difference, -10);
  assert.deepEqual(rows[0].pl.rows, [9]);
  assert.deepEqual(rows[0].invoice.rows, [11]);
  assert.equal(rows[1].matches, true);
});

test('consolida SKU repetidos y muestra los presentes sólo en un documento', () => {
  const rows = compareDocumentLines(
    [{ sku: 'C', quantity: 5, source_row: 9 }, { sku: 'C', quantity: 7, source_row: 10 }, { sku: 'D', quantity: 4, source_row: 11 }],
    [{ sku: 'C', quantity: 12, source_row: 20 }],
  );
  assert.equal(rows.find(row => row.sku === 'C').matches, true);
  assert.equal(rows.find(row => row.sku === 'D').status, 'Sólo en PL');
});
