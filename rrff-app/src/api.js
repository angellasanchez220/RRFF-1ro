// src/api.js — Cliente HTTP centralizado RRFF Soft v2.1

export function getBaseApiUrl() {
  // 1. Override manual en localStorage si el usuario o admin lo configuró
  const localOverride = typeof localStorage !== 'undefined' ? localStorage.getItem('rrff_api_url') : null;
  if (localOverride && localOverride.trim()) {
    const clean = localOverride.trim().replace(/\/+$/, '');
    return clean.endsWith('/api') ? clean : `${clean}/api`;
  }

  // 2. Variable de entorno Vite (inyectada en build por Render Blueprint o .env)
  const envUrl = import.meta.env.VITE_API_URL ? String(import.meta.env.VITE_API_URL).trim() : '';
  if (envUrl) {
    const clean = envUrl.replace(/\/+$/, '');
    const withProto = clean.startsWith('http://') || clean.startsWith('https://') ? clean : `https://${clean}`;
    return withProto.endsWith('/api') ? withProto : `${withProto}/api`;
  }

  // 3. Servidor de Producción / VPS / Dominio Propio (ej. http://217.71.200.221 o dominio)
  // Cuando se accede desde una IP o dominio que NO sea localhost ni Render,
  // el backend está en el mismo host bajo la ruta /api (proxy de Nginx / Docker).
  if (typeof window !== 'undefined') {
    const host = window.location.hostname;
    if (host && host !== 'localhost' && host !== '127.0.0.1' && !host.includes('onrender.com')) {
      return `${window.location.origin}/api`;
    }
  }

  // 4. Autodescubrimiento en Render
  if (typeof window !== 'undefined' && window.location.hostname.includes('onrender.com')) {
    const host = window.location.hostname;
    if (host.includes('rrff-frontend')) {
      const apiHost = host.replace('rrff-frontend', 'rrff-api');
      return `https://${apiHost}/api`;
    }
    if (host.includes('frontend')) {
      const apiHost = host.replace('frontend', 'api');
      return `https://${apiHost}/api`;
    }
    return `${window.location.origin}/api`;
  }

  // 5. Entorno de desarrollo local por defecto
  return 'http://localhost:8000/api';
}

export function setCustomApiUrl(url) {
  if (!url || !url.trim()) {
    localStorage.removeItem('rrff_api_url');
  } else {
    let clean = url.trim().replace(/\/+$/, '');
    if (!clean.startsWith('http://') && !clean.startsWith('https://')) {
      clean = `https://${clean}`;
    }
    localStorage.setItem('rrff_api_url', clean);
  }
  BASE = getBaseApiUrl();
}

let BASE = getBaseApiUrl();

async function handleResponseJson(res, defaultErrorMsg = 'Error en el servidor') {
  const text = await res.text();
  let data = null;
  try {
    data = JSON.parse(text);
  } catch (err) {
    if (text.trim().startsWith('<') || (res.headers.get('content-type') || '').includes('text/html')) {
      const targetUrl = res.url || BASE;
      if (res.status === 404) {
        throw new Error(`Endpoint API no encontrado (404 en ${targetUrl}).`);
      }
      if (res.status === 502 || res.status === 503 || res.status === 504) {
        throw new Error(`El servidor backend (${targetUrl}) no responde (HTTP ${res.status}). Verifica el contenedor o URL.`);
      }
      throw new Error(`El servidor respondió con HTML en lugar de JSON (HTTP ${res.status} en ${targetUrl}).`);
    }
    throw new Error(text.slice(0, 150) || defaultErrorMsg);
  }

  if (!res.ok) {
    const detail = data?.detail;
    const messages = Array.isArray(detail) ? detail.map(entry => {
      if (typeof entry === 'string') return entry;
      if (typeof entry?.msg !== 'string') return '';
      const location = Array.isArray(entry.loc) ? entry.loc.slice(1) : [];
      const path = location.map(part => typeof part === 'number' ? `fila ${part + 1}` : part).join(' · ');
      return path ? `${path}: ${entry.msg}` : entry.msg;
    }).filter(Boolean).join('; ') : detail?.message || detail?.msg;
    const message = typeof detail === 'string' ? detail : messages;
    throw new Error(typeof message === 'string' && message.trim() ? message : defaultErrorMsg);
  }
  return data;
}

