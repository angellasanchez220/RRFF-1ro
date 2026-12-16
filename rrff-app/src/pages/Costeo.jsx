import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  calculateCosteo, closeCosteo, createCosteoOperation, createCosteoReceipt,
  downloadCosteoXlsx, fetchCosteoOperations, fetchCosteoSummary, fetchCurrentCosts,
  fetchReceivableCosteo, fetchValuedLots, previewCosteoDocuments,
  saveCosteoExpenses, saveCosteoPayments, uploadCosteoDocument,
} from '../api';

const money = new Intl.NumberFormat('es-CL', { style: 'currency', currency: 'CLP', maximumFractionDigits: 0 });
const number = new Intl.NumberFormat('es-CL', { maximumFractionDigits: 4 });
const TABS = ['Resumen', 'Nuevo costeo', 'Historial', 'Costos por SKU', 'Lotes e inventario', 'Conciliaciones', 'Configuración'];
const STEPS = ['Documentos', 'Cruce', 'Pagos', 'Gastos', 'Resultados'];

function Status({ value }) { return <span className={`cost-status ${String(value).toLowerCase()}`}>{value}</span>; }
function Empty({ children }) { return <div className="cost-empty"><span>◌</span><p>{children}</p></div>; }
function Metric({ label, value, hint }) { return <article className="cost-metric"><span>{label}</span><strong>{value ?? '—'}</strong>{hint && <small>{hint}</small>}</article>; }

export default function Costeo() {
  const [tab, setTab] = useState('Resumen');
  const [summary, setSummary] = useState({});
  const [operations, setOperations] = useState([]);
  const [costs, setCosts] = useState([]);
  const [lots, setLots] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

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

  return <main className="cost-page">
    <header className="cost-heading">
      <div><p className="eyebrow">CONTROL FINANCIERO E INVENTARIO</p><h1>Costeo</h1><p>Importaciones, gastos volumétricos, lotes y valorización FIFO.</p></div>
      <button className="cost-primary" onClick={() => setTab('Nuevo costeo')}>＋ Nuevo costeo</button>
    </header>
    <nav className="cost-tabs" aria-label="Secciones de Costeo">{TABS.map(item => <button key={item} className={tab === item ? 'active' : ''} onClick={() => setTab(item)}>{item}</button>)}</nav>
    {error && <div className="cost-alert error">⚠ {error}</div>}
    {loading ? <div className="cost-loading">Actualizando información…</div> : <>
      {tab === 'Resumen' && <Summary summary={summary} operations={operations} onNew={() => setTab('Nuevo costeo')} />}
      {tab === 'Nuevo costeo' && <NewCosting onDone={() => { setTab('Historial'); refresh(); }} />}
      {tab === 'Historial' && <Operations rows={operations} />}
      {tab === 'Costos por SKU' && <Costs rows={costs} />}
      {tab === 'Lotes e inventario' && <Lots rows={lots} operations={operations} onSaved={refresh} />}
      {tab === 'Conciliaciones' && <Empty>Las diferencias entre snapshots aparecerán aquí después de la primera comparación de inventarios.</Empty>}
      {tab === 'Configuración' && <ExpenseCatalog />}
    </>}
  </main>;
}

function Summary({ summary, operations, onNew }) {
  return <>
    <section className="cost-metrics">
      <Metric label="Operaciones abiertas" value={summary.abiertas || 0} hint="Borradores y estimaciones" />
      <Metric label="Costeos definitivos" value={summary.definitivas || 0} />
      <Metric label="SKU valorizados" value={summary.sku_valorizados || 0} />
      <Metric label="Valor de inventario" value={money.format(summary.valor_inventario || 0)} />
      <Metric label="Discrepancias" value={summary.discrepancias || 0} hint="Pendientes de resolver" />
    </section>
    <section className="cost-panel"><div className="cost-panel-head"><div><h2>Actividad reciente</h2><p>Costeos guardados y estado de revisión</p></div><button className="cost-link" onClick={onNew}>Crear operación</button></div><Operations rows={operations.slice(0, 6)} compact /></section>
  </>;
}

