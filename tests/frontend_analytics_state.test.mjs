import test from 'node:test';
import assert from 'node:assert/strict';
import { buildGlobalFilters, updateCardConfig } from '../rrff-app/src/pages/analyticsState.js';

test('global filters preserve dates and make selectors multivalue', () => {
  assert.deepEqual(buildGlobalFilters({familia:'CR',tienda:'T1',desde:'2026-01-01',hasta:''}),
    {familia:['CR'],tienda:['T1'],desde:'2026-01-01'});
});

test('card updates are immutable and independent', () => {
  const cardA={metric:'sell_out_clp',limit:20};
  const cardB={metric:'sell_in_unidades',limit:10};
  const changed=updateCardConfig(cardA,'limit',50);
  assert.equal(cardA.limit,20); assert.equal(changed.limit,50); assert.equal(cardB.limit,10);
});
