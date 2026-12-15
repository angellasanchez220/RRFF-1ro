import test from 'node:test';
import assert from 'node:assert/strict';
import * as XLSX from 'xlsx';

import { parsePiWorkbook } from '../utils/piExcel.js';


test('SheetJS 0.20.3 conserva lectura, escritura y parseo de PI tabular', () => {
  const rows = [
    ['PI', 'SKU', 'CODIGO FEMACO', 'PRODUCTO', 'CANTIDAD', 'U/E', 'CAJAS'],
    ['CL0967', '6303983', 'F7410', 'CR MONTAJE PESADO', 1980, 36, 55],
  ];
  const workbook = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(workbook, XLSX.utils.aoa_to_sheet(rows), 'PI');

  const bytes = XLSX.write(workbook, { type: 'buffer', bookType: 'xlsx' });
  const reopened = XLSX.read(bytes, { type: 'buffer', cellDates: true });
  const parsed = parsePiWorkbook(reopened, XLSX, 'CL0967');

  assert.equal(parsed.format, 'TABULAR');
  assert.equal(parsed.items.length, 1);
  assert.deepEqual(
    {
      sku: parsed.items[0].sku,
      codigo_femaco: parsed.items[0].codigo_femaco,
      cantidad: parsed.items[0].cantidad,
      qtty: parsed.items[0].qtty,
      cajas: parsed.items[0].cajas,
    },
    { sku: '6303983', codigo_femaco: 'F7410', cantidad: 1980, qtty: 36, cajas: 55 },
  );
});