function Operations({ rows, compact = false }) {
  if (!rows.length) return <Empty>Todavía no hay operaciones de costeo guardadas.</Empty>;
  return <div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>Referencia</th><th>Proveedor</th><th>PI</th><th>Estado</th><th>Discrepancias</th><th>Actualizado</th></tr></thead><tbody>{rows.map(row => <tr key={row.id}><td><strong>{row.referencia || row.id.slice(-8)}</strong></td><td>{row.proveedor || 'Sin informar'}</td><td>{Array.isArray(row.pi_referencias) ? row.pi_referencias.join(', ') : '—'}</td><td><Status value={row.estado} /></td><td className={row.discrepancias_pendientes ? 'cost-danger' : ''}>{row.discrepancias_pendientes || 0}</td><td>{row.actualizado_en ? new Date(row.actualizado_en).toLocaleString('es-CL') : '—'}</td></tr>)}</tbody></table>{!compact && <p className="cost-table-note">Los costeos definitivos son inmutables; cualquier cambio genera una rectificación auditable.</p>}</div>;
}

function NewCosting({ onDone }) {
  const [step, setStep] = useState(0); const [pl, setPl] = useState(null); const [invoice, setInvoice] = useState(null);
  const [preview, setPreview] = useState(null); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  const [operationId, setOperationId] = useState(''); const [supplier, setSupplier] = useState(''); const [reference, setReference] = useState('');
  const [payments, setPayments] = useState([{ fecha: '', monto_usd: '', tipo_cambio: '', monto_clp: '', es_estimacion: false, observaciones: '' }]);
  const [expenses, setExpenses] = useState([{ nombre: 'Flete internacional', categoria: 'Logística', monto: '', moneda: 'USD', incorporable: true, alcance: {} }]);
  const [calculation, setCalculation] = useState(null);
  const effectiveRate = useMemo(() => { const usd = payments.reduce((sum, row) => sum + Number(row.monto_usd || 0), 0); const clp = payments.reduce((sum, row) => sum + (Number(row.monto_clp || 0) || Number(row.monto_usd || 0) * Number(row.tipo_cambio || 0)), 0); return usd ? clp / usd : 0; }, [payments]);

  async function inspect() { if (!pl || !invoice) return setError('Selecciona Packing List e Invoice.'); setBusy(true); setError(''); try { setPreview(await previewCosteoDocuments(pl, invoice)); setStep(1); } catch (e) { setError(e.message); } finally { setBusy(false); } }
  async function saveDocuments() { setBusy(true); setError(''); try { let id = operationId; if (!id) { const created = await createCosteoOperation({ proveedor: supplier, referencia: reference || invoice.name, moneda_compra: 'USD' }); id = created.id; setOperationId(id); }
    await uploadCosteoDocument(id, 'PL', pl, preview.suggested.pl_block_id); await uploadCosteoDocument(id, 'INVOICE', invoice, preview.suggested.invoice_block_id); setStep(2);
  } catch (e) { setError(e.message); } finally { setBusy(false); } }
  async function savePayments() { setBusy(true); try { await saveCosteoPayments(operationId, payments.map(row => ({ ...row, monto_usd: Number(row.monto_usd || 0), tipo_cambio: Number(row.tipo_cambio || 0) || null, monto_clp: Number(row.monto_clp || 0) || null, porcentaje: null }))); setStep(3); } catch (e) { setError(e.message); } finally { setBusy(false); } }
  async function calculate() { setBusy(true); try { await saveCosteoExpenses(operationId, expenses.map(row => ({ ...row, monto: Number(row.monto || 0), porcentaje: Number(row.porcentaje || 0), base_porcentaje: Number(row.base_porcentaje || 0), tipo_cambio: Number(row.tipo_cambio || 0) || null }))); setCalculation(await calculateCosteo(operationId)); setStep(4); } catch (e) { setError(e.message); } finally { setBusy(false); } }
  async function close(status) { setBusy(true); try { await closeCosteo(operationId, status); onDone(); } catch (e) { setError(e.message); } finally { setBusy(false); } }
  return <section className="cost-wizard">
    <aside><h2>Nueva importación</h2>{STEPS.map((item, index) => <button key={item} className={`${index === step ? 'active' : ''} ${index < step ? 'done' : ''}`} disabled={index > step} onClick={() => index < step && setStep(index)}><span>{index < step ? '✓' : index + 1}</span>{item}</button>)}<div className="cost-mini-summary"><span>Operación</span><strong>{reference || 'Sin referencia'}</strong><small>{supplier || 'Proveedor pendiente'}</small>{effectiveRate > 0 && <small>Dólar efectivo: ${number.format(effectiveRate)}</small>}</div></aside>
    <div className="cost-step">{error && <div className="cost-alert error">{error}</div>}
      {step === 0 && <><div className="cost-step-title"><span>1</span><div><h2>Cargar documentos originales</h2><p>Primero revisaremos los bloques detectados; nada se guarda todavía.</p></div></div><div className="cost-form-grid"><label>Proveedor<input value={supplier} onChange={e => setSupplier(e.target.value)} placeholder="Nombre del proveedor" /></label><label>Referencia interna<input value={reference} onChange={e => setReference(e.target.value)} placeholder="Ej. 19CL09049" /></label></div><div className="cost-upload-grid"><FileBox label="Packing List" file={pl} onChange={setPl} /><FileBox label="Invoice comercial" file={invoice} onChange={setInvoice} /></div><div className="cost-actions"><button className="cost-primary" disabled={busy} onClick={inspect}>{busy ? 'Analizando…' : 'Analizar documentos'}</button></div></>}
      {step === 1 && preview && <><div className="cost-step-title"><span>2</span><div><h2>Revisar cruce documental</h2><p>Los bloques consolidados se muestran como referencia y no se suman.</p></div></div><div className="cost-review-cards"><Metric label="Líneas PL operativas" value={selectPreview(preview.packing_list, preview.suggested.pl_block_id)?.line_count} /><Metric label="Líneas Invoice" value={selectPreview(preview.invoice, preview.suggested.invoice_block_id)?.line_count} /><Metric label="Discrepancias" value={preview.discrepancies.length} /></div>{preview.discrepancies.length ? <div className="cost-alert warning">Hay {preview.discrepancies.length} diferencia(s). Puedes guardar el borrador, pero no cerrarlo como definitivo hasta resolverlas.</div> : <div className="cost-alert success">Documentos conciliados por SKU y cantidad.</div>}<div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>SKU</th><th>Tipo</th><th>Cantidad PL</th><th>Cantidad Invoice</th></tr></thead><tbody>{preview.discrepancies.map(row => <tr key={`${row.sku}-${row.type}`}><td>{row.sku}</td><td><Status value={row.type} /></td><td>{number.format(row.pl?.quantity || 0)}</td><td>{number.format(row.invoice?.quantity || 0)}</td></tr>)}</tbody></table></div><div className="cost-actions"><button className="cost-secondary" onClick={() => setStep(0)}>Atrás</button><button className="cost-primary" disabled={busy} onClick={saveDocuments}>{busy ? 'Guardando…' : 'Guardar borrador y continuar'}</button></div></>}
      {step === 2 && <Payments rows={payments} setRows={setPayments} effectiveRate={effectiveRate} onNext={savePayments} busy={busy} />}
      {step === 3 && <Expenses rows={expenses} setRows={setExpenses} onNext={calculate} busy={busy} />}
      {step === 4 && calculation && <Results calculation={calculation} onClose={close} busy={busy} operationId={operationId} />}
    </div>
  </section>;
}

