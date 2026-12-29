import { useCallback, useEffect, useMemo, useState } from 'react';
import { compareDocumentLines } from './costeoComparison';
import {
  calculateCosteo, closeCosteo, createCosteoOperation, createCosteoReceipt,
  correctCosteoLine,
  createExpenseCatalogItem, createExpenseTemplate,
  deleteCosteoOperation, downloadCosteoXlsx, downloadCosteoCostsXlsx, fetchCosteoOperations, fetchCosteoSummary, fetchCurrentCosts,
  fetchCosteoLines, fetchCosteoOperation, fetchExpenseCatalog, fetchExpenseTemplates, fetchReceivableCosteo, fetchValuedLots, previewCosteoDocuments,
  finalizeCosteoBatch, importCosteoBatchShipment, inspectCosteoBatchShipment, previewCosteoBatch,
  saveCosteoExpenses, saveCosteoPayments, uploadCosteoDocument,
  updateExpenseCatalogItem, updateExpenseTemplate,
} from '../api';

const clpAmount = new Intl.NumberFormat('es-CL', { style: 'currency', currency: 'CLP', maximumFractionDigits: 2 });
const money = { format: value => value === null || value === undefined ? 'No disponible' : `CLP ${clpAmount.format(value)}` };
const usdAmount = new Intl.NumberFormat('es-CL', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const number = new Intl.NumberFormat('es-CL', { maximumFractionDigits: 4 });
const TABS = ['Resumen', 'Nuevo costeo', 'Carga masiva', 'Historial', 'Costos por SKU', 'Lotes e inventario', 'Conciliaciones', 'Configuración'];
const ACCOUNTING_COST_REFERENCE = [
  ['Gasto arriendo', 142988992, '15,2%'], ['Gasto bancario', 891159, '0,1%'],
  ['Gasto comercial', 529096504, '56,2%'], ['Gasto comunicación', 2759848, '0,3%'],
  ['Gasto general', 23027193, '2,4%'], ['Gasto importación', 16669674, '1,8%'],
  ['Gasto logística', 98574903, '10,5%'], ['Gasto mantención', 26479666, '2,8%'],
  ['Gasto seguros', 2028003, '0,2%'], ['Gastos administración', 46237489, '4,9%'],
  ['Gastos asesoría legal', 8452702, '0,9%'], ['Gasto embalaje', 28361540, '3,0%'],
  ['Instalaciones', 15455600, '1,6%'],
];
const STEPS = ['Documentos', 'Cruce', 'Pagos', 'Gastos', 'Resultados'];
const FEMACO_REAL = 'FEMACO_REAL';
const FEMACO_RATE_FACTOR = 1.05;

function Status({ value }) { return <span className={`cost-status ${String(value).toLowerCase()}`}>{value}</span>; }
function Empty({ children }) { return <div className="cost-empty"><span>◌</span><p>{children}</p></div>; }
function Metric({ label, value, hint }) { return <article className="cost-metric"><span>{label}</span><strong>{value ?? '—'}</strong>{hint && <small>{hint}</small>}</article>; }
function parseLocaleNumber(value) {
  if (typeof value === 'number') return value;
  let text = String(value ?? '').trim().replace(/\s/g, '');
  if (text.includes(',') && text.includes('.')) text = text.lastIndexOf(',') > text.lastIndexOf('.') ? text.replace(/\./g, '').replace(',', '.') : text.replace(/,/g, '');
  else text = text.replace(',', '.');
  return Number(text);
}
const usd = value => value === null || value === undefined ? 'No disponible' : `USD ${usdAmount.format(value)}`;
const exchangeRate = value => value ? `${number.format(value)} CLP/USD` : 'Pendiente';
const emptyPayment = (percentage = '', invoiceTotal = 0) => ({ fecha: '', porcentaje: percentage, monto_usd: percentage === '' ? '' : invoiceTotal * Number(percentage) / 100, tipo_cambio: '', monto_clp: '', es_estimacion: false, observaciones: '', respaldo: null });
const defaultSupplierPayments = invoiceTotal => [emptyPayment(40, invoiceTotal), emptyPayment(60, invoiceTotal)];
function femacoPayments(invoiceTotal, baseRate) {
  const rate = parseLocaleNumber(baseRate || 0) * FEMACO_RATE_FACTOR;
  return [emptyPayment(100, invoiceTotal)].map(row => ({ ...row, tipo_cambio_base: baseRate || '', factor_margen: FEMACO_RATE_FACTOR, tipo_cambio: rate || '', monto_clp: rate ? row.monto_usd * rate : '', es_estimacion: true }));
}
function detectedFemacoExpenses(catalog, hints = []) {
  // El perfil parte sin los valores genéricos del catálogo; aplica el monto
  // documental o, si falta, el valor base de la hoja FEMACO de referencia.
  const rows = catalog.map(item => ({ ...catalogExpense(item), monto: '', porcentaje: '', base_porcentaje: '' }));
  for (const hint of hints) {
    const index = rows.findIndex(row => row.catalogo_id === hint.catalogo_id && !row.enabled);
    const existing = index >= 0 ? rows[index] : { nombre: hint.nombre, categoria: 'Otros', incorporable: true, scope_type: 'operation', scope_values: [], alcance: {} };
    const row = { ...existing, catalogo_id: index >= 0 ? hint.catalogo_id : null, nombre: hint.nombre,
      enabled: true, mode: 'fixed', monto: hint.monto, moneda: hint.moneda, porcentaje: '', base_porcentaje: '',
      tipo_cambio: '', allocation_basis: hint.allocation_basis || (hint.document_type === 'INVOICE' ? 'PURCHASE_VALUE' : 'VOLUME'),
      scope_type: 'operation', scope_values: [], alcance: {},
      source_hint: hint, source_document: hint.document_type,
      observaciones: hint.standard ? `Valor base FEMACO 19CL09047D; no figura en el ${hint.document_type} actual. Revisar para esta operación.`
        : `Detectado en ${hint.filename || hint.document_type} · ${hint.source_sheet}!${hint.source_cell}. Revisar respaldo.`,
      save_to_catalog: false };
    if (index >= 0) rows[index] = row;
    else rows.push(row);
  }
  return rows;
}
function catalogExpense(item, enabled = false) { const config = item.configuracion || {}; return { catalogo_id: item.id, nombre: item.nombre, categoria: item.categoria || 'Otros', enabled, mode: config.mode || (Number(config.porcentaje) > 0 ? 'percentage' : 'fixed'), monto: config.monto ?? '', porcentaje: config.porcentaje ?? '', base_porcentaje: config.base_porcentaje ?? '', base_descripcion: config.base_descripcion || '', moneda: config.moneda || 'CLP', tipo_cambio: config.tipo_cambio ?? '', incorporable: config.incorporable !== false, allocation_basis: config.allocation_basis || 'VOLUME', scope_type: 'operation', suggested_scope_type: config.scope_type || 'operation', scope_values: [], alcance: {}, observaciones: config.observaciones || '', respaldo: null }; }
function mergeCatalogExpenses(catalog, saved = []) { const savedByCatalog = new Map(saved.filter(row => row.catalogo_id).map(row => [row.catalogo_id, { ...row, enabled: true }])); const rows = catalog.map(item => savedByCatalog.get(item.id) || catalogExpense(item)); const custom = saved.filter(row => !row.catalogo_id).map(row => ({ ...row, enabled: true })); return [...rows, ...custom]; }
function catalogDefaultLabel(config = {}) { if (config.mode === 'percentage' && Number(config.porcentaje) > 0) return `${number.format(config.porcentaje)}% sobre ${config.base_descripcion || 'base por definir'}`; if (Number(config.monto) > 0) return config.moneda === 'USD' ? usd(config.monto) : money.format(config.monto); return 'Sin monto automático'; }

export default function Costeo() {
  const [tab, setTab] = useState('Resumen');
  const [summary, setSummary] = useState({});
  const [operations, setOperations] = useState([]);
  const [costs, setCosts] = useState([]);
  const [lots, setLots] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [resumeId, setResumeId] = useState('');
  const [bulkReport, setBulkReport] = useState(null);

  const refresh = useCallback(async () => {
    setLoading(true); setError('');
    try {
      const [s, o] = await Promise.all([fetchCosteoSummary(), fetchCosteoOperations()]);
      setSummary(s); setOperations(o);
      if (tab === 'Costos por SKU') setCosts(await fetchCurrentCosts());
      if (tab === 'Lotes e inventario') setLots(await fetchValuedLots());
    } catch (e) { setError(e.message); } finally { setLoading(false); }
  }, [tab]);
  useEffect(() => {
    // La carga se inicia al entrar o cambiar de sección; el estado se actualiza
    // después de las promesas, no durante el render.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    refresh();
  }, [refresh]);

  async function removeOperation(row) {
    const reference = row.referencia || row.id.slice(-8);
    const confirmed = window.confirm(
      `¿Eliminar definitivamente el costeo "${reference}"?\n\nSe eliminarán también sus recepciones, lotes, movimientos, documentos, pagos, gastos y resultados. Esta acción no puede deshacerse.`,
    );
    if (!confirmed) return;
    setLoading(true); setError('');
    try {
      await deleteCosteoOperation(row.id);
      await refresh();
    } catch (e) {
      setError(e.message);
      setLoading(false);
    }
  }

  return <main className="cost-page">
    <header className="cost-heading">
      <div><p className="eyebrow">CONTROL FINANCIERO E INVENTARIO</p><h1>Costeo</h1><p>Importaciones, gastos volumétricos, lotes y valorización FIFO.</p></div>
      <button className="cost-primary" onClick={() => { setResumeId(''); setTab('Nuevo costeo'); }}>＋ Nuevo costeo</button>
    </header>
    <nav className="cost-tabs" aria-label="Secciones de Costeo">{TABS.map(item => <button key={item} className={tab === item ? 'active' : ''} onClick={() => setTab(item)}>{item}</button>)}</nav>
    {error && <div className="cost-alert error">⚠ {error}</div>}
    {bulkReport && tab === 'Historial' && <div className={`cost-alert ${bulkReport.failed ? 'warning' : 'success'}`} role="status">{bulkReport.completed} costeos definitivos calculados · {bulkReport.failed} pendientes de revisión.{bulkReport.results.filter(item => item.status === 'ERROR').map(item => <div key={item.operation_id}>{item.reference || item.operation_id}: {item.message}</div>)}</div>}
    {loading ? <div className="cost-loading">Actualizando información…</div> : <>
      {tab === 'Resumen' && <Summary summary={summary} operations={operations} onNew={() => { setResumeId(''); setTab('Nuevo costeo'); }} onResume={id => { setResumeId(id); setTab('Nuevo costeo'); }} onDelete={removeOperation} />}
      {tab === 'Nuevo costeo' && <NewCosting key={resumeId || 'new'} resumeId={resumeId} onDone={() => { setResumeId(''); setTab('Historial'); refresh(); }} />}
      {tab === 'Carga masiva' && <BatchCosting onResume={id => { setResumeId(id); setTab('Nuevo costeo'); }} />}
      {tab === 'Historial' && <Operations rows={operations} onResume={id => { setResumeId(id); setTab('Nuevo costeo'); }} onDelete={removeOperation} onBulkDone={async report => { setBulkReport(report); await refresh(); }} />}
      {tab === 'Costos por SKU' && <Costs rows={costs} />}
      {tab === 'Lotes e inventario' && <Lots rows={lots} operations={operations} onSaved={refresh} />}
      {tab === 'Conciliaciones' && <Empty>Las diferencias entre snapshots aparecerán aquí después de la primera comparación de inventarios.</Empty>}
      {tab === 'Configuración' && <ExpenseCatalog />}
    </>}
  </main>;
}

function Summary({ summary, operations, onNew, onResume, onDelete }) {
  return <>
    <section className="cost-metrics">
      <Metric label="Operaciones abiertas" value={summary.abiertas || 0} hint="Borradores y estimaciones" />
      <Metric label="Costeos definitivos" value={summary.definitivas || 0} />
      <Metric label="SKU valorizados" value={summary.sku_valorizados || 0} />
      <Metric label="Inventario a costo FEMACO" value={money.format(summary.valor_inventario_costo)} hint="Lotes vigentes + último costeo definitivo para stock aún no loteado" />
      <Metric label="Inventario a valor de venta" value={money.format(summary.valor_inventario_venta)} hint={Number(summary.sku_sin_precio_venta) ? `${number.format(summary.sku_sin_precio_venta)} SKU con stock aún no tienen valor de venta` : 'Stock actual × Costo Neto en Tienda de la Maestra'} />
      <Metric label="Margen potencial del stock" value={money.format(summary.margen_potencial_clp)} hint={Number(summary.unidades_pendientes_valorizar) ? `${number.format(summary.unidades_pendientes_valorizar)} unidades aún sin costo` : Number(summary.sku_sin_precio_venta) ? 'Pendiente hasta completar los valores de venta' : 'Venta menos costo del inventario vigente'} />
      <Metric label="Discrepancias" value={summary.discrepancias || 0} hint="Pendientes de resolver" />
    </section>
    <section className="cost-panel"><div className="cost-panel-head"><div><h2>Actividad reciente</h2><p>Costeos guardados y estado de revisión</p></div><button className="cost-link" onClick={onNew}>Crear operación</button></div><Operations rows={operations.slice(0, 6)} compact onResume={onResume} onDelete={onDelete} /></section>
  </>;
}

function Operations({ rows, compact = false, onResume, onDelete, onBulkDone }) {
  const [selected, setSelected] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!rows.length) return <Empty>Todavía no hay operaciones de costeo guardadas.</Empty>;
  const hasActions = onResume || onDelete;
  const eligible = rows.filter(row => row.metadata?.batch_key && ['BORRADOR', 'ESTIMADO'].includes(row.estado));
  const allSelected = eligible.length > 0 && eligible.every(row => selected.includes(row.id));
  async function finalizeSelected() {
    setBusy(true); setError('');
    try {
      const report = await finalizeCosteoBatch(selected);
      setSelected([]);
      await onBulkDone(report);
    } catch (cause) { setError(cause.message); }
    finally { setBusy(false); }
  }
  return <div className="cost-table-wrap">
    {onBulkDone && <div className="cost-batch-summary"><strong>{selected.length} seleccionados</strong><button className="cost-secondary" disabled={busy || !eligible.length} onClick={() => setSelected(allSelected ? [] : eligible.map(row => row.id))}>{allSelected ? 'Quitar selección' : 'Seleccionar todos los pendientes'}</button><button className="cost-primary" disabled={busy || !selected.length} onClick={finalizeSelected}>{busy ? 'Calculando…' : `Costear seleccionados (${selected.length})`}</button><span>Calcula y guarda los costos definitivos. La recepción del inventario se confirma por separado.</span></div>}
    {error && <div className="cost-alert error">{error}</div>}
    <table className="cost-table"><thead><tr>{onBulkDone && <th>Elegir</th>}<th>Referencia</th><th>Proveedor</th><th>PI</th><th>Estado</th><th>Discrepancias</th><th>Actualizado</th>{hasActions && <th>Acciones</th>}</tr></thead><tbody>{rows.map(row => <tr key={row.id}>{onBulkDone && <td><input type="checkbox" aria-label={`Seleccionar ${row.referencia || row.id}`} checked={selected.includes(row.id)} disabled={busy || !eligible.some(item => item.id === row.id)} onChange={event => setSelected(current => event.target.checked ? [...current, row.id] : current.filter(id => id !== row.id))} /></td>}<td><strong>{row.referencia || row.id.slice(-8)}</strong></td><td>{row.proveedor || 'Sin informar'}</td><td>{Array.isArray(row.pi_referencias) ? row.pi_referencias.join(', ') : '—'}</td><td><Status value={row.estado} /></td><td className={row.discrepancias_pendientes ? 'cost-danger' : ''}>{row.discrepancias_pendientes || 0}</td><td>{row.actualizado_en ? new Date(row.actualizado_en).toLocaleString('es-CL') : '—'}</td>{hasActions && <td><div className="cost-row-actions">{onResume && ['BORRADOR','ESTIMADO','RECTIFICADO'].includes(row.estado) && <button className="cost-link" onClick={() => onResume(row.id)}>Continuar</button>}{onDelete && <button className="cost-delete" onClick={() => onDelete(row)}>Eliminar</button>}</div></td>}</tr>)}</tbody></table>
    {!compact && <p className="cost-table-note">La eliminación es definitiva e incluye cualquier recepción, lote y movimiento generado por el costeo. La acción queda registrada en auditoría.</p>}
  </div>;
}