export function getToken() {
  return localStorage.getItem('rrff_token') || '';
}

export function getPermisos() {
  try {
    return JSON.parse(localStorage.getItem('rrff_permisos') || '{}');
  } catch { return {}; }
}

function authHeaders() {
  return {
    'Content-Type': 'application/json',
    'Authorization': `Bearer ${getToken()}`,
  };
}

function authOnlyHeaders() {
  return { 'Authorization': `Bearer ${getToken()}` };
}

export async function fetchCosteoSummary() {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/summary`, { headers: authHeaders() }), 'No fue posible cargar Costeo');
}

export async function fetchCosteoOperations(params = {}) {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value));
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations?${query}`, { headers: authHeaders() }), 'No fue posible cargar los costeos');
}

export async function fetchCosteoOperation(id) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}`, { headers: authHeaders() }), 'No fue posible cargar el costeo');
}

export async function deleteCosteoOperation(id) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}`, {
    method: 'DELETE', headers: authHeaders(),
  }), 'No fue posible eliminar el costeo');
}

export async function fetchCosteoLines(id, source = '') {
  const query = source ? `?source=${encodeURIComponent(source)}` : '';
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}/lines${query}`, { headers: authHeaders() }), 'No fue posible cargar las líneas del costeo');
}

export async function correctCosteoLine(operationId, lineId, field, value, reason = 'Corrección durante revisión del cruce') {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${operationId}/lines/${lineId}`, {
    method: 'PATCH', headers: authHeaders(), body: JSON.stringify({ campo: field, valor: value, motivo: reason }),
  }), 'No fue posible corregir la línea importada');
}

export async function previewCosteoDocuments(pl, invoice) {
  const form = new FormData(); form.append('packing_list', pl); form.append('invoice', invoice);
  return handleResponseJson(await apiFetch(`${BASE}/costeo/preview`, { method: 'POST', headers: authOnlyHeaders(), body: form }), 'No fue posible interpretar los documentos');
}

export async function previewCosteoBatch(file, onProgress = () => {}) {
  const chunkSize = 256 * 1024;
  if (!file.size || file.size > 100 * 1024 * 1024) throw new Error('El ZIP debe tener entre 1 byte y 100 MB.');
  const uploadId = crypto.randomUUID().replaceAll('-', '');
  const total = Math.ceil(file.size / chunkSize);
  for (let index = 0; index < total; index += 1) {
    const chunk = file.slice(index * chunkSize, Math.min(file.size, (index + 1) * chunkSize));
    await handleResponseJson(await apiFetch(`${BASE}/costeo/batch/chunks/${uploadId}/part/${index}?total=${total}`, {
      method: 'POST', headers: { ...authOnlyHeaders(), 'Content-Type': 'application/octet-stream' }, body: chunk,
    }), `No fue posible subir la parte ${index + 1} de ${total}`);
    onProgress(index + 1, total);
  }
  return handleResponseJson(await apiFetch(`${BASE}/costeo/batch/chunks/${uploadId}/complete`, {
    method: 'POST', headers: authHeaders(),
  }), 'No fue posible revisar el ZIP de costeos');
}

export async function inspectCosteoBatchShipment(token, reference) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/batch/${token}/inspect/${encodeURIComponent(reference)}`, {
    headers: authHeaders(),
  }), `No fue posible revisar el envío ${reference}`);
}

export async function importCosteoBatchShipment(token, reference, baseRate, receiptDate) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/batch/${token}/import`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify({ reference, base_rate: baseRate, fecha_recepcion: receiptDate }),
  }), `No fue posible importar el envío ${reference}`);
}

export async function finalizeCosteoBatch(operationIds) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/batch/finalize`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify({ operation_ids: operationIds }),
  }), 'No fue posible calcular los costeos seleccionados');
}

export async function createCosteoOperation(body) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations`, { method: 'POST', headers: authHeaders(), body: JSON.stringify(body) }), 'No fue posible crear el costeo');
}