function selectPreview(document, id) { return document.sheets.flatMap(sheet => sheet.blocks).find(block => block.id === id); }
function FileBox({ label, file, onChange }) { return <label className={`cost-file ${file ? 'ready' : ''}`}><input type="file" accept=".xlsx,.xls" onChange={e => onChange(e.target.files[0] || null)} /><span>{file ? '✓' : '⇧'}</span><strong>{label}</strong><small>{file ? file.name : 'Excel original, sin modificar'}</small></label>; }
function updateRow(setRows, index, field, value) { setRows(rows => rows.map((row, i) => i === index ? { ...row, [field]: value } : row)); }

function Payments({ rows, setRows, effectiveRate, onNext, busy }) { return <><div className="cost-step-title"><span>3</span><div><h2>Pagos y tipo de cambio</h2><p>Registra tantos pagos parciales como necesites. El dólar efectivo se pondera por USD pagados.</p></div></div><div className="cost-rate"><span>Tipo de cambio efectivo</span><strong>{effectiveRate ? `$${number.format(effectiveRate)}` : 'Pendiente'}</strong></div>{rows.map((row, i) => <div className="cost-dynamic-row" key={i}><label>Fecha<input type="date" value={row.fecha} onChange={e => updateRow(setRows, i, 'fecha', e.target.value)} /></label><label>Monto USD<input type="number" value={row.monto_usd} onChange={e => updateRow(setRows, i, 'monto_usd', e.target.value)} /></label><label>Dólar efectivo<input type="number" value={row.tipo_cambio} onChange={e => updateRow(setRows, i, 'tipo_cambio', e.target.value)} /></label><label>CLP pagado<input type="number" value={row.monto_clp} onChange={e => updateRow(setRows, i, 'monto_clp', e.target.value)} /></label><button aria-label="Eliminar pago" onClick={() => setRows(list => list.filter((_, x) => x !== i))}>×</button></div>)}<button className="cost-add" onClick={() => setRows(list => [...list, { fecha: '', monto_usd: '', tipo_cambio: '', monto_clp: '', es_estimacion: false, observaciones: '' }])}>＋ Agregar pago</button><div className="cost-actions"><button className="cost-primary" disabled={!effectiveRate || busy} onClick={onNext}>Guardar pagos</button></div></>; }