function normalizeStoredLine(row) {
  const original = row.datos_originales || {};
  return { id: row.id, source_row: row.fila_origen, sheet: row.hoja, document: row.documento_origen,
    en_maestra: row.en_maestra !== false,
    sku: row.sku, description_es: row.descripcion_es, description_en: row.descripcion_en,
    container: row.contenedor, quantity: row.cantidad, boxes: row.cajas,
    volume_per_box: row.volumen_caja, volume_total: row.volumen_total,
    unit_price: row.precio_unitario, total_value: row.valor_total,
    _original: { quantity: original.quantity ?? row.cantidad, boxes: original.boxes ?? row.cajas,
      volume_total: original.volume_total ?? row.volumen_total, unit_price: original.unit_price ?? row.precio_unitario,
      total_value: original.total_value ?? row.valor_total },
    _saved: { quantity: row.cantidad, boxes: row.cajas, volume_total: row.volumen_total,
      unit_price: row.precio_unitario, total_value: row.valor_total } };
}
function invalidCommercialLines(lines) { return lines.filter(line => line.en_maestra !== false).flatMap(line => { const fields = []; if (!(parseLocaleNumber(line.quantity) > 0)) fields.push('cantidad'); if (!(parseLocaleNumber(line.volume_total) > 0)) fields.push('volumen total'); return fields.length ? [{ ...line, fields }] : []; }); }
function invalidInvoiceRows(lines) { return lines.filter(line => line.en_maestra !== false).flatMap(line => { const fields = []; if (!(parseLocaleNumber(line.quantity) > 0)) fields.push('cantidad'); if (!(parseLocaleNumber(line.total_value) > 0) && !(parseLocaleNumber(line.unit_price) > 0)) fields.push('precio unitario o valor total'); return fields.length ? [{ ...line, fields }] : []; }); }
function scopeValues(scope = {}) { if (scope.type === 'container') return scope.containers || []; if (scope.type === 'sku') return scope.skus || []; if (scope.type === 'pl') return scope.document_ids || []; return []; }
function effectiveExpenseScope(row) { const type = row.scope_type || row.alcance?.type || 'operation'; const values = row.scope_values || scopeValues(row.alcance); const isAgencyStorage = row.catalogo_id === 'catalog_almacenamiento' || row.nombre?.trim().toLocaleLowerCase() === 'almacenamiento agencia'; return type === 'container' && !values.length && isAgencyStorage ? 'operation' : type; }
function expenseAmountClp(row, effectiveRate) { const amount = row.mode === 'percentage' ? parseLocaleNumber(row.base_porcentaje || 0) * parseLocaleNumber(row.porcentaje || 0) / 100 : parseLocaleNumber(row.monto || 0); return amount * (row.moneda === 'CLP' ? 1 : parseLocaleNumber(row.tipo_cambio || effectiveRate || 0)); }

function BatchCosting({ onResume }) {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [rates, setRates] = useState({});
  const [receiptDates, setReceiptDates] = useState({});
  const [results, setResults] = useState({});
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState('');
  const [error, setError] = useState('');
  const ready = row => row.inspected && !row.errors?.length && Number(row.invoice_total_usd) > 0 && Number(row.sku_count) > 0
    && !row.existing_operation && (!results[row.reference] || results[row.reference].status === 'ERROR')
    && parseLocaleNumber(rates[row.reference]) > 0 && !!receiptDates[row.reference];
  async function inspectZip() {
    if (!file) return setError('Selecciona un archivo ZIP.');
    setBusy(true); setError(''); setPreview(null); setResults({});
    try {
      const manifest = await previewCosteoBatch(file, (part, total) => setProgress(`Subiendo ZIP: parte ${part} de ${total}`));
      setPreview(manifest); setRates({}); setReceiptDates({});
      for (const [index, row] of manifest.shipments.entries()) {
        setProgress(`Revisando ${index + 1} de ${manifest.shipments.length}: ${row.reference}`);
        try {
          const inspected = await inspectCosteoBatchShipment(manifest.token, row.reference);
          setPreview(current => ({ ...current, shipments: current.shipments.map(item => item.reference === row.reference ? inspected : item) }));
        } catch (cause) {
          setPreview(current => ({ ...current, shipments: current.shipments.map(item => item.reference === row.reference ? { ...item, inspected: true, errors: [cause.message] } : item) }));
        }
      }
      setProgress('Revisión terminada.');
    }
    catch (cause) { setError(cause.message); }
    finally { setBusy(false); }
  }
  async function importOne(row) {
    try {
      const result = await importCosteoBatchShipment(preview.token, row.reference, parseLocaleNumber(rates[row.reference]), receiptDates[row.reference]);
      setResults(current => ({ ...current, [row.reference]: result }));
    } catch (cause) {
      setResults(current => ({ ...current, [row.reference]: { status: 'ERROR', message: cause.message } }));
    }
  }
  async function importAll() {
    const rows = preview.shipments.filter(ready);
    if (!rows.length) return setError('Ingresa el dólar base y la fecha de recepción de cada envío que quieras calcular.');
    setBusy(true); setError('');
    for (const [index, row] of rows.entries()) {
      setProgress(`Procesando ${index + 1} de ${rows.length}: ${row.reference}`);
      await importOne(row);
    }
    setProgress('Carga masiva terminada. Revisa cada resultado.'); setBusy(false);
  }
  const rows = preview?.shipments || [];
  const counted = Object.values(results);
  return <section className="cost-panel cost-batch">
    <div className="cost-panel-head"><div><h2>Importar costeos desde ZIP</h2><p>Una carpeta por envío (por ejemplo, 19CL09066), con un Excel de PL y otro de Invoice. Se identifican por sus nombres y se validan por su contenido.</p></div></div>
    <div className="cost-batch-intro"><label>Archivo ZIP<input type="file" accept=".zip,application/zip" disabled={busy} onChange={event => { setFile(event.target.files?.[0] || null); setPreview(null); setResults({}); }} /></label><button className="cost-primary" disabled={busy || !file} onClick={inspectZip}>{busy && !preview ? 'Revisando…' : 'Revisar envíos'}</button><span>Máximo: 100 MB, 40 envíos. La vista previa dura 24 horas.</span></div>
    {error && <div className="cost-alert error">{error}</div>}
    {preview && <><div className="cost-batch-summary"><strong>{rows.length} envíos encontrados</strong><span>{counted.filter(item => item.status === 'ESTIMADO').length} calculados como estimados · {counted.filter(item => item.status === 'REVISAR').length} pendientes de revisión · {counted.filter(item => item.status === 'ERROR').length} fallidos</span><button className="cost-primary" disabled={busy || !rows.some(ready)} onClick={importAll}>{busy ? progress : 'Importar y calcular los preparados'}</button></div>
      <p className="cost-batch-note">Ingresa el dólar base y la fecha efectiva de recepción de cada envío. El costeo aplica × 1,05 y propone los gastos estándar. Después, en Historial, selecciona varios y pulsa «Costear seleccionados». La fecha se propone al confirmar la recepción para crear lotes FIFO; puedes ajustarla si una parte llegó otro día.</p>
      <div className="cost-batch-list">{rows.map(row => { const result = results[row.reference]; const blocked = row.errors?.length || row.existing_operation;
        return <article className="cost-batch-row" key={row.reference}><div className="cost-batch-row-head"><div><strong>{row.reference}</strong><small>{row.supplier || 'Proveedor por revisar'} · Invoice {row.invoice_reference || 'sin número detectado'}</small></div><span className="cost-reference-status">{result?.status || (row.existing_operation ? `Ya importado · ${row.existing_status}` : row.errors?.length ? 'Revisar archivos' : row.inspected ? 'Preparado' : 'Revisando…')}</span></div>
          <div className="cost-batch-files">{(row.files || []).map(item => <span key={item.path}>{item.role || 'Sin clasificar'}: {item.name}</span>)}</div>
          {!row.errors?.length && <div className="cost-batch-values"><span>FOB: <strong>{usd(row.invoice_total_usd)}</strong></span><span>SKU FEMACO: <strong>{row.sku_count}</strong></span><span>Líneas PL: <strong>{row.line_count}</strong></span><span>Fuera de maestra: <strong>{row.excluded_count}</strong></span><span>Datos a corregir: <strong>{row.issues?.length || 0}</strong></span><span>Diferencias PL/Invoice: <strong>{row.discrepancies?.length || 0}</strong></span></div>}
          {!!row.expense_hints?.length && <details><summary>Gastos propuestos ({row.expense_hints.length})</summary><div className="cost-batch-expenses">{row.expense_hints.map(item => <span key={item.catalogo_id}>{item.nombre}: {item.moneda === 'USD' ? usd(item.monto) : money.format(item.monto)} · {item.standard ? 'estándar estimado' : `documento ${item.document_type}`}</span>)}</div></details>}
          {!!row.issues?.length && <details><summary>Datos de documento que requieren corrección</summary>{row.issues.slice(0, 12).map((item, index) => <p key={index}>{item.sku || 'Sin SKU'} · {item.document}, fila {item.source_row}: {item.message}</p>)}</details>}
          {!!row.discrepancies?.length && <details><summary>Diferencias entre PL e Invoice</summary>{row.discrepancies.slice(0, 12).map((item, index) => <p key={index}>{item.sku}: {item.type}</p>)}</details>}
          {!!row.errors?.length && <div className="cost-alert error">{row.errors.join(' · ')}</div>}
          {result && <div className={`cost-alert ${result.status === 'ESTIMADO' ? 'success' : 'warning'}`}>{result.message}{result.cost_total_clp != null && ` · Costo estimado ${money.format(result.cost_total_clp)}`}</div>}
          <div className="cost-batch-row-actions"><label>Dólar base (CLP/USD)<input inputMode="decimal" value={rates[row.reference] || ''} disabled={busy || blocked || result?.operation_id} onChange={event => setRates(current => ({ ...current, [row.reference]: event.target.value }))} placeholder="Ej. 950" /></label><label>Fecha efectiva de recepción<input type="date" value={receiptDates[row.reference] || ''} disabled={busy || blocked || result?.operation_id} onChange={event => setReceiptDates(current => ({ ...current, [row.reference]: event.target.value }))} /></label><button className="cost-secondary" disabled={busy || !ready(row)} onClick={async () => { setBusy(true); setProgress(`Procesando ${row.reference}`); await importOne(row); setBusy(false); setProgress(''); }}>{result?.status === 'ERROR' ? 'Reintentar' : 'Importar envío'}</button>{(result?.operation_id || row.existing_operation) && <button className="cost-primary" onClick={() => onResume(result?.operation_id || row.existing_operation)}>Abrir costeo</button>}</div>
        </article>; })}</div>{progress && <p role="status" className="cost-batch-progress">{progress}</p>}</>}
  </section>;
}

