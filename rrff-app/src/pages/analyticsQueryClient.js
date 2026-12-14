const DEFAULT_TTL_MS = 30_000;
const RETRYABLE_STATUS = new Set([429, 502, 503, 504]);

function clone(value) {
  if (value == null) return value;
  return globalThis.structuredClone ? globalThis.structuredClone(value) : JSON.parse(JSON.stringify(value));
}

export function stableNormalize(value) {
  if (Array.isArray(value)) {
    const normalized = value.map(stableNormalize);
    return normalized.every(item => ['string', 'number', 'boolean'].includes(typeof item))
      ? normalized.sort((a, b) => String(a).localeCompare(String(b), 'es', { numeric: true }))
      : normalized;
  }
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, stableNormalize(value[key])]));
  }
  return value;
}

export function authFingerprint(token = '') {
  let hash = 2166136261;
  for (let index = 0; index < token.length; index += 1) {
    hash ^= token.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return `${token.length}:${(hash >>> 0).toString(16)}`;
}

export function buildAnalyticsCacheKey({ method, url, body, token, dataVersion }) {
  return JSON.stringify(stableNormalize({ method, url, body, auth: authFingerprint(token), dataVersion }));
}

function withAbort(promise, signal) {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(new DOMException('Consulta cancelada', 'AbortError'));
  return new Promise((resolve, reject) => {
    const cancel = () => reject(new DOMException('Consulta cancelada', 'AbortError'));
    signal.addEventListener('abort', cancel, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener('abort', cancel));
  });
}

export class AnalyticsQueryClient {
  constructor({ fetchImpl = null, ttlMs = DEFAULT_TTL_MS, now = () => Date.now() } = {}) {
    this.fetchImpl = fetchImpl || globalThis.fetch?.bind(globalThis);
    this.ttlMs = ttlMs;
    this.now = now;
    this.entries = new Map();
    this.dataVersion = 'unknown';
  }

  cleanup() {
    const now = this.now();
    for (const [key, entry] of this.entries) {
      if (entry.state === 'ready' && entry.expiresAt <= now) this.entries.delete(key);
    }
  }

  invalidate(predicate = null) {
    for (const [key, entry] of this.entries) {
      if (!predicate || predicate(entry.meta)) {
        entry.controller?.abort();
        this.entries.delete(key);
      }
    }
  }

  async request({ method = 'GET', url, body = null, token = '', signal, blob = false,
    cache = !blob, ttlMs = this.ttlMs, retries = 1, dataVersion = this.dataVersion }) {
    this.cleanup();
    const normalizedBody = body == null ? null : stableNormalize(body);
    const key = buildAnalyticsCacheKey({ method, url, body: normalizedBody, token, dataVersion });
    const existing = cache ? this.entries.get(key) : null;
    if (existing?.state === 'pending') return withAbort(existing.promise.then(clone), signal);
    if (existing?.state === 'ready' && existing.expiresAt > this.now()) return clone(existing.value);

    const controller = new AbortController();
    const execute = async attempt => {
      try {
        const response = await this.fetchImpl(url, {
          method,
          signal: controller.signal,
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
          ...(normalizedBody == null ? {} : { body: JSON.stringify(normalizedBody) }),
        });
        if (!response.ok) {
          if (attempt < retries && RETRYABLE_STATUS.has(response.status)) return execute(attempt + 1);
          const payload = await response.json().catch(() => ({}));
          const error = new Error(payload.detail || `Error de Analítica (HTTP ${response.status})`);
          error.retryable = RETRYABLE_STATUS.has(response.status);
          throw error;
        }
        const receivedVersion = response.headers?.get?.('x-analytics-data-version');
        if (receivedVersion && this.dataVersion !== 'unknown' && receivedVersion !== this.dataVersion) this.invalidate();
        if (receivedVersion) this.dataVersion = receivedVersion;
        return blob ? response.blob() : response.json();
      } catch (error) {
        if (attempt < retries && error?.name !== 'AbortError' && error?.retryable !== false) return execute(attempt + 1);
        throw error;
      }
    };

    const promise = execute(0).then(value => {
      if (cache) this.entries.set(key, { state: 'ready', value: clone(value), expiresAt: this.now() + ttlMs,
        meta: { method, url, body: normalizedBody, dataVersion } });
      return value;
    }).catch(error => {
      if (this.entries.get(key)?.promise === promise) this.entries.delete(key);
      throw error;
    });
    if (cache) this.entries.set(key, { state: 'pending', promise, controller,
      meta: { method, url, body: normalizedBody, dataVersion } });
    return withAbort(promise.then(clone), signal);
  }
}

export function debounce(callback, waitMs = 250) {
  let timer;
  const debounced = (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => callback(...args), waitMs);
  };
  debounced.cancel = () => clearTimeout(timer);
  return debounced;
}

export const analyticsQueryClient = new AnalyticsQueryClient();