function Expenses({ rows, setRows, onNext, busy }) { return <><div className="cost-step-title"><span>4</span><div><h2>Gastos incorporables</h2><p>Cada gasto se distribuirá por volumen sólo entre las líneas de su alcance.</p></div></div>{rows.map((row, i) => <div className="cost-dynamic-row expense" key={i}><label>Concepto<input value={row.nombre} onChange={e => updateRow(setRows, i, 'nombre', e.target.value)} /></label><label>Monto<input type="number" value={row.monto} onChange={e => updateRow(setRows, i, 'monto', e.target.value)} /></label><label>Moneda<select value={row.moneda} onChange={e => updateRow(setRows, i, 'moneda', e.target.value)}><option>CLP</option><option>USD</option></select></label><label className="cost-check"><input type="checkbox" checked={row.incorporable} onChange={e => updateRow(setRows, i, 'incorporable', e.target.checked)} />Incluir en costo</label><button aria-label="Eliminar gasto" onClick={() => setRows(list => list.filter((_, x) => x !== i))}>×</button></div>)}<button className="cost-add" onClick={() => setRows(list => [...list, { nombre: '', categoria: 'Otros', monto: '', moneda: 'CLP', incorporable: true, alcance: {} }])}>＋ Agregar concepto</button><div className="cost-actions"><button className="cost-primary" disabled={busy || !rows.length} onClick={onNext}>{busy ? 'Calculando…' : 'Calcular por volumen'}</button></div></>; }

function Results({ calculation, onClose, busy, operationId }) { async function exportFile() { const blob = await downloadCosteoXlsx(operationId); const url = URL.createObjectURL(blob); const link = document.createElement('a'); link.href = url; link.download = `costeo-${operationId}.xlsx`; link.click(); URL.revokeObjectURL(url); } return <><div className="cost-step-title"><span>5</span><div><h2>Resultado del costeo</h2><p>Valores con precisión completa; el redondeo sólo se aplica a la asignación monetaria final.</p></div></div><div className="cost-review-cards"><Metric label="Dólar efectivo" value={`$${number.format(calculation.exchange_rate)}`} /><Metric label="Gastos asignados" value={money.format(calculation.allocated_total_clp)} /><Metric label="SKU costeados" value={calculation.results.length} /></div><div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>SKU</th><th>Cantidad</th><th>Volumen m³</th><th>Part. volumen</th><th>Costo base unit.</th><th>Gastos unit.</th><th>Costo final unit.</th><th>Total</th></tr></thead><tbody>{calculation.results.map(row => <tr key={row.sku}><td><strong>{row.sku}</strong></td><td>{number.format(row.quantity)}</td><td>{number.format(row.volume_total)}</td><td>{number.format(Number(row.volume_share) * 100)}%</td><td>{money.format(row.base_unit_cost_clp)}</td><td>{money.format(row.expenses_unit_clp)}</td><td className="cost-total">{money.format(row.final_unit_cost_clp)}</td><td>{money.format(row.final_total_clp)}</td></tr>)}</tbody></table></div><div className="cost-actions"><button className="cost-secondary" onClick={exportFile}>Exportar XLSX</button><button className="cost-secondary" disabled={busy} onClick={() => onClose('ESTIMADO')}>Guardar estimado</button><button className="cost-primary" disabled={busy} onClick={() => onClose('DEFINITIVO')}>Cerrar definitivo</button></div></>; }

