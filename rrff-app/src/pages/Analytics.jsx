import { useCallback, useEffect, useMemo, useState } from 'react';
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts';
import { getBaseApiUrl, getToken } from '../api';

const fmt = new Intl.NumberFormat('es-CL', { maximumFractionDigits: 1 });
const sections = ['Resumen ejecutivo', 'Comercial', 'Productos', 'Inventario', 'Compras e importaciones', 'Maquila', 'Calidad de datos'];

async function fetchAnalytics(resource, filters = null, params = {}) {
  const q = new URLSearchParams(params).toString();
  const hasBody = filters !== null && !['metadata', 'quality'].includes(resource);
  const response = await fetch(`${getBaseApiUrl()}/analytics/${resource}${q ? `?${q}` : ''}`, {
    method: hasBody ? 'POST' : 'GET',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` },
    ...(hasBody ? { body: JSON.stringify(filters) } : {}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || 'Error al cargar analítica');
  return data;
}

function downloadCsv(name, rows) {
  const cols = Object.keys(rows[0] || {});
  const esc = v => `"${String(v ?? '').replaceAll('"', '""')}"`;
  const csv = [cols.map(esc).join(';'), ...rows.map(r => cols.map(c => esc(r[c])).join(';'))].join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' }));
  a.download = `${name}.csv`; a.click(); URL.revokeObjectURL(a.href);
}

function AnalyticsCard({ title, subtitle, children, rows, status = 'heredado' }) {
  return <article className="analytics-card">
    <header><div><h3>{title}</h3><small>{subtitle}</small></div><div className="analytics-actions">
      <span className={`filter-state ${status}`}>{status}</span>
      {rows?.length > 0 && <button onClick={() => downloadCsv(title, rows)}>↓ CSV</button>}
    </div></header>{children}
  </article>;
}

function RankingCard({ filters, mode = 'top', initialMetric = 'sell_out', initialLimit = 20 }) {
  const [metric, setMetric] = useState(initialMetric), [limit, setLimit] = useState(initialLimit);
  const [data, setData] = useState([]), [error, setError] = useState('');
  useEffect(() => { fetchAnalytics('ranking', filters, { dimension: 'producto', metric, limit, bottom: mode === 'bottom' })
    .then(r => setData(r.items || [])).catch(e => setError(e.message)); }, [filters, metric, limit, mode]);
  return <AnalyticsCard title={`${mode === 'bottom' ? 'Bottom' : 'Top'} productos`} subtitle="Participación calculada sobre el universo completo" rows={data} status="personalizado">
    <div className="card-controls"><select value={metric} onChange={e => setMetric(e.target.value)}><option value="sell_out">Sell Out (uds.)</option><option value="inventario">Inventario</option><option value="transito">Tránsito</option><option value="forecast">Compra sugerida</option></select><select value={limit} onChange={e => setLimit(+e.target.value)}>{[5,10,20,50,100].map(n => <option key={n}>{n}</option>)}</select></div>
    {error ? <div className="analytics-error">{error}</div> : data.length ? <ResponsiveContainer width="100%" height={300}><BarChart data={data} layout="vertical" margin={{left:20}}><CartesianGrid strokeDasharray="3 3"/><XAxis type="number"/><YAxis dataKey="descripcion" type="category" width={110} tick={{fontSize:11}}/><Tooltip formatter={v => fmt.format(v)}/><Bar dataKey="valor" fill="#83c341" radius={[0,4,4,0]}/></BarChart></ResponsiveContainer> : <div className="analytics-empty">Datos no disponibles para esta combinación.</div>}
  </AnalyticsCard>;
}

function ParetoCard({ filters }) {
  const [target, setTarget] = useState(75), [data, setData] = useState(null);
  useEffect(() => { fetchAnalytics('pareto', filters, { dimension:'producto', metric:'sell_out', target }).then(setData).catch(() => setData(null)); }, [filters, target]);
  return <AnalyticsCard title="Pareto dinámico" subtitle="Productos necesarios para alcanzar la participación objetivo" rows={data?.items} status="personalizado">
    <div className="card-controls"><label>Objetivo {target}%</label><input type="range" min="10" max="100" step="5" value={target} onChange={e => setTarget(+e.target.value)}/></div>
    {data ? <><div className="pareto-summary"><b>{data.elementos_incluidos}</b> de {data.elementos_totales} productos · alcanzado <b>{fmt.format(data.alcanzado_pct)}%</b></div><div className="pareto-list">{data.items.slice(0,15).map(x => <div key={x.id}><span>{x.descripcion}</span><progress max="100" value={x.participacion_acumulada_pct}/><b>{fmt.format(x.participacion_acumulada_pct)}%</b></div>)}</div></> : <div className="analytics-empty">Sin datos positivos para Pareto.</div>}
  </AnalyticsCard>;
}

export default function Analytics() {
  const [metadata, setMetadata] = useState(null), [overview, setOverview] = useState(null), [quality, setQuality] = useState(null);
  const [section, setSection] = useState(sections[0]), [family, setFamily] = useState(''), [format, setFormat] = useState('');
  const filters = useMemo(() => ({ ...(family && { familia:[family] }), ...(format && { formato:[format] }) }), [family, format]);
  const refresh = useCallback(() => { fetchAnalytics('metadata').then(setMetadata); fetchAnalytics('overview', filters).then(setOverview); }, [filters]);
  useEffect(refresh, [refresh]);
  useEffect(() => { if (section === 'Calidad de datos') fetchAnalytics('quality').then(setQuality); }, [section]);
  return <main className="analytics-page">
    <div className="analytics-title"><div><span>INTELIGENCIA DE NEGOCIOS</span><h1>Analítica</h1><p>Lectura transversal y verificable del Rolling Forecast.</p></div><button onClick={refresh}>↻ Actualizar</button></div>
    <div className="global-filter-bar"><strong>Filtros globales</strong><label>Familia<select value={family} onChange={e => setFamily(e.target.value)} disabled={!metadata?.fields?.familia}><option value="">Todas</option>{metadata?.options?.familia?.map(x => <option key={x}>{x}</option>)}</select></label><label>Formato<select value={format} onChange={e => setFormat(e.target.value)} disabled={!metadata?.fields?.formato}><option value="">Todos</option>{metadata?.options?.formato?.map(x => <option key={x}>{x}</option>)}</select></label><span className="filter-context">{family || format ? 'Contexto personalizado' : 'Universo completo'} · {overview?.rows ?? 0} registros</span><button onClick={() => {setFamily(''); setFormat('')}}>Limpiar</button></div>
    <nav className="analytics-tabs">{sections.map(s => <button key={s} className={section===s?'active':''} onClick={() => setSection(s)}>{s}</button>)}</nav>
    {section === 'Calidad de datos' ? <section className="quality-grid"><AnalyticsCard title="Disponibilidad y calidad" subtitle="Fuente consolidada actual"><dl>{quality && Object.entries(quality.fields || {}).map(([k,v]) => <div key={k}><dt>{k}</dt><dd className={v?'available':'missing'}>{v || 'Datos no disponibles'}</dd></div>)}</dl><p>{quality?.records || 0} registros · {quality?.duplicate_sku ?? '—'} SKU duplicados · {quality?.missing_sku ?? '—'} SKU vacíos</p></AnalyticsCard></section> : <>
      <section className="kpi-grid">{overview && Object.entries(overview.kpis).map(([k,v]) => <div className="analytics-kpi" key={k}><span>{k.replaceAll('_',' ')}</span><b>{v == null ? 'Datos no disponibles' : fmt.format(v)}</b><small>{v == null ? 'Fuente insuficiente' : 'Fuente: planificacion_sop'}</small></div>)}</section>
      <section className="analytics-grid"><RankingCard filters={filters}/><RankingCard filters={filters} mode="bottom" initialLimit={10}/><ParetoCard filters={filters}/><AnalyticsCard title="Indicadores pendientes" subtitle="No se inventan valores ausentes"><ul className="availability-list">{overview && Object.entries(overview.availability).map(([k,v]) => <li key={k}><b>{k.replaceAll('_',' ')}</b><span>{v}</span></li>)}</ul></AnalyticsCard></section>
    </>}
  </main>;
}