function NewCosting({ onDone, resumeId = '' }) {
  const [step, setStep] = useState(0); const [pl, setPl] = useState(null); const [invoice, setInvoice] = useState(null);
  const [profile, setProfile] = useState(FEMACO_REAL);
  const [preview, setPreview] = useState(null); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  const [operationId, setOperationId] = useState(''); const [supplier, setSupplier] = useState(''); const [reference, setReference] = useState('');
  const [reviewLines, setReviewLines] = useState([]); const [documents, setDocuments] = useState([]); const [invoiceLines, setInvoiceLines] = useState([]);
  const [payments, setPayments] = useState([]); const [catalog, setCatalog] = useState([]); const [templates, setTemplates] = useState([]);
  const [expenses, setExpenses] = useState([]);
  const [calculation, setCalculation] = useState(null);
  const effectiveRate = useMemo(() => { const totalUsd = payments.reduce((sum, row) => sum + parseLocaleNumber(row.monto_usd || 0), 0); const clp = payments.reduce((sum, row) => sum + (parseLocaleNumber(row.monto_clp || 0) || parseLocaleNumber(row.monto_usd || 0) * parseLocaleNumber(row.tipo_cambio || 0)), 0); return totalUsd ? clp / totalUsd : 0; }, [payments]);
  const invoiceTotalUsd = useMemo(() => invoiceLines.filter(row => row.en_maestra !== false).reduce((sum, row) => sum + parseLocaleNumber(row.total_value ?? row.valor_total ?? 0), 0), [invoiceLines]);
  const assignedPaymentUsd = useMemo(() => payments.reduce((sum, row) => sum + parseLocaleNumber(row.monto_usd || 0), 0), [payments]);
  const paymentsBalanced = invoiceTotalUsd > 0 && Math.abs(invoiceTotalUsd - assignedPaymentUsd) <= .01;
  const merchandiseClp = invoiceTotalUsd * effectiveRate;
  const extraCostsClp = expenses.filter(row => row.enabled && row.incorporable).reduce((sum, row) => sum + expenseAmountClp(row, effectiveRate), 0);
  const invalidLines = useMemo(() => invalidCommercialLines(reviewLines), [reviewLines]);
  const invalidInvoice = useMemo(() => invalidInvoiceRows(invoiceLines), [invoiceLines]);
  const containers = useMemo(() => [...new Set(reviewLines.map(line => line.container).filter(Boolean))], [reviewLines]);
  const skus = useMemo(() => [...new Set(reviewLines.map(line => line.sku).filter(Boolean))], [reviewLines]);
  const plDocuments = documents.filter(doc => doc.tipo === 'PL');

  useEffect(() => { if (resumeId) return; let active = true; Promise.all([fetchExpenseCatalog(), fetchExpenseTemplates()]).then(([items, savedTemplates]) => { if (!active) return; setCatalog(items); setTemplates(savedTemplates); setExpenses(items.map(item => catalogExpense(item))); }).catch(e => active && setError(e.message)); return () => { active = false; }; }, [resumeId]);
  useEffect(() => { if (!resumeId) return; let active = true; (async () => { setBusy(true); setError(''); try { const [detail, lines, items, savedTemplates] = await Promise.all([fetchCosteoOperation(resumeId), fetchCosteoLines(resumeId), fetchExpenseCatalog(), fetchExpenseTemplates()]); if (!active) return; const operation = detail.operation; const savedProfile = operation.metadata?.costing_profile || 'MANUAL'; setProfile(savedProfile); setOperationId(resumeId); setSupplier(operation.proveedor || ''); setReference(operation.referencia || ''); setDocuments(detail.documents || []); setPreview({ discrepancies: (detail.discrepancies || []).filter(row => !row.resuelta) }); const plRows = lines.filter(row => row.tipo_fuente === 'PL').map(normalizeStoredLine); const invRows = lines.filter(row => row.tipo_fuente === 'INVOICE').map(row => ({ ...normalizeStoredLine(row), total_value: row.valor_total, unit_price: row.precio_unitario })); setReviewLines(plRows); setInvoiceLines(invRows); const total = Number(detail.invoice_total_usd || invRows.reduce((sum, row) => sum + parseLocaleNumber(row.total_value || 0), 0)); setPayments((detail.payments || []).length ? detail.payments.map(row => ({ id: row.id, fecha: row.fecha || '', monto_usd: row.monto_usd ?? '', porcentaje: row.porcentaje, tipo_cambio: row.tipo_cambio ?? '', tipo_cambio_base: row.tipo_cambio_base ?? '', factor_margen: row.factor_margen ?? null, monto_clp: row.monto_clp ?? '', es_estimacion: row.es_estimacion, observaciones: row.observaciones || '', documento_id: row.documento_id, respaldo: null })) : savedProfile === FEMACO_REAL ? femacoPayments(total, operation.metadata?.exchange_hint?.base_rate) : defaultSupplierPayments(total)); const saved = (detail.expenses || []).map(row => ({ ...row, enabled: true, mode: Number(row.porcentaje) > 0 ? 'percentage' : 'fixed', scope_type: effectiveExpenseScope(row), allocation_basis: row.alcance?.allocation_basis || 'VOLUME', source_document: row.alcance?.source_document || '', scope_values: scopeValues(row.alcance), respaldo: null })); setCatalog(items); setTemplates(savedTemplates); setExpenses(mergeCatalogExpenses(items, saved)); setStep(1); } catch (e) { if (active) setError(e.message); } finally { if (active) setBusy(false); } })(); return () => { active = false; }; // sólo al abrir un borrador
  }, [resumeId]);

  async function inspect() {
    if (!pl || !invoice) return setError('Selecciona Packing List e Invoice.');
    setBusy(true); setError('');
    try {
      const data = await previewCosteoDocuments(pl, invoice);
      setPreview(data);
      const plBlock = selectPreview(data.packing_list, data.suggested.pl_block_id);
      const invoiceBlock = selectPreview(data.invoice, data.suggested.invoice_block_id);
      const metadata = { ...(data.packing_list.metadata || {}), ...(data.invoice.metadata || {}) };
      if (!supplier && metadata.supplier) setSupplier(metadata.supplier);
      if (!reference && (metadata.pi || metadata.invoice)) setReference(metadata.pi || metadata.invoice);
      setReviewLines(plBlock.lines.map(line => ({ ...line, _original: { quantity: line.quantity, boxes: line.boxes, volume_total: line.volume_total }, _saved: { quantity: line.quantity, boxes: line.boxes, volume_total: line.volume_total } })));
      setInvoiceLines(invoiceBlock.lines.map(line => ({ ...line, _original: { quantity: line.quantity, unit_price: line.unit_price, total_value: line.total_value }, _saved: { quantity: line.quantity, unit_price: line.unit_price, total_value: line.total_value } })));
      const total = invoiceBlock.lines.filter(line => line.en_maestra).reduce((sum, line) => sum + parseLocaleNumber(line.total_value || parseLocaleNumber(line.unit_price) * parseLocaleNumber(line.quantity)), 0);
      if (profile === FEMACO_REAL) {
        const items = catalog.length ? catalog : await fetchExpenseCatalog();
        setCatalog(items);
        setExpenses(detectedFemacoExpenses(items, data.femaco_real?.expenses));
        if (!payments.length) setPayments(femacoPayments(total, data.femaco_real?.exchange_hint?.base_rate));
      } else if (!payments.length) setPayments(defaultSupplierPayments(total));
      setStep(1);
    } catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  async function applyCorrections(id, storedLines, sourceLines, fields) { const byRow = new Map(storedLines.map(line => [Number(line.fila_origen), line])); for (const line of sourceLines) { const stored = line.id ? { id: line.id } : byRow.get(Number(line.source_row)); if (!stored) continue; for (const [uiField, apiField] of fields) { if (String(line[uiField] ?? '') !== String(line._saved?.[uiField] ?? '')) await correctCosteoLine(id, stored.id, apiField, line[uiField] === '' ? null : String(line[uiField])); } } }
  async function saveDocuments() {
    if (invalidLines.length || invalidInvoice.length) return setError('Corrige todos los datos inválidos antes de continuar.');
    setBusy(true); setError('');
    try {
      let id = operationId;
      const plFields = [['quantity','cantidad'],['boxes','cajas'],['volume_total','volumen_total']];
      const invoiceFields = [['quantity','cantidad'],['unit_price','precio_unitario'],['total_value','valor_total']];
      if (!id) {
        const metadata = { ...(preview?.packing_list?.metadata || {}), ...(preview?.invoice?.metadata || {}) };
        const created = await createCosteoOperation({ proveedor: supplier || metadata.supplier || '',
          referencia: reference || metadata.pi || invoice.name, moneda_compra: 'USD',
          pi_referencias: metadata.pi ? [metadata.pi] : [],
          metadata: { costing_profile: profile, exchange_hint: profile === FEMACO_REAL ? preview?.femaco_real?.exchange_hint : null } });
        id = created.id; setOperationId(id);
        const plUpload = await uploadCosteoDocument(id, 'PL', pl, preview.suggested.pl_block_id);
        const invUpload = await uploadCosteoDocument(id, 'INVOICE', invoice, preview.suggested.invoice_block_id);
        setDocuments([{ id: plUpload.id, tipo: 'PL', nombre_original: pl.name }, { id: invUpload.id, tipo: 'INVOICE', nombre_original: invoice.name }]);
        await applyCorrections(id, plUpload.imported_lines || [], reviewLines, plFields);
        await applyCorrections(id, invUpload.imported_lines || [], invoiceLines, invoiceFields);
        if (profile === FEMACO_REAL) {
          const resolved = expenses.map(row => row.source_hint?.document_type === 'PL'
            ? { ...row, scope_type: 'pl', scope_values: [plUpload.id] } : row);
          setExpenses(resolved);
          await saveCosteoExpenses(id, resolved.filter(row => row.enabled).map(row => ({
            catalogo_id: row.catalogo_id || null, nombre: row.nombre, categoria: row.categoria,
            monto: parseLocaleNumber(row.monto), porcentaje: 0, base_porcentaje: 0,
            moneda: row.moneda, tipo_cambio: null,
            alcance: { type: row.scope_type || 'operation',
              ...(row.scope_type === 'pl' ? { document_ids: row.scope_values } : {}),
              allocation_basis: row.allocation_basis || 'VOLUME', source_document: row.source_document || null },
            incorporable: row.incorporable !== false, observaciones: row.observaciones || '',
          })));
        }
      } else {
        await applyCorrections(id, reviewLines, reviewLines, plFields);
        await applyCorrections(id, invoiceLines, invoiceLines, invoiceFields);
      }
      const stored = await fetchCosteoLines(id);
      const storedPl = stored.filter(row => row.tipo_fuente === 'PL').map(normalizeStoredLine);
      const storedInvoice = stored.filter(row => row.tipo_fuente === 'INVOICE').map(normalizeStoredLine);
      setReviewLines(storedPl); setInvoiceLines(storedInvoice);
      const storedTotal = storedInvoice.filter(row => row.en_maestra !== false).reduce((sum, row) => sum + parseLocaleNumber(row.total_value || parseLocaleNumber(row.unit_price) * parseLocaleNumber(row.quantity)), 0);
      if (!payments.length || (payments.length === 1 && Number(payments[0].porcentaje) === 100 && !payments[0].id))
        setPayments(profile === FEMACO_REAL ? femacoPayments(storedTotal, preview?.femaco_real?.exchange_hint?.base_rate) : defaultSupplierPayments(storedTotal));
      setCalculation(null); setStep(2);
    } catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  async function savePayments() {
    setBusy(true);
    setError('');
    try {
      const prepared = [];
      for (const row of payments) {
        let documentId = row.documento_id || null;
        if (row.respaldo) {
          documentId = (await uploadCosteoDocument(operationId, 'RESPALDO_PAGO', row.respaldo)).id;
        }
        prepared.push({
          id: row.id,
          fecha: row.fecha || null,
          monto_usd: parseLocaleNumber(row.monto_usd || 0),
          tipo_cambio: parseLocaleNumber(row.tipo_cambio || 0) || null,
          tipo_cambio_base: profile === FEMACO_REAL ? (parseLocaleNumber(row.tipo_cambio_base || 0) || null) : null,
          factor_margen: profile === FEMACO_REAL ? FEMACO_RATE_FACTOR : null,
          porcentaje: parseLocaleNumber(row.porcentaje || 0) || null,
          es_estimacion: Boolean(row.es_estimacion),
          observaciones: row.observaciones || '',
          documento_id: documentId,
        });
      }
      await saveCosteoPayments(operationId, prepared);
      setCalculation(null);
      setStep(3);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function calculate() {
    setBusy(true); setError('');
    try {
      const prepared = [];
      for (const row of expenses.filter(item => item.enabled)) {
        let catalogId = row.catalogo_id || null;
        if (row.save_to_catalog && !catalogId) {
          const created = await createExpenseCatalogItem({ nombre: row.nombre, categoria: row.categoria,
            activo: true, configuracion: { mode: row.mode, moneda: row.moneda,
              incorporable: row.incorporable, scope_type: row.scope_type,
              allocation_basis: row.allocation_basis || 'VOLUME' } });
          catalogId = created.id;
        }
        let documentId = row.documento_id || null;
        if (row.respaldo) documentId = (await uploadCosteoDocument(operationId, 'RESPALDO_GASTO', row.respaldo)).id;
        const scope = effectiveExpenseScope(row) === 'container' ? { type: 'container', containers: row.scope_values }
          : row.scope_type === 'sku' ? { type: 'sku', skus: row.scope_values }
          : row.scope_type === 'pl' ? { type: 'pl', document_ids: row.scope_values }
          : { type: 'operation' };
        scope.allocation_basis = row.allocation_basis || 'VOLUME';
        scope.source_document = row.source_document || null;
        prepared.push({ ...row, catalogo_id: catalogId,
          monto: row.mode === 'fixed' ? parseLocaleNumber(row.monto || 0) : 0,
          porcentaje: row.mode === 'percentage' ? parseLocaleNumber(row.porcentaje || 0) : 0,
          base_porcentaje: row.mode === 'percentage' ? parseLocaleNumber(row.base_porcentaje || 0) : 0,
          tipo_cambio: parseLocaleNumber(row.tipo_cambio || 0) || null,
          alcance: scope, documento_id: documentId });
      }
      await saveCosteoExpenses(operationId, prepared);
      setCalculation(await calculateCosteo(operationId)); setStep(4);
    } catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  async function close(status) { setBusy(true); try { await closeCosteo(operationId, status); onDone(); } catch (e) { setError(e.message); } finally { setBusy(false); } }
  return <section className="cost-wizard">
    <aside><h2>{resumeId ? 'Continuar costeo' : 'Nueva importación'}</h2>{STEPS.map((item, index) => { const done = index < step && (index !== 2 || paymentsBalanced); return <button key={item} className={`${index === step ? 'active' : ''} ${done ? 'done' : ''} ${index === 2 && index < step && !paymentsBalanced ? 'pending' : ''}`} disabled={index > step} onClick={() => index < step && setStep(index)}><span>{done ? '✓' : index + 1}</span>{item}</button>; })}<div className="cost-mini-summary"><span>Operación</span><strong>{reference || 'Sin referencia'}</strong><small>{supplier || 'Proveedor pendiente'}</small><small>Invoice: {usd(invoiceTotalUsd)}</small>{effectiveRate > 0 && <small>Tipo de cambio: {exchangeRate(effectiveRate)}</small>}<small>Adquisición: {money.format(merchandiseClp)}</small><small>Gastos incorporables: {money.format(extraCostsClp)}</small><small>Costo final: {money.format(merchandiseClp + extraCostsClp)}</small></div></aside>
    <div className="cost-step">{error && <div className="cost-alert error">{error}</div>}
      {step === 0 && <><div className="cost-step-title"><span>1</span><div><h2>Cargar documentos originales</h2><p>Primero revisaremos los bloques detectados; nada se guarda todavía.</p></div></div><div className="cost-form-grid"><label>Perfil de costeo<select value={profile} onChange={e => setProfile(e.target.value)}><option value={FEMACO_REAL}>Costeo FEMACO real</option><option value="MANUAL">Costeo manual</option></select><small>El perfil real propone gastos del PL e Invoice y aplica dólar base × 1,05.</small></label><label>Proveedor<input value={supplier} onChange={e => setSupplier(e.target.value)} placeholder="Nombre del proveedor" /></label><label>Referencia interna<input value={reference} onChange={e => setReference(e.target.value)} placeholder="Ej. 19CL09049" /></label></div><div className="cost-upload-grid"><FileBox label="Packing List" file={pl} onChange={setPl} /><FileBox label="Invoice comercial" file={invoice} onChange={setInvoice} /></div><div className="cost-actions"><button className="cost-primary" disabled={busy} onClick={inspect}>{busy ? 'Analizando…' : 'Analizar documentos'}</button></div></>}
      {step === 1 && <ReviewLines lines={reviewLines} setLines={setReviewLines} invalid={invalidLines} invoiceLines={invoiceLines} setInvoiceLines={setInvoiceLines} invalidInvoice={invalidInvoice} onBack={resumeId ? null : () => setStep(0)} onNext={saveDocuments} busy={busy} />}
      {step === 2 && <Payments profile={profile} rows={payments} setRows={setPayments} invoiceTotal={invoiceTotalUsd} effectiveRate={effectiveRate} onBack={() => setStep(1)} onNext={savePayments} busy={busy} onDirty={() => setCalculation(null)} />}
      {step === 3 && <Expenses rows={expenses} setRows={setExpenses} catalog={catalog} templates={templates} onNext={calculate} onBack={() => setStep(2)} busy={busy} containers={containers} skus={skus} plDocuments={plDocuments} effectiveRate={effectiveRate} merchandiseClp={merchandiseClp} onDirty={() => setCalculation(null)} />}
      {step === 4 && calculation && <Results calculation={calculation} onClose={close} onBack={() => setStep(3)} busy={busy} operationId={operationId} />}
    </div>
  </section>;
}

function selectPreview(document, id) { return document.sheets.flatMap(sheet => sheet.blocks).find(block => block.id === id); }
function FileBox({ label, file, onChange }) { return <label className={`cost-file ${file ? 'ready' : ''}`}><input type="file" accept=".xlsx,.xls" onChange={e => onChange(e.target.files[0] || null)} /><span>{file ? '✓' : '⇧'}</span><strong>{label}</strong><small>{file ? file.name : 'Excel original, sin modificar'}</small></label>; }
function updateRow(setRows, index, field, value) { setRows(rows => rows.map((row, i) => i === index ? { ...row, [field]: value } : row)); }

function DocumentComparison({ plLines, invoiceLines }) {
  const [showAll, setShowAll] = useState(false);
  const comparison = compareDocumentLines(plLines, invoiceLines);
  const differences = comparison.filter(row => !row.matches);
  const visible = showAll ? comparison : differences;
  const goTo = (side, index) => document.getElementById(`cost-${side}-line-${index}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  return <section className="cost-document-comparison" aria-label="Comparación entre PL e Invoice">
    <div className="cost-document-comparison-head"><div><h3>Comparación automática por producto</h3><p>{differences.length ? `${differences.length} producto(s) requieren revisión. La diferencia indica Invoice menos PL.` : 'Las cantidades y cajas coinciden por SKU.'}</p></div><label><input type="checkbox" checked={showAll} onChange={event => setShowAll(event.target.checked)} />Mostrar también coincidencias</label></div>
    {visible.length > 0 && <div className="cost-table-wrap"><table className="cost-table cost-compare-table"><thead><tr><th>SKU / producto</th><th>PL · unidades</th><th>Invoice · unidades</th><th>Diferencia</th><th>PL · cajas</th><th>Invoice · cajas</th><th>Estado y origen</th></tr></thead><tbody>{visible.map(row => <tr key={row.key} className={row.matches ? '' : 'cost-compare-difference'}><td><strong>{row.sku}</strong><small>{row.description}</small></td><td>{row.pl.rows.length ? number.format(row.pl.quantity) : 'No figura'}</td><td>{row.invoice.rows.length ? number.format(row.invoice.quantity) : 'No figura'}</td><td><strong>{row.pl.rows.length && row.invoice.rows.length ? `${row.difference > 0 ? '+' : ''}${number.format(row.difference)}` : '—'}</strong></td><td>{row.pl.rows.length ? number.format(row.pl.boxes) : '—'}</td><td>{row.invoice.rows.length ? number.format(row.invoice.boxes) : '—'}</td><td><strong>{row.status}</strong><div className="cost-compare-links">{row.pl.firstIndex !== null && <button onClick={() => goTo('pl', row.pl.firstIndex)}>PL fila(s) {row.pl.rows.join(', ')}</button>}{row.invoice.firstIndex !== null && <button onClick={() => goTo('invoice', row.invoice.firstIndex)}>Invoice fila(s) {row.invoice.rows.join(', ')}</button>}</div></td></tr>)}</tbody></table></div>}
  </section>;
}

function ExcludedCostingLines({ plLines, invoiceLines }) {
  const excluded = [...plLines.map(line => ({ ...line, source: 'PL' })), ...invoiceLines.map(line => ({ ...line, source: 'Invoice' }))]
    .filter(line => line.en_maestra === false);
  if (!excluded.length) return null;
  return <section className="cost-excluded-lines"><h3>Omitidos del costeo FEMACO · {excluded.length} línea(s)</h3><p>No tienen correspondencia en la maestra y pueden pertenecer a otra bodega. Se conservan en los documentos, pero no participan en cantidades, pagos ni volumen del costeo FEMACO. Revisa los gastos comunes si también cubren mercadería de esa otra bodega: el importe ingresado se repartirá entre los productos incluidos.</p><div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>Documento</th><th>Fila</th><th>SKU / descripción</th><th>Unidades</th><th>Motivo</th></tr></thead><tbody>{excluded.map((line, index) => <tr key={`${line.source}-${line.source_row}-${index}`}><td>{line.source}</td><td>{line.source_row || '—'}</td><td><strong>{line.sku || 'Sin SKU'}</strong><small>{line.description_es || line.description_en || 'Sin descripción'}</small></td><td>{number.format(line.quantity)}</td><td>Fuera de la maestra FEMACO</td></tr>)}</tbody></table></div></section>;
}

function ReviewLines({ lines, setLines, invalid, invoiceLines, setInvoiceLines, invalidInvoice, onBack, onNext, busy }) { const invalidRows = new Set(invalid.map(row => `${row.source_row}-${row.sku}`)); const invalidInvRows = new Set(invalidInvoice.map(row => `${row.source_row}-${row.sku}`)); const edit = (setter, index, field, value) => setter(rows => rows.map((row, i) => i === index ? { ...row, [field]: value } : row)); const invalidCount = invalid.length + invalidInvoice.length; const comparison = compareDocumentLines(lines.filter(line => line.en_maestra !== false), invoiceLines.filter(line => line.en_maestra !== false)); const differenceCount = comparison.filter(row => ['Sólo en PL', 'Sólo en Invoice', 'Cantidad distinta'].includes(row.status)).length; return <><div className="cost-step-title"><span>2</span><div><h2>Revisar cruce documental</h2><p>Corrige los datos detectados antes de continuar. El valor original siempre queda guardado.</p></div></div><div className="cost-review-cards"><Metric label="Líneas FEMACO del PL" value={lines.filter(line => line.en_maestra !== false).length} /><Metric label="Datos inválidos" value={invalidCount} /><Metric label="Discrepancias PL / Invoice" value={differenceCount} /></div>{invalidCount > 0 && <div className="cost-alert error">Hay {invalidCount} línea(s) con datos inválidos. No se excluirán ni se reemplazarán por cero.</div>}<ExcludedCostingLines plLines={lines} invoiceLines={invoiceLines} /><DocumentComparison plLines={lines.filter(line => line.en_maestra !== false)} invoiceLines={invoiceLines.filter(line => line.en_maestra !== false)} /><h3 className="cost-subheading">Packing List</h3><div className="cost-table-wrap"><table className="cost-table cost-edit-lines"><thead><tr><th>SKU y descripción</th><th>Contenedor</th><th>Origen</th><th>Cantidad</th><th>Cajas</th><th>Volumen total m³</th></tr></thead><tbody>{lines.map((line, index) => <tr id={`cost-pl-line-${index}`} key={`${line.source_row}-${line.sku}-${index}`} className={invalidRows.has(`${line.source_row}-${line.sku}`) ? 'cost-invalid-row' : ''}><td><strong>{line.sku || 'Sin SKU'}</strong><small>{line.description_es || line.description_en || 'Sin descripción'}</small></td><td>{line.container || '—'}</td><td>{line.document || 'Documento cargado'}<small>{line.sheet ? `${line.sheet}, fila ${line.source_row}` : `Fila ${line.source_row || '—'}`}</small></td><td><input type="number" value={line.quantity ?? ''} onChange={e => edit(setLines, index, 'quantity', e.target.value)} /><small>Original: {line._original?.quantity ?? 'vacío'}</small></td><td><input type="number" value={line.boxes ?? ''} onChange={e => edit(setLines, index, 'boxes', e.target.value)} /><small>Original: {line._original?.boxes ?? 'vacío'}</small></td><td><input type="number" step="0.000001" value={line.volume_total ?? ''} onChange={e => edit(setLines, index, 'volume_total', e.target.value)} /><small>Original: {line._original?.volume_total ?? 'vacío'}</small></td></tr>)}</tbody></table></div><h3 className="cost-subheading">Invoice</h3><div className="cost-table-wrap"><table className="cost-table cost-edit-lines"><thead><tr><th>SKU y descripción</th><th>Origen</th><th>Cantidad</th><th>Precio unitario USD</th><th>Valor total USD</th></tr></thead><tbody>{invoiceLines.map((line, index) => <tr id={`cost-invoice-line-${index}`} key={`invoice-${line.source_row}-${line.sku}-${index}`} className={invalidInvRows.has(`${line.source_row}-${line.sku}`) ? 'cost-invalid-row' : ''}><td><strong>{line.sku || 'Sin SKU'}</strong><small>{line.description_es || line.description_en || 'Sin descripción'}</small></td><td>{line.document || 'Documento cargado'}<small>{line.sheet ? `${line.sheet}, fila ${line.source_row}` : `Fila ${line.source_row || '—'}`}</small></td><td><input type="number" value={line.quantity ?? ''} onChange={e => edit(setInvoiceLines, index, 'quantity', e.target.value)} /><small>Original: {line._original?.quantity ?? 'vacío'}</small></td><td><input type="number" step="0.000001" value={line.unit_price ?? ''} onChange={e => edit(setInvoiceLines, index, 'unit_price', e.target.value)} /><small>Original: {line._original?.unit_price ?? 'vacío'}</small></td><td><input type="number" step="0.01" value={line.total_value ?? ''} onChange={e => edit(setInvoiceLines, index, 'total_value', e.target.value)} /><small>Original: {line._original?.total_value ?? 'vacío'}</small></td></tr>)}</tbody></table></div>{differenceCount > 0 && <div className="cost-alert warning">Hay {differenceCount} diferencia(s) documentales. El borrador puede guardarse, pero el cierre definitivo seguirá bloqueado hasta resolverlas.</div>}<div className="cost-actions">{onBack && <button className="cost-secondary" onClick={onBack}>Atrás</button>}<button className="cost-primary" disabled={busy || invalidCount > 0} onClick={onNext}>{busy ? 'Guardando…' : 'Guardar correcciones y continuar'}</button></div></>; }

function Payments({ profile, rows, setRows, invoiceTotal, effectiveRate, onBack, onNext, busy, onDirty }) {
  const paidUsd = rows.reduce((sum, row) => sum + parseLocaleNumber(row.monto_usd || 0), 0);
  const paidClp = rows.reduce((sum, row) => sum + (parseLocaleNumber(row.monto_clp || 0) || parseLocaleNumber(row.monto_usd || 0) * parseLocaleNumber(row.tipo_cambio || 0)), 0);
  const pending = Math.max(invoiceTotal - paidUsd, 0); const excess = Math.max(paidUsd - invoiceTotal, 0);
  const balanced = invoiceTotal > 0 && Math.abs(invoiceTotal - paidUsd) <= .01;
  const edit = (index, field, value) => {
    onDirty();
    setRows(list => list.map((row, i) => {
      if (i !== index) return row;
      const next = { ...row, [field]: value };
      if (field === 'porcentaje') next.monto_usd = invoiceTotal * parseLocaleNumber(value || 0) / 100;
      if (field === 'monto_usd') next.porcentaje = invoiceTotal ? parseLocaleNumber(value || 0) / invoiceTotal * 100 : '';
      if (field === 'tipo_cambio_base' && profile === FEMACO_REAL) {
        next.factor_margen = FEMACO_RATE_FACTOR;
        next.tipo_cambio = parseLocaleNumber(value || 0) * FEMACO_RATE_FACTOR || '';
        next.es_estimacion = true;
      }
      if (['tipo_cambio', 'tipo_cambio_base', 'monto_usd', 'porcentaje'].includes(field)) {
        next.monto_clp = parseLocaleNumber(next.monto_usd || 0) * parseLocaleNumber(next.tipo_cambio || 0);
      }
      return next;
    }));
  };
  const add = () => {
    const remainingPercentage = invoiceTotal ? Math.max(0, (invoiceTotal - paidUsd) / invoiceTotal * 100) : '';
    setRows(list => {
      if (profile !== FEMACO_REAL) return [...list, emptyPayment(remainingPercentage, invoiceTotal)];
      const base = list[0]?.tipo_cambio_base || '';
      const amount = invoiceTotal * Number(remainingPercentage || 0) / 100;
      return [...list, { ...femacoPayments(invoiceTotal, base)[0], porcentaje: remainingPercentage,
        monto_usd: amount, monto_clp: amount * parseLocaleNumber(list[0]?.tipo_cambio || 0) }];
    });
    onDirty();
  };
  return <><div className="cost-step-title"><span>3</span><div><h2>Pagos y tipo de cambio</h2><p>{profile === FEMACO_REAL ? 'Dólar de costeo = dólar base × 1,05. Cada parcialidad puede usar su propio dólar base.' : 'El monto se calcula desde el porcentaje del Invoice. El tipo de cambio efectivo se pondera por los USD de cada pago.'}</p></div></div>
    <div className="cost-payment-summary"><Metric label="Total Invoice" value={usd(invoiceTotal)} /><Metric label="Pagos asignados" value={usd(paidUsd)} /><Metric label="Participación pagada" value={invoiceTotal ? `${number.format(paidUsd / invoiceTotal * 100)}%` : 'No disponible'} /><Metric label="Saldo pendiente" value={usd(pending)} /><Metric label="Exceso" value={usd(excess)} /><Metric label={profile === FEMACO_REAL ? "Valor de costeo estimado" : "Total pagado"} value={money.format(paidClp)} /><Metric label={profile === FEMACO_REAL ? "Dólar de costeo" : "Tipo de cambio efectivo"} value={exchangeRate(effectiveRate)} /></div>
    <div className={`cost-alert ${balanced ? 'success' : 'warning'}`}>{balanced ? 'Pagos conciliados con el Invoice.' : <>Los pagos todavía no concilian. Puedes guardar el borrador y revisar la diferencia antes de cerrar el costeo.{pending > 0 ? ` Saldo pendiente: ${usd(pending)}.` : ` Exceso pendiente de conciliación: ${usd(excess)}.`}</>}</div>
    {rows.map((row, i) => <section className="cost-payment-card" key={row.id || i}><div className="cost-payment-grid"><label>Fecha<input type="date" value={row.fecha || ''} onChange={e => edit(i, 'fecha', e.target.value)} /></label><label>Participación del Invoice (%)<input type="number" step="0.0001" value={row.porcentaje ?? ''} onChange={e => edit(i, 'porcentaje', e.target.value)} /></label><label>Monto asignado (USD)<input type="number" step="0.01" value={row.monto_usd ?? ''} onChange={e => edit(i, 'monto_usd', e.target.value)} /></label>{profile === FEMACO_REAL ? <><label>Dólar base (CLP/USD)<input type="number" step="0.01" value={row.tipo_cambio_base ?? ''} onChange={e => edit(i, 'tipo_cambio_base', e.target.value)} /><small>Se aplica una vez el factor 1,05.</small></label><label>Dólar de costeo (CLP/USD)<input readOnly value={row.tipo_cambio ?? ''} /></label></> : <label>Tipo de cambio (CLP/USD)<input type="number" step="0.01" value={row.tipo_cambio ?? ''} onChange={e => edit(i, 'tipo_cambio', e.target.value)} /></label>}<label>Equivalente calculado (CLP)<input readOnly value={row.monto_clp ? number.format(row.monto_clp) : ''} /></label><label>Observaciones<input value={row.observaciones || ''} onChange={e => edit(i, 'observaciones', e.target.value)} /></label><label>Respaldo<input type="file" accept=".pdf,.xlsx,.xls,.png,.jpg,.jpeg" onChange={e => edit(i, 'respaldo', e.target.files[0] || null)} /><small>{row.respaldo?.name || (row.documento_id ? 'Respaldo guardado' : 'Opcional')}</small></label>{profile === FEMACO_REAL ? <span className="cost-estimate-label">Dólar de costeo estimado con margen 5%</span> : <label className="cost-check"><input type="checkbox" checked={row.es_estimacion || false} onChange={e => edit(i, 'es_estimacion', e.target.checked)} />Tipo de cambio estimado</label>}</div><button className="cost-remove" aria-label="Eliminar pago" onClick={() => { setRows(list => list.filter((_, x) => x !== i)); onDirty(); }}>Eliminar pago</button></section>)}
    <button className="cost-add" onClick={add}>＋ Agregar parcialidad</button><div className="cost-actions"><button className="cost-secondary" onClick={onBack}>Volver al cruce</button><button className="cost-primary" disabled={!effectiveRate || busy} onClick={onNext}>{balanced ? 'Guardar pagos conciliados' : 'Guardar borrador provisional'}</button></div></>;
}

function Expenses({ rows, setRows, catalog, templates, onNext, onBack, busy, containers, skus, plDocuments, effectiveRate, merchandiseClp, onDirty }) {
  const [search, setSearch] = useState(''); const [templateId, setTemplateId] = useState('');
  const edit = (index, field, value) => { updateRow(setRows, index, field, value); onDirty(); };
  const setScope = (index, values) => edit(index, 'scope_values', values);
  const optionsFor = row => row.scope_type === 'container' ? containers.map(value => ({ value, label: value })) : row.scope_type === 'sku' ? skus.map(value => ({ value, label: value })) : row.scope_type === 'pl' ? plDocuments.map(doc => ({ value: doc.id, label: doc.nombre_original })) : [];
  const enabledRows = rows.filter(row => row.enabled); const incorporable = enabledRows.filter(row => row.incorporable).reduce((sum, row) => sum + expenseAmountClp(row, effectiveRate), 0); const nonIncorporable = enabledRows.filter(row => !row.incorporable).reduce((sum, row) => sum + expenseAmountClp(row, effectiveRate), 0);
  const toggle = catalogId => setRows(list => list.map(row => row.catalogo_id === catalogId ? { ...row, enabled: !row.enabled } : row));
  const applyTemplate = id => { setTemplateId(id); const selected = templates.find(item => item.id === id); if (!selected) return; const ids = new Set((selected.items || []).map(item => item.catalogo_id || item.id)); setRows(list => list.map(row => row.catalogo_id ? { ...row, enabled: ids.has(row.catalogo_id) } : row)); onDirty(); };
  const addCustom = () => { setRows(list => [...list, { nombre: 'Nuevo concepto', categoria: 'Otros', enabled: true, mode: 'fixed', monto: '', porcentaje: '', base_porcentaje: '', base_descripcion: '', moneda: 'CLP', tipo_cambio: '', incorporable: true, allocation_basis: 'VOLUME', scope_type: 'operation', scope_values: [], alcance: {}, respaldo: null, save_to_catalog: false }]); onDirty(); };
  const visibleCatalog = catalog.filter(item => !search || `${item.nombre} ${item.categoria}`.toLowerCase().includes(search.toLowerCase()));
  return <><div className="cost-step-title"><span>4</span><div><h2>Gastos adicionales</h2><p>Selecciona conceptos del catálogo y completa únicamente los que aplican. Los gastos del PL se distribuyen por volumen; los gastos locales del Invoice, por valor FOB. Puedes ajustar cada concepto.</p></div></div>
    <div className="cost-review-cards cost-review-four"><Metric label="Adquisición en CLP" value={money.format(merchandiseClp)} /><Metric label="Gastos incorporables" value={money.format(incorporable)} /><Metric label="Gastos no incorporables" value={money.format(nonIncorporable)} /><Metric label="Costo final" value={money.format(merchandiseClp + incorporable)} /></div>
    <section className="cost-catalog-picker"><div><label>Buscar concepto<input value={search} onChange={e => setSearch(e.target.value)} placeholder="Nombre o categoría" /></label><label>Aplicar plantilla<select value={templateId} onChange={e => applyTemplate(e.target.value)}><option value="">Sin plantilla</option>{templates.map(item => <option key={item.id} value={item.id}>{item.nombre}</option>)}</select></label></div><div className="cost-catalog-options">{visibleCatalog.map(item => { const row = rows.find(value => value.catalogo_id === item.id); return <label key={item.id}><input type="checkbox" checked={Boolean(row?.enabled)} onChange={() => { toggle(item.id); onDirty(); }} />{item.nombre}<small>{item.categoria}</small></label>; })}</div><button className="cost-add" onClick={addCustom}>＋ Concepto personalizado</button></section>
    {!enabledRows.length && <div className="cost-empty-inline">No hay gastos seleccionados. Puedes calcular una importación sin gastos adicionales.</div>}
    {rows.map((row, i) => row.enabled && <section className="cost-expense-card" key={row.id || row.catalogo_id || i}><div className="cost-expense-head"><label>Concepto<input value={row.nombre} onChange={e => edit(i, 'nombre', e.target.value)} /></label><button aria-label="Quitar gasto" onClick={() => row.catalogo_id ? edit(i, 'enabled', false) : setRows(list => list.filter((_, x) => x !== i))}>Quitar</button></div><div className="cost-expense-grid"><label>Forma de cálculo<select value={row.mode || 'fixed'} onChange={e => edit(i, 'mode', e.target.value)}><option value="fixed">Monto fijo</option><option value="percentage">Porcentaje</option></select></label>{row.mode === 'percentage' ? <><label>Porcentaje (%)<input type="number" step="0.01" value={row.porcentaje ?? ''} onChange={e => edit(i, 'porcentaje', e.target.value)} /></label><label>Base de cálculo<input type="number" value={row.base_porcentaje ?? ''} onChange={e => edit(i, 'base_porcentaje', e.target.value)} /></label><label>Descripción de la base<input value={row.base_descripcion || ''} onChange={e => edit(i, 'base_descripcion', e.target.value)} placeholder="Ej. valor de adquisición USD" /></label></> : <label>Monto fijo<input type="number" value={row.monto ?? ''} onChange={e => edit(i, 'monto', e.target.value)} /></label>}<label>Moneda<select value={row.moneda || 'CLP'} onChange={e => edit(i, 'moneda', e.target.value)}><option>CLP</option><option>USD</option></select></label>{row.moneda === 'USD' && <label>Tipo de cambio específico (CLP/USD)<input type="number" value={row.tipo_cambio ?? ''} onChange={e => edit(i, 'tipo_cambio', e.target.value)} placeholder={`General: ${number.format(effectiveRate)}`} /><small>Vacío utiliza el tipo de cambio general.</small></label>}<label>Repartir gasto según<select value={row.allocation_basis || 'VOLUME'} onChange={e => edit(i, 'allocation_basis', e.target.value)}><option value="VOLUME">Volumen del PL</option><option value="PURCHASE_VALUE">Valor de compra del Invoice</option></select></label><label>Alcance<select value={row.scope_type || 'operation'} onChange={e => { edit(i, 'scope_type', e.target.value); setScope(i, []); }}><option value="operation">Toda la operación</option><option value="pl">Packing List</option><option value="container">Contenedor</option><option value="sku">SKU o conjunto de SKU</option></select></label>{row.scope_type !== 'operation' && <label>Aplicar a<select multiple value={row.scope_values || []} onChange={e => setScope(i, [...e.target.selectedOptions].map(option => option.value))}>{optionsFor(row).map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select><small>Usa Ctrl o Cmd para seleccionar varios.</small></label>}<label>Documento de respaldo<input type="file" accept=".pdf,.xlsx,.xls,.png,.jpg,.jpeg,.doc,.docx" onChange={e => edit(i, 'respaldo', e.target.files[0] || null)} /><small>{row.respaldo?.name || (row.documento_id ? 'Respaldo guardado' : 'Opcional')}</small></label><label>Observaciones<input value={row.observaciones || ''} onChange={e => edit(i, 'observaciones', e.target.value)} /></label><label className="cost-check"><input type="checkbox" checked={row.incorporable !== false} onChange={e => edit(i, 'incorporable', e.target.checked)} />Incluir en costo final</label>{!row.catalogo_id && <label className="cost-check"><input type="checkbox" checked={row.save_to_catalog || false} onChange={e => edit(i, 'save_to_catalog', e.target.checked)} />Guardar en catálogo</label>}</div>{row.source_hint && <p className="cost-source-hint">{row.source_hint.standard
      ? 'Importe estándar del costeo de referencia; el documento nuevo no lo informa. Revisa si corresponde a este embarque.'
      : `Detectado en ${row.source_hint.filename}, ${row.source_hint.source_sheet}!${row.source_hint.source_cell}.`}
      {row.source_hint.monto_origen_clp && ` Origen CLP ${number.format(row.source_hint.monto_origen_clp)}; el Excel lo convierte a USD y luego a CLP con 5% adicional.`}
      {' Puedes modificarlo o desactivar el concepto.'}</p>}<div className="cost-expense-total">Equivalente calculado: <strong>{money.format(expenseAmountClp(row, effectiveRate))}</strong></div></section>)}
    <div className="cost-actions"><button className="cost-secondary" onClick={onBack}>Volver a pagos</button><button className="cost-primary" disabled={busy} onClick={onNext}>{busy ? 'Calculando…' : 'Guardar gastos y calcular'}</button></div></>;
}

function Results({ calculation, onClose, onBack, busy, operationId }) {
  const [query, setQuery] = useState(''); const [full, setFull] = useState(false); const [selected, setSelected] = useState(null); const [sort, setSort] = useState('sku');
  const operation = calculation.operation || {}; const payment = calculation.payment_summary || {};
  const expenseEntries = Object.entries(calculation.expenses || {}).filter(([, item]) => item.capitalizable);
  const filtered = calculation.results.filter(row => !query || `${row.sku} ${row.internal_code || ''} ${row.description || ''}`.toLowerCase().includes(query.toLowerCase())).sort((a, b) => sort === 'cost' ? Number(b.final_unit_cost_clp) - Number(a.final_unit_cost_clp) : sort === 'volume' ? Number(b.volume_total) - Number(a.volume_total) : String(a.sku).localeCompare(String(b.sku)));
  const reconciled = calculation.reconciliation_status === 'CONCILIADO';
  const canFinalize = Math.abs(Number(calculation.pending_allocation_clp || 0)) <= 0.01;
  async function exportFile() { const blob = await downloadCosteoXlsx(operationId); const url = URL.createObjectURL(blob); const link = document.createElement('a'); link.href = url; link.download = `costeo-${operationId}.xlsx`; link.click(); URL.revokeObjectURL(url); }
  return <><div className="cost-step-title"><span>5</span><div><h2>Resultado financiero del costeo</h2><p>Costo de adquisición, gastos distribuidos y desembolsos se presentan por separado.</p></div></div>
    <OperationFinancialSummary calculation={calculation} operation={operation} />
    <FinancialReconciliation calculation={calculation} reconciled={reconciled} />
    <div className="cost-result-toolbar"><input value={query} onChange={e => setQuery(e.target.value)} placeholder="Buscar SKU, código o descripción" /><select value={sort} onChange={e => setSort(e.target.value)}><option value="sku">Ordenar por SKU</option><option value="cost">Mayor costo unitario</option><option value="volume">Mayor volumen</option></select><label className="cost-check"><input type="checkbox" checked={full} onChange={e => setFull(e.target.checked)} />Mostrar columnas completas</label></div>
    <ResultsTable rows={filtered} full={full} calculation={calculation} expenses={expenseEntries} onSelect={setSelected} />
    {selected && <SkuCostDetail row={selected} calculation={calculation} expenses={expenseEntries} onClose={() => setSelected(null)} />}
    {!payment.is_balanced && <div className="cost-alert warning">Total Invoice: {usd(payment.invoice_total_usd)}. Pagos registrados: {usd(payment.paid_total_usd)}. {Number(payment.pending_usd) > 0 ? `Saldo pendiente: ${usd(payment.pending_usd)}.` : `Exceso pendiente de conciliación: ${usd(payment.excess_usd)}.`} Esta diferencia quedará registrada como advertencia y no impide cerrar el costeo.</div>}
    <div className="cost-actions"><button className="cost-secondary" onClick={onBack}>Corregir gastos</button><button className="cost-secondary" onClick={exportFile}>Exportar XLSX</button><button className="cost-secondary" disabled={busy} onClick={() => onClose('ESTIMADO')}>Guardar estimado</button><button className="cost-primary" disabled={busy || !canFinalize} onClick={() => onClose('DEFINITIVO')}>Cerrar definitivo</button></div></>;
}

function OperationFinancialSummary({ calculation, operation }) {
  return <><section className="cost-operation-summary"><div><span>Proveedor</span><strong>{operation.proveedor || 'No informado'}</strong></div><div><span>PI</span><strong>{operation.pi_referencias?.length ? operation.pi_referencias.join(', ') : operation.referencia || 'No informada'}</strong></div><div><span>Documentos vinculados</span><strong>{calculation.documents?.map(doc => doc.nombre_original).join(' / ') || 'No disponibles'}</strong></div><div><span>Fecha de operación</span><strong>{operation.creado_en ? new Date(operation.creado_en).toLocaleDateString('es-CL') : 'No disponible'}</strong></div><div><span>Estado financiero</span><Status value={calculation.reconciliation_status || 'PENDIENTE_CONCILIACION'} /></div></section>
    <div className="cost-financial-grid"><Metric label="Adquisición original" value={usd(calculation.invoice_total_usd)} /><Metric label="Tipo de cambio efectivo" value={exchangeRate(calculation.exchange_rate)} /><Metric label="Adquisición convertida" value={money.format(calculation.base_total_clp)} /><Metric label="Gastos incorporables" value={money.format(calculation.incorporable_input_clp)} /><Metric label="Gastos no incorporables" value={money.format(calculation.non_incorporable_total_clp)} /><Metric label="IVA identificado" value={money.format(calculation.iva_total_clp)} /><Metric label="Costo final importación" value={money.format(calculation.total_cost_clp)} /><Metric label="Desembolso total" value={money.format(calculation.total_disbursement_clp)} /><Metric label="SKU costeados" value={calculation.results.length} /><Metric label="Unidades" value={`${number.format(calculation.total_units)} un`} /><Metric label="Cajas" value={`${number.format(calculation.total_boxes)} cajas`} /><Metric label="Volumen total" value={`${number.format(calculation.total_volume)} m³`} /></div></>;
}

function FinancialReconciliation({ calculation, reconciled }) {
  return <section className="cost-reconciliation"><h3>Conciliación financiera</h3><div><span>Gastos incorporables ingresados</span><strong>{money.format(calculation.incorporable_input_clp)}</strong></div><div><span>Gastos distribuidos</span><strong>{money.format(calculation.allocated_total_clp)}</strong></div><div><span>Diferencia pendiente de asignación</span><strong>{money.format(calculation.pending_allocation_clp)}</strong></div><div><span>Valor de adquisición</span><strong>{money.format(calculation.base_total_clp)}</strong></div><div><span>Costo total esperado</span><strong>{money.format(Number(calculation.base_total_clp) + Number(calculation.incorporable_input_clp))}</strong></div><div><span>Suma de costos finales</span><strong>{money.format(calculation.total_cost_clp)}</strong></div><div><span>Diferencia de conciliación</span><strong>{money.format(calculation.reconciliation_difference_clp)}</strong></div><Status value={reconciled ? 'CONCILIADO' : 'PENDIENTE_CONCILIACION'} /></section>;
}

function ResultsTable({ rows, full, calculation, expenses, onSelect }) {
  return <div className="cost-table-wrap"><table className="cost-table cost-results-table"><thead><tr><th>Código</th><th>SKU y producto</th><th>Cantidad (un)</th><th>Cajas</th><th>Volumen (m³)</th><th>Participación</th>{full && <><th>Volumen unitario (m³/un)</th><th>Precio original (USD/un)</th><th>Adquisición (USD)</th><th>Tipo de cambio (CLP/USD)</th><th>Costo base (CLP/un)</th><th>Costo base total (CLP)</th>{expenses.map(([id, item]) => <th key={id}>{item.name} asignado (CLP)</th>)}<th>Gastos (CLP/un)</th><th>Gastos por SKU (CLP)</th></>}<th>Costo final (CLP/un)</th><th>Costo final total (CLP)</th>{full && <><th>Último costo definitivo (CLP/un)</th><th>Variación (CLP/un)</th><th>Variación (%)</th></>}</tr></thead><tbody>{rows.map(row => <tr key={row.sku} onClick={() => onSelect(row)} className="cost-clickable"><td>{row.internal_code || 'No disponible'}</td><td><strong>{row.sku}</strong><small>{row.description || 'Sin descripción'}</small></td><td>{number.format(row.quantity)}</td><td>{number.format(row.boxes)}</td><td>{number.format(row.volume_total)}</td><td>{number.format(Number(row.volume_share) * 100)}%</td>{full && <><td>{number.format(row.volume_unit)}</td><td>{usd(row.unit_price_original_usd)}</td><td>{usd(row.total_value_usd)}</td><td>{exchangeRate(calculation.exchange_rate)}</td><td>{money.format(row.base_unit_cost_clp)}</td><td>{money.format(row.base_total_clp)}</td>{expenses.map(([id]) => <td key={id}>{money.format(row.expense_allocations?.[id] ?? 0)}</td>)}<td>{money.format(row.expenses_unit_clp)}</td><td>{money.format(row.expenses_total_clp)}</td></>}<td className="cost-total">{money.format(row.final_unit_cost_clp)}</td><td>{money.format(row.final_total_clp)}</td>{full && <><td>{money.format(row.last_definitive_unit_cost_clp)}</td><td>{money.format(row.cost_variation_clp)}</td><td>{row.cost_variation_percentage === null || row.cost_variation_percentage === undefined ? 'No disponible' : `${number.format(row.cost_variation_percentage)}%`}</td></>}</tr>)}</tbody></table></div>;
}

function SkuCostDetail({ row, calculation, expenses, onClose }) {
  const allocated = source => expenses.filter(([, item]) => item.source_document === source)
    .reduce((sum, [id]) => sum + Number(row.expense_allocations?.[id] || 0), 0);
  const plUnit = allocated('PL') / Number(row.quantity);
  const invoiceUnit = allocated('INVOICE') / Number(row.quantity);
  const isFemacoReal = calculation.operation?.metadata?.costing_profile === FEMACO_REAL;
  return <div className="cost-detail-panel"><div className="cost-detail-head"><div><h3>{row.sku}: explicación del costo</h3><p>{row.description || 'Producto sin descripción'}</p></div><button onClick={onClose}>Cerrar</button></div><div className="cost-detail-grid"><div><span>FOB original</span><strong>{usd(row.unit_price_original_usd)} por unidad</strong></div><div><span>Dólar de costeo</span><strong>{exchangeRate(calculation.exchange_rate)}</strong></div><div><span>FOB convertido</span><strong>{money.format(row.base_unit_cost_clp)} por unidad</strong></div><div><span>Cantidad comprada</span><strong>{number.format(row.quantity)} unidades</strong></div><div><span>Volumen ocupado</span><strong>{number.format(row.volume_total)} m³</strong></div><div><span>Participación volumétrica</span><strong>{number.format(Number(row.volume_share) * 100)}%</strong></div>{isFemacoReal && <><div><span>Traer desde China · PL</span><strong>{money.format(plUnit)} por unidad</strong></div><div><span>Desaduanar · Invoice</span><strong>{money.format(invoiceUnit)} por unidad</strong></div></>}{expenses.map(([id, item]) => <div key={id}><span>{item.name} · {item.source_document || (item.allocation_basis === 'PURCHASE_VALUE' ? 'valor de compra' : 'volumen')}</span><strong>{money.format(row.expense_allocations?.[id] ?? 0)}</strong></div>)}<div><span>Gastos por unidad</span><strong>{money.format(row.expenses_unit_clp)} por unidad</strong></div><div><span>Costo FEMACO final</span><strong>{money.format(row.final_unit_cost_clp)} por unidad</strong></div><div><span>Costo total del lote</span><strong>{money.format(row.final_total_clp)}</strong></div></div><p className="cost-formula-note">{isFemacoReal ? 'FOB USD × dólar de costeo + gastos del PL repartidos por volumen + gastos locales del Invoice repartidos por valor de compra = costo FEMACO.' : 'Precio original USD × tipo de cambio + gastos incorporables según la base de distribución configurada.'} Los importes asignados se conservan con precisión interna antes del redondeo visual.</p></div>;
}

function Costs({ rows }) {
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  async function exportFile() {
    setExporting(true); setError('');
    try {
      const blob = await downloadCosteoCostsXlsx();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url; link.download = `Costos_por_SKU_${new Date().toISOString().slice(0, 10)}.xlsx`;
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) { setError(cause.message); }
    finally { setExporting(false); }
  }
  if (!rows.length) return <Empty>No hay productos disponibles en la maestra.</Empty>;
  return <div className="cost-table-wrap">
    <div className="cost-panel-head"><div><h2>Costos por SKU</h2><p>Inventario, costo FEMACO y valor de venta de la maestra.</p></div><button className="cost-secondary" disabled={exporting} onClick={exportFile}>{exporting ? 'Exportando…' : 'Exportar Excel'}</button></div>
    {error && <div className="cost-alert error">{error}</div>}
    <table className="cost-table"><thead><tr><th>SKU / producto</th><th>Código</th><th>Stock actual</th><th>Valorizado</th><th>Pendiente</th><th>Estado</th><th>Fuente del costo</th><th>Costo vigente unit.</th><th>Inventario a costo FEMACO</th><th>Venta unit. Maestra</th><th>Inventario a valor de venta</th><th>Margen potencial</th><th>Lotes</th></tr></thead><tbody>{rows.map(row => <tr key={row.sku}><td><strong>{row.sku}</strong><small>{row.nombre_producto || 'Sin descripción'}</small></td><td>{row.codigo_femaco || '—'}</td><td>{number.format(row.cantidad_inventario)} un</td><td>{number.format(row.cantidad_valorizada)} un</td><td className={Number(row.cantidad_pendiente_valorizar) ? 'cost-danger' : ''}>{number.format(row.cantidad_pendiente_valorizar)} un</td><td><Status value={row.estado_valorizacion} /></td><td>{String(row.fuente_costo || 'NO_DISPONIBLE').replaceAll('_', ' ')}</td><td className="cost-total">{money.format(row.costo_vigente)}</td><td className="cost-total">{money.format(row.valor_inventario_costo)}</td><td>{money.format(row.precio_venta_unitario)}</td><td className="cost-total">{money.format(row.valor_inventario_venta)}</td><td>{row.margen_potencial_clp === null ? 'Pendiente' : <><strong>{money.format(row.margen_potencial_clp)}</strong><small>{row.margen_potencial_pct !== null ? `${number.format(row.margen_potencial_pct)}% sobre venta` : ''}</small></>}</td><td>{row.lotes_activos}</td></tr>)}</tbody></table>
    <p className="cost-table-note">El valor de venta utiliza “Costo Neto en Tienda” de la Maestra. Cuando aún no existen lotes para todo el stock, el último costeo definitivo completa la valorización e identifica su fuente.</p>
  </div>;
}
function Lots({ rows, operations, onSaved }) { const [show, setShow] = useState(false); const [operationId, setOperationId] = useState(''); const [receivable, setReceivable] = useState(null); const [date, setDate] = useState(new Date().toISOString().slice(0, 10)); const [reference, setReference] = useState(''); const [quantities, setQuantities] = useState({}); const [error, setError] = useState(''); const definitive = operations.filter(row => row.estado === 'DEFINITIVO'); async function choose(id) { setOperationId(id); setError(''); if (!id) return setReceivable(null); try { const data = await fetchReceivableCosteo(id); setReceivable(data); setDate(data.fecha_recepcion_sugerida || new Date().toISOString().slice(0, 10)); setQuantities(Object.fromEntries(data.lines.map(line => [line.sku, String(line.cantidad_pendiente)]))); } catch (e) { setError(e.message); } } async function submit() { try { await createCosteoReceipt(operationId, { fecha_recepcion: date, version_id: receivable.version_id, referencia_externa: reference, lineas: receivable.lines.filter(line => Number(quantities[line.sku]) > 0).map(line => ({ sku: line.sku, codigo_femaco: line.codigo_femaco, cantidad: Number(quantities[line.sku]) })) }); setShow(false); onSaved(); } catch (e) { setError(e.message); } } return <section className="cost-panel"><div className="cost-panel-head"><div><h2>Inventario valorizado por lotes</h2><p>Una recepción confirmada crea lotes; cerrar el costeo no modifica stock.</p></div><button className="cost-primary" onClick={() => setShow(!show)}>＋ Confirmar recepción</button></div>{show && <div className="cost-receipt"><div className="cost-form-grid"><label>Costeo definitivo<select value={operationId} onChange={e => choose(e.target.value)}><option value="">Seleccionar…</option>{definitive.map(row => <option key={row.id} value={row.id}>{row.referencia || row.id}</option>)}</select></label><label>Fecha efectiva de recepción (FIFO)<input type="date" value={date} onChange={e => setDate(e.target.value)} /></label><label>Referencia de recepción<input value={reference} onChange={e => setReference(e.target.value)} placeholder="Única, ej. REC-2026-042" /></label></div>{error && <div className="cost-alert error">{error}</div>}{receivable && <><div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>SKU</th><th>Costeado</th><th>Ya recibido</th><th>Pendiente</th><th>Recibir ahora</th></tr></thead><tbody>{receivable.lines.map(line => <tr key={line.sku}><td><strong>{line.sku}</strong></td><td>{number.format(line.cantidad)}</td><td>{number.format(line.cantidad_recibida)}</td><td>{number.format(line.cantidad_pendiente)}</td><td><input type="number" min="0" max={line.cantidad_pendiente} value={quantities[line.sku] || ''} onChange={e => setQuantities(current => ({ ...current, [line.sku]: e.target.value }))} /></td></tr>)}</tbody></table></div><div className="cost-actions"><button className="cost-primary" disabled={!reference} onClick={submit}>Confirmar y crear lotes</button></div></>}</div>}{rows.length ? <div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>Lote</th><th>SKU</th><th>Origen</th><th>Recepción</th><th>Original</th><th>Consumido</th><th>Remanente</th><th>Costo unit.</th><th>Valor remanente</th></tr></thead><tbody>{rows.map(row => <tr key={row.id}><td>{row.id.slice(-10)}</td><td><strong>{row.sku}</strong></td><td>{row.tipo_origen}</td><td>{row.fecha_recepcion}</td><td>{number.format(row.cantidad_original)}</td><td>{number.format(row.cantidad_consumida)}</td><td>{number.format(row.cantidad_remanente)}</td><td>{money.format(row.costo_unitario_clp)}</td><td>{money.format(row.valor_remanente_clp)}</td></tr>)}</tbody></table></div> : <Empty>No existen lotes activos.</Empty>}</section>; }
function ExpenseCatalog() {
  const [items, setItems] = useState([]); const [templates, setTemplates] = useState([]); const [editing, setEditing] = useState(null); const [templateName, setTemplateName] = useState(''); const [templateItems, setTemplateItems] = useState([]); const [error, setError] = useState('');
  const refreshCatalog = useCallback(async () => { try { const [catalogRows, templateRows] = await Promise.all([fetchExpenseCatalog(true), fetchExpenseTemplates(true)]); setItems(catalogRows); setTemplates(templateRows); } catch (e) { setError(e.message); } }, []);
  useEffect(() => { let active = true; Promise.all([fetchExpenseCatalog(true), fetchExpenseTemplates(true)]).then(([catalogRows, templateRows]) => { if (!active) return; setItems(catalogRows); setTemplates(templateRows); }).catch(e => active && setError(e.message)); return () => { active = false; }; }, []);
  async function saveItem() { try { const body = { nombre: editing.nombre, categoria: editing.categoria || 'Otros', activo: editing.activo !== false, configuracion: editing.configuracion || {} }; if (editing.id) await updateExpenseCatalogItem(editing.id, body); else await createExpenseCatalogItem(body); setEditing(null); await refreshCatalog(); } catch (e) { setError(e.message); } }
  async function saveTemplate() { if (!templateName.trim() || !templateItems.length) return setError('La plantilla requiere un nombre y al menos un concepto.'); try { await createExpenseTemplate({ nombre: templateName, descripcion: '', activo: true, items: templateItems.map(catalogo_id => ({ catalogo_id })) }); setTemplateName(''); setTemplateItems([]); await refreshCatalog(); } catch (e) { setError(e.message); } }
  return <section className="cost-panel"><div className="cost-panel-head"><div><h2>Catálogo y plantillas de gastos</h2><p>Los valores predeterminados se copian al costeo y pueden modificarse sin alterar el catálogo.</p></div><button className="cost-primary" onClick={() => setEditing({ nombre: '', categoria: 'Otros', activo: true, configuracion: { mode: 'fixed', moneda: 'CLP', incorporable: true, scope_type: 'operation', estado_referencia: 'PENDIENTE' } })}>＋ Nuevo concepto</button></div>{error && <div className="cost-alert error">{error}</div>}
    <CostingReferenceGuide />
    {editing && <div className="cost-catalog-editor"><label>Nombre<input value={editing.nombre} onChange={e => setEditing(row => ({ ...row, nombre: e.target.value }))} /></label><label>Categoría<input value={editing.categoria || ''} onChange={e => setEditing(row => ({ ...row, categoria: e.target.value }))} /></label><label>Cálculo predeterminado<select value={editing.configuracion?.mode || 'fixed'} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, mode: e.target.value } }))}><option value="fixed">Monto fijo</option><option value="percentage">Porcentaje</option></select></label>{editing.configuracion?.mode === 'percentage' ? <><label>Porcentaje predeterminado<input type="number" step="0.01" value={editing.configuracion?.porcentaje ?? ''} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, porcentaje: e.target.value } }))} /></label><label>Base predeterminada<input value={editing.configuracion?.base_descripcion || ''} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, base_descripcion: e.target.value } }))} placeholder="Ej. FOB + flete + seguro" /></label></> : <label>Monto predeterminado<input type="number" step="0.01" value={editing.configuracion?.monto ?? ''} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, monto: e.target.value } }))} /></label>}<label>Moneda predeterminada<select value={editing.configuracion?.moneda || 'CLP'} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, moneda: e.target.value } }))}><option>CLP</option><option>USD</option></select></label><label>Alcance predeterminado<select value={editing.configuracion?.scope_type || 'operation'} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, scope_type: e.target.value } }))}><option value="operation">Operación</option><option value="pl">Packing List</option><option value="container">Contenedor</option><option value="sku">SKU</option></select></label><label>Estado de referencia<select value={editing.configuracion?.estado_referencia || 'PENDIENTE'} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, estado_referencia: e.target.value } }))}><option value="CONFIRMADO">Confirmado</option><option value="POR_CONFIRMAR">Por confirmar</option><option value="PENDIENTE">Pendiente de definición</option></select></label><label className="cost-catalog-note">Nota y condición<input value={editing.configuracion?.observaciones || ''} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, observaciones: e.target.value } }))} /></label><label className="cost-check"><input type="checkbox" checked={editing.configuracion?.incorporable !== false} onChange={e => setEditing(row => ({ ...row, configuracion: { ...row.configuracion, incorporable: e.target.checked } }))} />Incluir en costo final</label><label className="cost-check"><input type="checkbox" checked={editing.activo !== false} onChange={e => setEditing(row => ({ ...row, activo: e.target.checked }))} />Concepto activo</label><button className="cost-primary" onClick={saveItem}>Guardar concepto</button><button className="cost-secondary" onClick={() => setEditing(null)}>Cancelar</button></div>}
    <div className="cost-catalog-table">{items.map(item => { const config = item.configuracion || {}; return <article key={item.id} className={!item.activo ? 'inactive' : ''}><div><strong>{item.nombre}</strong><small>{item.categoria}. {item.activo ? 'Disponible' : 'Inactivo'}</small><small>{catalogDefaultLabel(config)} · {config.incorporable === false ? 'No incorporable' : 'Incorporable'}</small>{config.estado_referencia && <em className={`cost-reference-status ${String(config.estado_referencia).toLowerCase()}`}>{String(config.estado_referencia).replaceAll('_', ' ')}</em>}</div><button className="cost-link" onClick={() => setEditing(item)}>Editar</button><button className="cost-link" onClick={async () => { await updateExpenseCatalogItem(item.id, { nombre: item.nombre, categoria: item.categoria, activo: !item.activo, configuracion: item.configuracion || {} }); refreshCatalog(); }}>{item.activo ? 'Desactivar' : 'Activar'}</button></article>; })}</div>
    <div className="cost-template-builder"><h3>Nueva plantilla reutilizable</h3><div><label>Nombre<input value={templateName} onChange={e => setTemplateName(e.target.value)} placeholder="Ej. Importación marítima" /></label><div className="cost-catalog-options">{items.filter(item => item.activo).map(item => <label key={item.id}><input type="checkbox" checked={templateItems.includes(item.id)} onChange={e => setTemplateItems(list => e.target.checked ? [...list, item.id] : list.filter(id => id !== item.id))} />{item.nombre}</label>)}</div><button className="cost-primary" onClick={saveTemplate}>Guardar plantilla</button></div><div className="cost-chip-list">{templates.map(item => <span key={item.id}>{item.nombre}<small>{item.activo ? 'Activa' : 'Inactiva'}</small>{item.descripcion && <small>{item.descripcion}</small>}<button className="cost-link" onClick={async () => { await updateExpenseTemplate(item.id, { nombre: item.nombre, descripcion: item.descripcion || '', items: item.items || [], activo: !item.activo }); refreshCatalog(); }}>{item.activo ? 'Desactivar' : 'Activar'}</button></span>)}</div></div>
  </section>;
}

function CostingReferenceGuide() {
  return <section className="cost-reference-guide"><div className="cost-reference-title"><div><span>REFERENCIA PROVISIONAL · DICIEMBRE 2026</span><h3>Cómo utilizar los costos disponibles</h3></div><strong>Revisar cada operación</strong></div><div className="cost-reference-grid"><article><h4>Costeo FEMACO real</h4><ul><li>FOB unitario: precio del producto en el Invoice × dólar base × 1,05.</li><li>Gastos de traer la mercadería: importes del PL distribuidos por volumen y convertidos con el dólar de costeo.</li><li>Gastos locales de desaduanamiento: importes del Invoice en CLP distribuidos según el valor FOB de cada producto.</li><li>Costo FEMACO unitario = FOB convertido + gastos PL por unidad + gastos Invoice por unidad.</li><li>Flete y seguro del resumen CIF no se vuelven a sumar si ya aparecen como gastos del PL.</li></ul></article><article><h4>Pagos y dólar de costeo</h4><ul><li>El perfil propone el dólar base leído del PL cuando está disponible.</li><li>El factor 1,05 se aplica una sola vez al dólar base de cada parcialidad.</li><li>El dólar de costeo efectivo es el promedio ponderado por los USD asignados a cada pago.</li><li>Los montos del PL originalmente en CLP conservan la conversión a USD del Excel y reciben el 5% al volver a CLP.</li></ul></article><article><h4>Referencias pendientes</h4><ul><li>Flete referencial: USD 9.000 por embarque.</li><li>Seguro referencial: USD 2.400 por embarque.</li><li>Recargo referencial: 1% sobre FOB + flete + seguro; no se incorpora automáticamente.</li><li>Aranceles, bodega, maquila, mermas y otros cargos requieren respaldo de la operación.</li></ul></article></div><div className="cost-reference-warning"><strong>Importante:</strong> los montos contables siguientes corresponden al total neto de enero a noviembre de 2026. Sirven para revisar magnitud y buscar respaldos, pero no deben copiarse completos a un embarque.</div><details><summary>Ver resumen contable de referencia · Total {money.format(941023273)}</summary><div className="cost-table-wrap"><table className="cost-table cost-reference-table"><thead><tr><th>Concepto</th><th>Total neto</th><th>Participación</th></tr></thead><tbody>{ACCOUNTING_COST_REFERENCE.map(([label, value, share]) => <tr key={label}><td>{label}</td><td>{money.format(value)}</td><td>{share}</td></tr>)}</tbody><tfoot><tr><th>Total</th><th>{money.format(941023273)}</th><th>100,0%</th></tr></tfoot></table></div></details><p className="cost-reference-source">Fuente de trabajo: consolidado de costos recibido en diciembre de 2026, respuestas de Administración, Compras y Logística. Toda cifra marcada “por confirmar” debe validarse con factura, póliza, comprobante o documento aduanero del embarque.</p></section>;
}