function Costs({ rows }) { if (!rows.length) return <Empty>No hay productos disponibles en la maestra.</Empty>; return <div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>SKU</th><th>Código</th><th>Stock total</th><th>Valorizado</th><th>Pendiente</th><th>Estado</th><th>Costo vigente</th><th>Última compra</th><th>Valor inventario</th><th>Lotes</th></tr></thead><tbody>{rows.map(row => <tr key={row.sku}><td><strong>{row.sku}</strong></td><td>{row.codigo_femaco || '—'}</td><td>{number.format(row.cantidad_inventario)}</td><td>{number.format(row.cantidad_valorizada)}</td><td className={Number(row.cantidad_pendiente_valorizar) ? 'cost-danger' : ''}>{number.format(row.cantidad_pendiente_valorizar)}</td><td><Status value={row.estado_valorizacion} /></td><td className="cost-total">{row.costo_vigente ? money.format(row.costo_vigente) : 'No disponible'}</td><td>{row.ultimo_costo_compra ? money.format(row.ultimo_costo_compra) : 'No disponible'}</td><td>{money.format(row.valor_inventario)}</td><td>{row.lotes_activos}</td></tr>)}</tbody></table></div>; }
function Lots({ rows, operations, onSaved }) { const [show, setShow] = useState(false); const [operationId, setOperationId] = useState(''); const [receivable, setReceivable] = useState(null); const [date, setDate] = useState(new Date().toISOString().slice(0, 10)); const [reference, setReference] = useState(''); const [quantities, setQuantities] = useState({}); const [error, setError] = useState(''); const definitive = operations.filter(row => row.estado === 'DEFINITIVO'); async function choose(id) { setOperationId(id); setError(''); if (!id) return setReceivable(null); try { const data = await fetchReceivableCosteo(id); setReceivable(data); setQuantities(Object.fromEntries(data.lines.map(line => [line.sku, String(line.cantidad_pendiente)]))); } catch (e) { setError(e.message); } } async function submit() { try { await createCosteoReceipt(operationId, { fecha_recepcion: date, version_id: receivable.version_id, referencia_externa: reference, lineas: receivable.lines.filter(line => Number(quantities[line.sku]) > 0).map(line => ({ sku: line.sku, codigo_femaco: line.codigo_femaco, cantidad: Number(quantities[line.sku]) })) }); setShow(false); onSaved(); } catch (e) { setError(e.message); } } return <section className="cost-panel"><div className="cost-panel-head"><div><h2>Inventario valorizado por lotes</h2><p>Una recepción confirmada crea lotes; cerrar el costeo no modifica stock.</p></div><button className="cost-primary" onClick={() => setShow(!show)}>＋ Confirmar recepción</button></div>{show && <div className="cost-receipt"><div className="cost-form-grid"><label>Costeo definitivo<select value={operationId} onChange={e => choose(e.target.value)}><option value="">Seleccionar…</option>{definitive.map(row => <option key={row.id} value={row.id}>{row.referencia || row.id}</option>)}</select></label><label>Fecha efectiva<input type="date" value={date} onChange={e => setDate(e.target.value)} /></label><label>Referencia de recepción<input value={reference} onChange={e => setReference(e.target.value)} placeholder="Única, ej. REC-2026-042" /></label></div>{error && <div className="cost-alert error">{error}</div>}{receivable && <><div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>SKU</th><th>Costeado</th><th>Ya recibido</th><th>Pendiente</th><th>Recibir ahora</th></tr></thead><tbody>{receivable.lines.map(line => <tr key={line.sku}><td><strong>{line.sku}</strong></td><td>{number.format(line.cantidad)}</td><td>{number.format(line.cantidad_recibida)}</td><td>{number.format(line.cantidad_pendiente)}</td><td><input type="number" min="0" max={line.cantidad_pendiente} value={quantities[line.sku] || ''} onChange={e => setQuantities(current => ({ ...current, [line.sku]: e.target.value }))} /></td></tr>)}</tbody></table></div><div className="cost-actions"><button className="cost-primary" disabled={!reference} onClick={submit}>Confirmar y crear lotes</button></div></>}</div>}{rows.length ? <div className="cost-table-wrap"><table className="cost-table"><thead><tr><th>Lote</th><th>SKU</th><th>Origen</th><th>Recepción</th><th>Original</th><th>Consumido</th><th>Remanente</th><th>Costo unit.</th><th>Valor remanente</th></tr></thead><tbody>{rows.map(row => <tr key={row.id}><td>{row.id.slice(-10)}</td><td><strong>{row.sku}</strong></td><td>{row.tipo_origen}</td><td>{row.fecha_recepcion}</td><td>{number.format(row.cantidad_original)}</td><td>{number.format(row.cantidad_consumida)}</td><td>{number.format(row.cantidad_remanente)}</td><td>{money.format(row.costo_unitario_clp)}</td><td>{money.format(row.valor_remanente_clp)}</td></tr>)}</tbody></table></div> : <Empty>No existen lotes activos.</Empty>}</section>; }
function ExpenseCatalog() { return <section className="cost-panel"><div className="cost-panel-head"><div><h2>Catálogo de gastos</h2><p>Conceptos reutilizables para nuevas importaciones</p></div><button className="cost-primary">＋ Nuevo concepto</button></div><div className="cost-chip-list">{['Flete internacional','Seguro de carga','Agencia de aduanas','Gastos portuarios','Flete nacional','Gastos bancarios'].map(item => <span key={item}>{item}<small>Activo</small></span>)}</div></section>; }