export async function uploadCosteoDocument(operationId, type, file, blockId = '') {
  const form = new FormData(); form.append('tipo', type); form.append('file', file); if (blockId) form.append('block_id', blockId);
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${operationId}/documents`, { method: 'POST', headers: authOnlyHeaders(), body: form }), 'No fue posible guardar el documento');
}

export async function saveCosteoPayments(id, rows) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}/payments`, { method: 'PUT', headers: authHeaders(), body: JSON.stringify(rows) }), 'No fue posible guardar los pagos');
}

export async function saveCosteoExpenses(id, rows) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}/expenses`, { method: 'PUT', headers: authHeaders(), body: JSON.stringify(rows) }), 'No fue posible guardar los gastos');
}

export async function fetchExpenseCatalog(includeInactive = false) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/expense-catalog?include_inactive=${includeInactive}`, { headers: authHeaders() }), 'No fue posible cargar el catálogo de gastos');
}

export async function createExpenseCatalogItem(body) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/expense-catalog`, { method: 'POST', headers: authHeaders(), body: JSON.stringify(body) }), 'No fue posible crear el concepto');
}

export async function updateExpenseCatalogItem(id, body) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/expense-catalog/${id}`, { method: 'PATCH', headers: authHeaders(), body: JSON.stringify(body) }), 'No fue posible actualizar el concepto');
}

export async function fetchExpenseTemplates(includeInactive = false) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/expense-templates?include_inactive=${includeInactive}`, { headers: authHeaders() }), 'No fue posible cargar las plantillas de gastos');
}

export async function createExpenseTemplate(body) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/expense-templates`, { method: 'POST', headers: authHeaders(), body: JSON.stringify(body) }), 'No fue posible crear la plantilla');
}

export async function updateExpenseTemplate(id, body) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/expense-templates/${id}`, { method: 'PATCH', headers: authHeaders(), body: JSON.stringify(body) }), 'No fue posible actualizar la plantilla');
}

export async function calculateCosteo(id, exchangeRate = null) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}/calculate`, { method: 'POST', headers: authHeaders(), body: JSON.stringify({ exchange_rate: exchangeRate }) }), 'No fue posible calcular el costeo');
}

export async function closeCosteo(id, status) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}/close`, { method: 'POST', headers: authHeaders(), body: JSON.stringify({ estado: status }) }), 'No fue posible cerrar el costeo');
}

export async function fetchCurrentCosts(q = '') {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/costs?q=${encodeURIComponent(q)}`, { headers: authHeaders() }), 'No fue posible cargar los costos');
}

export async function fetchValuedLots(sku = '') {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/lots?sku=${encodeURIComponent(sku)}`, { headers: authHeaders() }), 'No fue posible cargar los lotes');
}

export async function fetchReceivableCosteo(id) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}/receivable`, { headers: authHeaders() }), 'No fue posible cargar las unidades pendientes');
}

export async function createCosteoReceipt(id, body) {
  return handleResponseJson(await apiFetch(`${BASE}/costeo/operations/${id}/receipts`, { method: 'POST', headers: authHeaders(), body: JSON.stringify(body) }), 'No fue posible confirmar la recepción');
}

export async function downloadCosteoXlsx(id) {
  const response = await apiFetch(`${BASE}/costeo/operations/${id}/export.xlsx`, { headers: authOnlyHeaders() });
  if (!response.ok) throw new Error('No fue posible exportar el costeo');
  return response.blob();
}

export async function downloadCosteoCostsXlsx() {
  const response = await apiFetch(`${BASE}/costeo/costs/export.xlsx`, { headers: authOnlyHeaders() });
  if (!response.ok) throw new Error('No fue posible exportar los costos por SKU');
  return response.blob();
}


export async function checkAuth() {
  const res = await fetch(`${BASE}/auth/me`, { headers: authHeaders() });
  if (!res.ok) {
    if (res.status === 401) window.dispatchEvent(new Event('session-expired'));
    throw new Error('No autorizado');
  }
  return handleResponseJson(res, 'No autorizado');
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, options);
  if (res.status === 401) {
    window.dispatchEvent(new Event('session-expired'));
    // Lanzar un error silencioso o controlado
    throw new Error('SESSION_EXPIRED');
  }
  return res;
}

// ── Auth ──────────────────────────────────────────────────────────────────────

