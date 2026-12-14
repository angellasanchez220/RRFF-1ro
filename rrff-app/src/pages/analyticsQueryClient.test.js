import test from 'node:test';
import assert from 'node:assert/strict';
import { AnalyticsQueryClient, authFingerprint, buildAnalyticsCacheKey, debounce, stableNormalize } from './analyticsQueryClient.js';

const response = (payload, status = 200, headers = {}) => ({
  ok: status >= 200 && status < 300, status,
  headers: { get: key => headers[key.toLowerCase()] || null },
  json: async () => payload, blob: async () => new Blob([JSON.stringify(payload)]),
});

test('normaliza objetos y filtros de conjunto para claves equivalentes', () => {
  assert.deepEqual(stableNormalize({ b: ['2', '1'], a: 1 }), { a: 1, b: ['1', '2'] });
  const one = buildAnalyticsCacheKey({ method: 'POST', url: '/ranking', body: { familia: ['B', 'A'] }, token: 'one', dataVersion: 'v1' });
  const two = buildAnalyticsCacheKey({ method: 'POST', url: '/ranking', body: { familia: ['A', 'B'] }, token: 'one', dataVersion: 'v1' });
  assert.equal(one, two);
  assert.notEqual(authFingerprint('one'), authFingerprint('two'));
});

test('deduplica solicitudes y entrega copias independientes', async () => {
  let calls = 0;
  const client = new AnalyticsQueryClient({ fetchImpl: async () => { calls += 1; await new Promise(r => setTimeout(r, 5)); return response({ items: [{ id: 1 }] }); } });
  const request = { method: 'POST', url: '/ranking', body: { familia: ['CR'] }, token: 'u1' };
  const [first, second] = await Promise.all([client.request(request), client.request(request)]);
  first.items[0].id = 99;
  assert.equal(calls, 1);
  assert.equal(second.items[0].id, 1);
  assert.equal((await client.request(request)).items[0].id, 1);
});

test('separa usuarios, expira TTL e invalida por recurso', async () => {
  let now = 0, calls = 0;
  const client = new AnalyticsQueryClient({ now: () => now, ttlMs: 10, fetchImpl: async () => response({ call: ++calls }) });
  const base = { url: '/series', token: 'user-a' };
  assert.equal((await client.request(base)).call, 1);
  assert.equal((await client.request({ ...base, token: 'user-b' })).call, 2);
  now = 11;
  assert.equal((await client.request(base)).call, 3);
  client.invalidate(meta => meta.url.includes('series'));
  assert.equal((await client.request(base)).call, 4);
});

test('reintenta errores transitorios, no reintenta 400 y permite cancelar consumidor', async () => {
  let calls = 0;
  const client = new AnalyticsQueryClient({ fetchImpl: async () => (++calls === 1 ? response({}, 503) : response({ ok: true })) });
  assert.equal((await client.request({ url: '/quality' })).ok, true);
  assert.equal(calls, 2);
  let badCalls = 0;
  const bad = new AnalyticsQueryClient({ fetchImpl: async () => { badCalls += 1; return response({ detail: 'inválido' }, 400); } });
  await assert.rejects(bad.request({ url: '/bad' }), /inválido/);
  assert.equal(badCalls, 1);
  const slow = new AnalyticsQueryClient({ fetchImpl: async () => { await new Promise(r => setTimeout(r, 20)); return response({ ok: true }); } });
  const controller = new AbortController();
  const pending = slow.request({ url: '/slow', signal: controller.signal });
  controller.abort();
  await assert.rejects(pending, error => error.name === 'AbortError');
});

test('debounce conserva solo la última actualización', async () => {
  const values = [], fn = debounce(value => values.push(value), 5);
  fn(1); fn(2); fn(3);
  await new Promise(r => setTimeout(r, 15));
  assert.deepEqual(values, [3]);
});