export async function login(username, password) {
  let res;
  try {
    res = await fetch(`${BASE}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: (username || '').trim(), password }),
    });
  } catch (netErr) {
    throw new Error(`No se pudo conectar al servidor backend (${BASE}). Revisa si el servicio está activo.`);
  }

  const data = await handleResponseJson(res, 'Usuario o contraseña incorrectos');
  // Persistir sesión
  localStorage.setItem('rrff_token', data.access_token);
  localStorage.setItem('rrff_role', data.role);
  localStorage.setItem('rrff_user', data.username);
  localStorage.setItem('rrff_permisos', JSON.stringify(data.permisos || {}));
  return data;
}

// ── S&OP ─────────────────────────────────────────────────────────────────────

export async function fetchSOP({ includeDiscontinued = false } = {}) {
  const query = includeDiscontinued ? '?include_discontinued=true' : '';
  const res = await fetch(`${BASE}/sop/${query}`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error cargando datos S&OP');
  return res.json();
}

export async function fetchTransito(sku) {
  const res = await fetch(`${BASE}/sop/transito/${sku}`, { headers: authHeaders() });
  if (!res.ok) return { ordenes: [] };
  return res.json();
}

export async function fetchSelectedForecast(sku) {
  const res = await fetch(`${BASE}/sop/forecast/${sku}`, { headers: authHeaders() });
  if (!res.ok) return { available: false, reason: 'error_fetching' };
  return res.json();
}

export async function fetchHoltWintersForecast(sku) {
  return fetchSelectedForecast(sku);
}


export async function fetchObservacion(sku) {
  const res = await fetch(`${BASE}/sop/observacion/${sku}`, { headers: authHeaders() });
  if (!res.ok) return { observacion: '' };
  return res.json();
}

export async function saveObservacion(sku, observacion) {
  const res = await fetch(`${BASE}/sop/observacion/${sku}`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify({ observacion }),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error guardando observación');
  return res.json();
}

// ── Upload ────────────────────────────────────────────────────────────────────

export async function uploadFile(endpoint, file) {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(`${BASE}/upload/${endpoint}`, {
    method: 'POST',
    headers: { 'Authorization': `Bearer ${getToken()}` },
    body: form,
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error en upload');
  return res.json();
}

export async function downloadInventarioBackup() {
  const res = await fetch(`${BASE}/upload/inventario/respaldo`, {
    headers: authHeaders(),
  });
  if (!res.ok) {
    let detail = 'Error descargando el respaldo de inventario';
    try { detail = (await res.json()).detail || detail; } catch { /* respuesta no JSON */ }
    throw new Error(detail);
  }

  const disposition = res.headers.get('Content-Disposition') || '';
  const match = disposition.match(/filename="?([^";]+)"?/i);
  return {
    blob: await res.blob(),
    filename: match?.[1] || `Respaldo_Inventario_${new Date().toISOString().slice(0, 10)}.xlsx`,
  };
}

export async function uploadTransito(file, nombrePedido, etaFecha) {
  const form = new FormData();
  form.append('file', file);
  form.append('nombre_pedido', nombrePedido || '');
  form.append('eta_fecha', etaFecha || '');
  const res = await fetch(`${BASE}/upload/transito`, {
    method: 'POST',
    headers: { 'Authorization': `Bearer ${getToken()}` },
    body: form,
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error subiendo OC');
  return res.json();
}

export async function reprocess() {
  const res = await fetch(`${BASE}/upload/reprocess`, {
    method: 'POST', headers: authHeaders(),
  });
  if (!res.ok) throw new Error('Error reprocesando');
  return res.json();
}

export async function extractShinyapps() {
  const res = await fetch(`${BASE}/upload/extract`, {
    method: 'POST', headers: authHeaders(),
  });
  if (!res.ok) throw new Error('Error extrayendo datos de Matrix');
  return res.json();
}

export async function fetchTaskStatus() {
  const res = await fetch(`${BASE}/upload/task-status`, { headers: authHeaders() });
  if (!res.ok) return {};
  return res.json();
}

// ── Embarques / OCs ───────────────────────────────────────────────────────────

export async function fetchEmbarques() {
  const res = await fetch(`${BASE}/upload/embarques`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error cargando embarques');
  return res.json();
}

export async function marcarAforo(id) {
  const res = await fetch(`${BASE}/upload/embarques/${id}/aforo`, {
    method: 'POST', headers: authHeaders(),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error marcando aforo');
  return res.json();
}

export async function cambiarEta(id, nueva_eta, motivo = '') {
  const res = await fetch(`${BASE}/upload/embarques/${id}/eta`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify({ nueva_eta, motivo }),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error cambiando ETA');
  return res.json();
}

export async function confirmarLlegada(id, fecha_llegada = null) {
  const res = await fetch(`${BASE}/upload/embarques/${id}/llegada`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(fecha_llegada ? { fecha_llegada } : {}),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error confirmando llegada');
  return res.json();
}


export async function marcarAforoOc(nombrePedido) {
  const res = await fetch(`${BASE}/upload/embarques/oc/${encodeURIComponent(nombrePedido)}/aforo`, {
    method: 'POST', headers: authHeaders(),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error marcando aforo OC');
  return res.json();
}

export async function cambiarEtaOc(nombrePedido, nueva_eta, motivo = '') {
  const res = await fetch(`${BASE}/upload/embarques/oc/${encodeURIComponent(nombrePedido)}/eta`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify({ nueva_eta, motivo }),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error cambiando ETA OC');
  return res.json();
}

export async function confirmarLlegadaOc(nombrePedido, fecha_llegada = null) {
  const res = await fetch(`${BASE}/upload/embarques/oc/${encodeURIComponent(nombrePedido)}/llegada`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(fecha_llegada ? { fecha_llegada } : {}),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error confirmando llegada OC');
  return res.json();
}

export async function deleteOc(nombrePedido) {
  const res = await fetch(`${BASE}/upload/embarques/oc/${encodeURIComponent(nombrePedido)}`, {
    method: 'DELETE',
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error borrando OC');
  return res.json();
}

// ── Usuarios (admin) ──────────────────────────────────────────────────────────

export async function fetchUsuarios() {
  const res = await fetch(`${BASE}/auth/usuarios`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error cargando usuarios');
  return res.json();
}

export async function createUsuario(data) {
  const res = await fetch(`${BASE}/auth/usuarios`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error creando usuario');
  return res.json();
}

export async function updateUsuario(username, data) {
  const res = await fetch(`${BASE}/auth/usuarios/${username}`, {
    method: 'PUT', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error actualizando usuario');
  return res.json();
}

export async function deleteUsuario(username) {
  const res = await fetch(`${BASE}/auth/usuarios/${username}`, {
    method: 'DELETE', headers: authHeaders(),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error eliminando usuario');
  return res.json();
}


// ── Maquila ───────────────────────────────────────────────────────────────────

export async function fetchRecetas() {
  const res = await fetch(`${BASE}/maquila/recetas`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error cargando recetas');
  return res.json();
}

export async function downloadMaquilaPlantillaExcel() {
  const res = await fetch(`${BASE}/maquila/recetas/plantilla-excel`, { headers: authHeaders() });
  if (!res.ok) throw new Error('No se pudo descargar la plantilla de Maquila');
  const disposition = res.headers.get('Content-Disposition') || '';
  const match = disposition.match(/filename="?([^";]+)"?/i);
  return {
    blob: await res.blob(),
    filename: match?.[1] || 'Plantilla_Familias_Maquila.xlsx',
  };
}

export async function uploadMaquilaExcel(file) {
  const formData = new FormData();
  formData.append('file', file);
  const headers = authHeaders();
  delete headers['Content-Type'];
  const res = await fetch(`${BASE}/maquila/recetas/importar-excel`, {
    method: 'POST', headers, body: formData,
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error importando familias de Maquila');
  return res.json();
}

export async function fetchRecetaDetail(id) {
  const res = await fetch(`${BASE}/maquila/recetas/${id}`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error cargando detalle de receta');
  return res.json();
}

export async function createReceta(data) {
  const res = await fetch(`${BASE}/maquila/recetas`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error creando receta');
  return res.json();
}

export async function updateReceta(id, data) {
  const res = await fetch(`${BASE}/maquila/recetas/${id}`, {
    method: 'PUT', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error editando receta');
  return res.json();
}

export async function toggleReceta(id, activa) {
  const res = await fetch(`${BASE}/maquila/recetas/${id}/estado`, {
    method: 'PATCH', headers: authHeaders(), body: JSON.stringify({ activa }),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error cambiando estado');
  return res.json();
}

export async function deleteReceta(id) {
  const res = await fetch(`${BASE}/maquila/recetas/${id}`, {
    method: 'DELETE', headers: authHeaders(),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error eliminando receta');
  return res.json();
}

export async function addRecetaTiempo(recetaId, data) {
  const res = await fetch(`${BASE}/maquila/recetas/${recetaId}/tiempos`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error agregando medición de tiempo');
  return res.json();
}

export async function deleteRecetaTiempo(recetaId, tiempoId) {
  const res = await fetch(`${BASE}/maquila/recetas/${recetaId}/tiempos/${tiempoId}`, {
    method: 'DELETE', headers: authHeaders(),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error eliminando medición de tiempo');
  return res.json();
}

// ── Materiales Maquila ────────────────────────────────────────────────────────

export async function fetchMaterialesMaquila({ search = '', categoria = 'ALL', solo_activos = false } = {}) {
  const params = new URLSearchParams();
  if (search) params.append('search', search);
  if (categoria && categoria !== 'ALL') params.append('categoria', categoria);
  if (solo_activos) params.append('solo_activos', 'true');
  const query = params.toString() ? `?${params.toString()}` : '';
  const res = await fetch(`${BASE}/materiales-maquila${query}`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al cargar materiales de maquila');
  return res.json();
}

export async function fetchMaterialMaquilaDetail(id) {
  const res = await fetch(`${BASE}/materiales-maquila/${id}`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al obtener material');
  return res.json();
}

export async function createMaterialMaquila(data) {
  const res = await fetch(`${BASE}/materiales-maquila`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error al crear material');
  return res.json();
}

export async function updateMaterialMaquila(id, data) {
  const res = await fetch(`${BASE}/materiales-maquila/${id}`, {
    method: 'PUT', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error al actualizar material');
  return res.json();
}

export async function deleteMaterialMaquila(id) {
  const res = await fetch(`${BASE}/materiales-maquila/${id}`, {
    method: 'DELETE', headers: authHeaders(),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error al eliminar material');
  return res.json();
}

export async function uploadInventarioMateriales(file) {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(`${BASE}/materiales-maquila/upload-inventario`, {
    method: 'POST',
    headers: { 'Authorization': `Bearer ${getToken()}` },
    body: form,
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error al subir archivo de inventario');
  return res.json();
}

export async function downloadPlantillaMaterialesExcel() {
  const res = await fetch(`${BASE}/materiales-maquila/plantilla-excel`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al descargar plantilla');
  const disposition = res.headers.get('Content-Disposition') || '';
  const match = disposition.match(/filename="?([^";]+)"?/i);
  return {
    blob: await res.blob(),
    filename: match?.[1] || 'Plantilla_Inventario_Materiales_Maquila.xlsx',
  };
}

export async function downloadExportMaterialesExcel() {
  const res = await fetch(`${BASE}/materiales-maquila/export-excel`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al exportar inventario de materiales');
  const blob = await res.blob();
  return { blob, filename: 'Materiales_Maquila_Inventario.xlsx' };
}



// ── Órdenes Maquila ──────────────────────────────────────────────────────────

export async function importarOrdenMaquila(file) {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(`${BASE}/maquila/ordenes/importar`, {
    method: 'POST',
    headers: { 'Authorization': `Bearer ${getToken()}` },
    body: form,
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error al importar OC');
  return res.json();
}

export async function guardarOrdenMaquila(data) {
  const res = await fetch(`${BASE}/maquila/ordenes`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error guardando OC');
  return res.json();
}

export async function fetchOrdenesMaquila() {
  const res = await fetch(`${BASE}/maquila/ordenes`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error cargando listado de órdenes');
  return res.json();
}

export async function fetchOrdenMaquilaById(id) {
  const res = await fetch(`${BASE}/maquila/ordenes/${id}`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error cargando detalle de la orden');
  return res.json();
}

export async function recalcularOrdenMaquila(id) {
  const res = await fetch(`${BASE}/maquila/ordenes/${id}/recalcular`, {
    method: 'POST', headers: authHeaders()
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error recalculando OC');
  return res.json();
}

export async function updateOrdenMaquilaState(id, estado_procesamiento, observaciones) {
  const body = {};
  if (estado_procesamiento) body.estado_procesamiento = estado_procesamiento;
  if (observaciones !== undefined) body.observaciones = observaciones;

  const res = await fetch(`${BASE}/maquila/ordenes/${id}/estado`, {
    method: 'PATCH', headers: authHeaders(), body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json()).detail || 'Error actualizando OC');
  return res.json();
}

export async function liquidarOrdenMaquila(id, payload = {}) {
  const res = await fetch(`${BASE}/maquila/ordenes/${id}/liquidar`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(payload)
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Error al liquidar la orden' }));
    throw new Error(err.detail || 'Error al liquidar orden');
  }
  return res.json();
}

export async function fetchOtMaquila(id) {
  const res = await fetch(`${BASE}/maquila/ordenes/${id}/ot`, {
    headers: authHeaders()
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Error al obtener Hoja de Ruta' }));
    throw new Error(err.detail || 'Error al obtener Hoja de Ruta');
  }
  return res.json();
}

export async function simularMaquila(sku = '') {
  const url = sku ? `${BASE}/maquila/simulador?sku=${encodeURIComponent(sku)}` : `${BASE}/maquila/simulador`;
  const res = await fetch(url, { headers: authHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Error en simulación de maquila' }));
    throw new Error(err.detail || 'Error en simulación');
  }
  return res.json();
}


// -- Exportaciones -------------------------------------------------------------

export async function downloadRrffExcel() {
  const res = await fetch(`${BASE}/export/rrff/completo/excel`, {
    headers: { 'Authorization': "Bearer " + getToken() }
  });
  if (!res.ok) throw new Error('No se pudo generar el Excel RRFF. Intenta nuevamente.');

  const blob = await res.blob();
  const disposition = res.headers.get('Content-Disposition');
  let filename = 'RRFF_completo.xlsx';

  if (disposition && disposition.indexOf('filename=') !== -1) {
    const filenameRegex = /filename[^;=\n]*=((['\x22]).*?\2|[^;\n]*)/;
    const matches = filenameRegex.exec(disposition);
    if (matches != null && matches[1]) {
      filename = matches[1].replace(/['\x22]/g, '');
    }
  }
  return { blob, filename };
}

// ── Órdenes de Compra (Auditoría Pedido vs Despacho) ─────────────────────────

export async function fetchOrdenesCompra() {
  const res = await fetch(`${BASE}/ordenes-compra/`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al cargar órdenes de compra');
  return res.json();
}

export async function fetchOrdenCompraDetail(id) {
  const res = await fetch(`${BASE}/ordenes-compra/${id}`, { headers: authHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Error al cargar detalle de la orden' }));
    throw new Error(err.detail || 'Error al cargar detalle de la orden');
  }
  return res.json();
}

export async function uploadOrdenCompra(formData) {
  const res = await fetch(`${BASE}/ordenes-compra/upload`, {
    method: 'POST',
    headers: { 'Authorization': `Bearer ${getToken()}` },
    body: formData,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Error al subir orden de compra' }));
    throw new Error(err.detail || 'Error al procesar orden de compra');
  }
  return res.json();
}

export async function deleteOrdenCompra(id) {
  const res = await fetch(`${BASE}/ordenes-compra/${id}`, {
    method: 'DELETE',
    headers: authHeaders(),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Error al eliminar la orden de compra' }));
    throw new Error(err.detail || 'Error al eliminar la orden de compra');
  }
  return res.json();
}

export async function fetchQuiebresHistoricos() {
  const res = await fetch(`${BASE}/ordenes-compra/quiebres/historicos`, { headers: authHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Error al cargar histórico de quiebres' }));
    throw new Error(err.detail || 'Error al cargar histórico de quiebres');
  }
  return res.json();
}

export async function downloadOrdenCompraExcel(id) {
  const res = await fetch(`${BASE}/ordenes-compra/${id}/export`, {
    headers: { 'Authorization': `Bearer ${getToken()}` }
  });
  if (!res.ok) throw new Error('Error al exportar orden de compra');
  const blob = await res.blob();
  const disposition = res.headers.get('Content-Disposition');
  let filename = `Auditoria_OC_${id}.xlsx`;
  if (disposition && disposition.indexOf('filename=') !== -1) {
    const matches = /filename[^;=\n]*=((['\x22]).*?\2|[^;\n]*)/.exec(disposition);
    if (matches && matches[1]) filename = matches[1].replace(/['\x22]/g, '');
  }
  return { blob, filename };
}

// ── Maquila: Distribución Homogénea ──────────────────────────────────────────

export async function fetchMaquilaDistribucionHomogenea() {
  const res = await fetch(`${BASE}/maquila/distribucion-homogenea`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al cargar distribución homogénea');
  return res.json();
}

export async function downloadMaquilaDistribucionExcel() {
  const res = await fetch(`${BASE}/maquila/export-distribucion`, {
    headers: { 'Authorization': `Bearer ${getToken()}` }
  });
  if (!res.ok) throw new Error('Error al exportar plan de distribución de maquila');
  const blob = await res.blob();
  const disposition = res.headers.get('Content-Disposition');
  let filename = 'Plan_Distribucion_Homogenea_Maquila.xlsx';
  if (disposition && disposition.indexOf('filename=') !== -1) {
    const matches = /filename[^;=\n]*=((['\x22]).*?\2|[^;\n]*)/.exec(disposition);
    if (matches && matches[1]) filename = matches[1].replace(/['\x22]/g, '');
  }
  return { blob, filename };
}

// ── Kardex de Inventario & Movimientos ─────────────────────────────────────────

export async function fetchKardex(params = {}) {
  const q = new URLSearchParams();
  if (params.sku) q.append('sku', params.sku);
  if (params.tipo_entidad) q.append('tipo_entidad', params.tipo_entidad);
  if (params.tipo_movimiento) q.append('tipo_movimiento', params.tipo_movimiento);
  if (params.desde) q.append('desde', params.desde);
  if (params.hasta) q.append('hasta', params.hasta);
  if (params.limit) q.append('limit', params.limit);

  const res = await fetch(`${BASE}/kardex?${q.toString()}`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al consultar Kardex');
  return res.json();
}

export async function registrarAjusteKardex(body) {
  const res = await fetch(`${BASE}/kardex/ajuste`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(body)
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'Error al registrar ajuste en Kardex');
  }
  return res.json();
}

// ── Reporte de Mermas y Scrap en Maquila ──────────────────────────────────────

export async function fetchMermasMaquila() {
  const res = await fetch(`${BASE}/maquila/ordenes/reportes/mermas`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al obtener reporte de mermas de maquila');
  return res.json();
}

// ── MRP de Insumos de Maquila ─────────────────────────────────────────────────

export async function fetchMrpMateriales() {
  const res = await fetch(`${BASE}/materiales-maquila/mrp-necesidades`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al cargar MRP de insumos de maquila');
  return res.json();
}

// ── Torre de Control Financiera & Matriz de Riesgos S&OP ─────────────────────

export async function fetchResumenEjecutivo() {
  const res = await fetch(`${BASE}/sop/resumen-ejecutivo`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al cargar resumen ejecutivo S&OP');
  return res.json();
}

// ── Generador Directo de Proforma Invoice (PI) ────────────────────────────────

export async function fetchSiguientePi() {
  const res = await fetch(`${BASE}/sop/siguiente-pi`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al obtener el siguiente número de PI');
  return res.json();
}

export async function generarPiProveedor(body) {
  const res = await fetch(`${BASE}/sop/generar-pi`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(body)
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'Error al generar la PI de compra');
  }
  return res.json();
}

// ── Desempeño Comercial: OTIF & Fill Rate por Cliente ─────────────────────────

export async function fetchFillRate() {
  const res = await fetch(`${BASE}/ordenes-compra/reportes/fill-rate`, { headers: authHeaders() });
  if (!res.ok) throw new Error('Error al obtener reporte OTIF y Fill Rate');
  return res.json();
}


