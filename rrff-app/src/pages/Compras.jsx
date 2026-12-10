import { useState, useEffect, useRef } from 'react';
import { fetchSOP, fetchMrpMateriales, fetchSiguientePi, generarPiProveedor } from '../api';
import * as XLSX from 'xlsx';
import SkuDetailModal from '../components/SkuDetailModal';
import {
  calculateBoxes,
  parsePiWorkbook,
  reconcilePiItems,
} from '../utils/piExcel';

// Helper: Obtener número de semana (ISO)
function getWeekNumber(d) {
  const date = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
  date.setUTCDate(date.getUTCDate() + 4 - (date.getUTCDay() || 7));
  const yearStart = new Date(Date.UTC(date.getUTCFullYear(), 0, 1));
  const weekNo = Math.ceil((((date - yearStart) / 86400000) + 1) / 7);
  return { year: date.getUTCFullYear(), week: weekNo };
}

// Helper: Obtener rango de fechas de la semana (Lunes a Domingo)
function getWeekDateRange(d) {
  const date = new Date(d);
  const day = date.getDay();
  const diffToMonday = date.getDate() - day + (day === 0 ? -6 : 1);
  const start = new Date(date.setDate(diffToMonday));
  const end = new Date(start.getTime());
  end.setDate(end.getDate() + 6);
  
  const getDayMonth = (dateObj) => {
    const months = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];
    return `${dateObj.getDate()} de ${months[dateObj.getMonth()]}`;
  };
  
  return `semana del ${getDayMonth(start)} al ${getDayMonth(end)}`;
}

// Helper: Obtener nombre de mes formateado
const MESES_ES = [
  'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
  'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre'
];

function getMonthLabel(d) {
  return `📅 ${MESES_ES[d.getMonth()]} ${d.getFullYear()}`;
}

const normalizePiSortText = value => String(value ?? '')
  .normalize('NFD')
  .replace(/[\u0300-\u036f]/g, '')
  .trim()
  .toUpperCase();

function getPiFamilyOrderCode(item) {
  const family = Array.isArray(item.familia_skus) ? item.familia_skus : [];
  const familyCodes = family
    .map(member => normalizePiSortText(member.codigo_femaco || member.sku))
    .filter(Boolean)
    .sort((a, b) => a.localeCompare(b, 'es', { numeric: true }));
  return familyCodes[0] || normalizePiSortText(item.codigo_femaco || item.sku);
}

function sortPiItems(items = []) {
  const formatRank = { LINEAL: 0, CR: 1 };
  return [...items].sort((a, b) => {
    const fieldsA = [normalizePiSortText(a.categoria), normalizePiSortText(a.subcategoria)];
    const fieldsB = [normalizePiSortText(b.categoria), normalizePiSortText(b.subcategoria)];
    for (let index = 0; index < fieldsA.length; index += 1) {
      const comparison = fieldsA[index].localeCompare(fieldsB[index], 'es', { numeric: true });
      if (comparison !== 0) return comparison;
    }

    const familyOrder = getPiFamilyOrderCode(a).localeCompare(
      getPiFamilyOrderCode(b), 'es', { numeric: true }
    );
    if (familyOrder !== 0) return familyOrder;

    const familyA = normalizePiSortText(a.clave_familia_compra || a.nombre_familia_maquila || a.codigo_femaco || a.sku);
    const familyB = normalizePiSortText(b.clave_familia_compra || b.nombre_familia_maquila || b.codigo_femaco || b.sku);
    const familyComparison = familyA.localeCompare(familyB, 'es', { numeric: true });
    if (familyComparison !== 0) return familyComparison;

    const rankA = formatRank[normalizePiSortText(a.formato_compra)] ?? 2;
    const rankB = formatRank[normalizePiSortText(b.formato_compra)] ?? 2;
    if (rankA !== rankB) return rankA - rankB;

    return normalizePiSortText(a.codigo_femaco || a.sku).localeCompare(
      normalizePiSortText(b.codigo_femaco || b.sku), 'es', { numeric: true }
    );
  });
}

function findPiItemIndex(items, target) {
  const sku = normalizePiSortText(target?.sku);
  const code = normalizePiSortText(target?.codigo_femaco);
  return items.findIndex(item => (
    (sku && normalizePiSortText(item.sku) === sku)
    || (code && normalizePiSortText(item.codigo_femaco) === code)
  ));
}

export default function Compras() {
  const [activeTab, setActiveTab] = useState('SOP'); // 'SOP' | 'MRP'
  const [data, setData] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  
  const [filterAlert, setFilterAlert] = useState('ALL');
  const [filterTransit, setFilterTransit] = useState('ALL');
  const [filterComparacion, setFilterComparacion] = useState('ALL');
  const [filterCrecimiento, setFilterCrecimiento] = useState('ALL');
  const [filterSearch, setFilterSearch] = useState('');
  const [filterCNY, setFilterCNY] = useState(false);
  const [groupBy, setGroupBy] = useState('MONTH'); // 'MONTH' | 'WEEK'
  const [selectedSku, setSelectedSku] = useState(null);

  // Estados para Emisión Directa de Proforma Invoice (PI)
  const [selectedSkusForPi, setSelectedSkusForPi] = useState(new Set());
  const [showPiModal, setShowPiModal] = useState(false);
  const [piForm, setPiForm] = useState({
    numero_pi: '',
    proveedor: 'PROVEEDOR PRINCIPAL',
    fecha_pedido: new Date().toISOString().split('T')[0],
    fecha_eta: '',
    lead_time_dias: 120,
    observacion: '',
    items: []
  });
  const [submittingPi, setSubmittingPi] = useState(false);
  const [piImportResult, setPiImportResult] = useState(null);
  const [piImportError, setPiImportError] = useState('');
  const [piImportLoading, setPiImportLoading] = useState(false);
  const piFileInputRef = useRef(null);

  // Estados para MRP de Insumos de Maquila
  const [mrpData, setMrpData] = useState([]);
  const [mrpResumen, setMrpResumen] = useState(null);
  const [mrpLoading, setMrpLoading] = useState(false);
  const [mrpFilter, setMrpFilter] = useState('ALL'); // 'ALL' | 'CRITICO' | 'ALERTA'

  const LEAD_TIME_DAYS = 120; // Lead time operativo vigente

  const loadSopData = async () => {
    setLoading(true);
    try {
      const sopData = await fetchSOP();
      setData(Array.isArray(sopData?.data) ? sopData.data : []);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const loadMrpData = async () => {
    setMrpLoading(true);
    try {
      const res = await fetchMrpMateriales();
      if (res && res.ok) {
        setMrpData(res.data || []);
        setMrpResumen(res.resumen || null);
      }
    } catch (err) {
      console.error("Error cargando MRP de insumos:", err);
    } finally {
      setMrpLoading(false);
    }
  };

  useEffect(() => {
    loadSopData();
    loadMrpData();
  }, []);

  // ── APLICAR FILTROS GLOBALES ──
  let filteredData = Array.isArray(data) ? data : [];
  const normalizedSearch = filterSearch.trim().toLocaleLowerCase('es-CL');
  if (normalizedSearch) {
    filteredData = filteredData.filter(s => (
      `${s.sku || ''} ${s.codigo_femaco || ''} ${s.nombre_producto || ''}`
        .toLocaleLowerCase('es-CL')
        .includes(normalizedSearch)
    ));
  }
  if (filterAlert !== 'ALL') {
    filteredData = filteredData.filter(s => s.nivel_alerta === filterAlert);
  }
  if (filterTransit === 'WITH') {
    filteredData = filteredData.filter(s => (s.cantidad_transito || 0) > 0);
  } else if (filterTransit === 'WITHOUT') {
    filteredData = filteredData.filter(s => (s.cantidad_transito || 0) === 0);
  }
  if (filterComparacion !== 'ALL') {
    if (filterComparacion === '>20%') {
      filteredData = filteredData.filter(s => (s.diferencia_porcentual_dinamica_legacy || 0) > 0.2);
    } else if (filterComparacion === 'SOLO_LEGACY') {
      filteredData = filteredData.filter(s => s.recomendacion_coincide === 'Legacy compra / Dinamica no compra');
    } else if (filterComparacion === 'SOLO_DINAMICA') {
      filteredData = filteredData.filter(s => s.recomendacion_coincide === 'Dinamica compra / Legacy no compra');
    } else if (filterComparacion === 'AMBAS') {
      filteredData = filteredData.filter(s => s.recomendacion_coincide === 'Ambas recomiendan comprar' || s.recomendacion_coincide === 'Ambas compran con diferencia superior al 20%');
    } else if (filterComparacion === 'SIN_ANALISIS') {
      filteredData = filteredData.filter(s => s.recomendacion_coincide === 'No comparable por falta de datos' || !s.recomendacion_coincide);
    }
  }
  if (filterCrecimiento !== 'ALL') {
    filteredData = filteredData.filter(s => {
      const chart = s.chart_24m;
      if (!chart || chart.length < 2) return false;
      const last = chart[chart.length - 1];
      const prev = chart[chart.length - 2];
      const m1 = last.mom_growth_pct || 0;
      const m2 = prev.mom_growth_pct || 0;

      if (filterCrecimiento === 'NEG_2M') {
        return m1 < 0 && m2 < 0;
      }
      if (filterCrecimiento === 'HIGH_50_2M') {
        return m1 > 50 && m2 > 50;
      }
      if (filterCrecimiento === 'ANOMALIES') {
        return (m1 < 0 && m2 < 0) || (m1 > 50 && m2 > 50);
      }
      return true;
    });
  }

  // Filtro específico para Compra Masiva Año Nuevo Chino
  if (filterCNY) {
    filteredData = filteredData.filter(s => (s.compra_masiva_cny_uds || 0) > 0);
  }

  const totalCNYUds = (Array.isArray(data) ? data : []).reduce(
    (acc, curr) => acc + (Number(curr.compra_masiva_cny_uds) || 0), 0
  );

  // ── 1. PROCESAR SUGERENCIAS AUTOMÁTICAS ──
  const sugList = filteredData.filter(s => (s.sugerencia_compra_inmediata_uds || 0) > 0 || (s.sugerencia_compra_dinamica || 0) > 0 || (filterCNY && (s.compra_masiva_cny_uds || 0) > 0));
  
  // ── PROCESAR REVISIONES (EXCEPCIONES) ──
  const revisionList = filteredData.filter(s => s.requiere_revision);
  
  const groupedSug = {};
  sugList.forEach(s => {
    // duracion_fisica_solo son MESES. 1 mes ~= 30.4 días.
    const daysToStockout = (s.duracion_fisica_solo || 0) * 30.4;
    const stockoutDate = new Date();
    stockoutDate.setDate(stockoutDate.getDate() + daysToStockout);
    
    const idealDate = new Date(stockoutDate);
    idealDate.setDate(idealDate.getDate() - LEAD_TIME_DAYS);
    
    s.idealDateObj = idealDate;
    
    // Si la fecha ideal ya pasó, la agrupamos como "URGENTE / ATRASADA"
    const hoy = new Date();
    let groupKey = '';
    let groupLabel = '';
    
    if (idealDate < hoy) {
      groupKey = '0000-URGENTE';
      groupLabel = '🚨 PEDIDOS ATRASADOS (Emitir YA)';
    } else if (groupBy === 'MONTH') {
      const year = idealDate.getFullYear();
      const monthNum = (idealDate.getMonth() + 1).toString().padStart(2, '0');
      groupKey = `${year}-${monthNum}`;
      groupLabel = getMonthLabel(idealDate);
    } else {
      const wk = getWeekNumber(idealDate);
      groupKey = `${wk.year}-W${wk.week.toString().padStart(2, '0')}`;
      groupLabel = `📅 ${getWeekDateRange(idealDate)}`;
    }

    if (!groupedSug[groupKey]) groupedSug[groupKey] = { label: groupLabel, items: [] };
    groupedSug[groupKey].items.push(s);
  });

  // ── 2. PROCESAR OBSERVACIONES HUMANAS ──
  // Regex para atrapar "comprar", "compra" + [palabras opcionales] + NUMERO
  const regexNum = /compr(?:ar|a)\s*(?:unas?\s+|unos?\s+|cajas?\s+|uds?\s*)?(\d+)/i;
  const obsList = [];
  
  (Array.isArray(data) ? data : []).forEach(s => {
    if (s.observacion && s.observacion.toLowerCase().includes('compra')) {
      const match = s.observacion.match(regexNum);
      const extraido = match ? match[1] : '';
      obsList.push({ ...s, extraido });
    }
  });

  // Ordenar grupos de sugerencias cronológicamente
  const sortedGroupKeys = Object.keys(groupedSug).sort();

    const handleExportExcel = (onlyUrgentes = false) => {
    // Hoja 1: Sugerencias Automáticas
    const wsSugData = [];
    const keysToExport = onlyUrgentes ? sortedGroupKeys.filter(k => k === '0000-URGENTE') : sortedGroupKeys;
    
    keysToExport.forEach(key => {
      const group = groupedSug[key];

      // Ordenar para el Excel: Categoria -> Familia Maquila -> Fecha
      const sortedItems = [...group.items].sort((a, b) => {
        const catA = a.categoria || '';
        const catB = b.categoria || '';
        if (catA < catB) return -1;
        if (catA > catB) return 1;
        
        const fListA = a.familia_skus || a.familia_maquila || [];
        const fListB = b.familia_skus || b.familia_maquila || [];
        const famA = fListA.length > 1 ? fListA.map(c => c.sku).sort().join('-') : '';
        const famB = fListB.length > 1 ? fListB.map(c => c.sku).sort().join('-') : '';
        if (famA && !famB) return -1;
        if (!famA && famB) return 1;
        if (famA && famB && famA !== famB) return famA.localeCompare(famB);

        return a.idealDateObj - b.idealDateObj;
      });

      sortedItems.forEach(s => {
        const fList = s.familia_skus || s.familia_maquila || [];
        const isMaq = s.es_maquilable === true || fList.length > 1;
        const esMaquilable = isMaq ? 'Sí' : 'No';
        const stockFamilia = isMaq && s.stock_bruto_familia != null ? s.stock_bruto_familia : (s.stock_act || 0);
        const familiaStr = fList.length > 1
          ? fList.map(c => `${c.sku || c.codigo_femaco} (Stk: ${c.stock_act || 0})`).join(' | ')
          : '';
        
        wsSugData.push({
          'Grupo': group.label,
          'SKU': s.sku,
          'Código Femaco': s.codigo_femaco || '',
          'Nombre de Producto': s.nombre_producto,
          'Es Maquilable': esMaquilable,
          'Stock Total Familia Maquila': stockFamilia,
          'Hermanos (Componentes)': familiaStr,
          'Formato': s.formato_compra || 'LINEAL',
          'Ventas 4 sem': s.total_4_sem_verificado || 0,
          'Stock': s.stock_act || 0,
          'Demanda espera 4 meses': s.demanda_espera_4_meses || 0,
          'Maquila recibida': s.maquila_recibida_4_meses || 0,
          'Maquila destinada': s.maquila_destinada_4_meses || 0,
          'Stock estimado llegada': s.stock_estimado_llegada || 0,
          'Cobertura objetivo meses': s.meses_cobertura_objetivo || 5.4,
          'Stock objetivo': s.stock_objetivo || 0,
          'Sugerencia bruta': s.sugerencia_bruta || 0,
          'Total compra familia': s.familia_compra_total || 0,
          'Duración': Number(s.duracion_fisica_solo || 0).toFixed(1),
          'Sugerido (Uds)': s.sugerencia_compra_inmediata_uds || 0,
          'Compra Masiva Año Nuevo Chino (Feb-Abr)': s.compra_masiva_cny_uds || 0
        });
      });
    });
    
    // Hoja 2: Observaciones Manuales
    const wsObsData = obsList.map(s => {
      const fList = s.familia_skus || s.familia_maquila || [];
      const isMaq = s.es_maquilable === true || fList.length > 1;
      const esMaquilable = isMaq ? 'Sí' : 'No';
      const stockFamilia = isMaq && s.stock_bruto_familia != null ? s.stock_bruto_familia : (s.stock_act || 0);
      const familiaStr = fList.length > 1
          ? fList.map(c => `${c.sku || c.codigo_femaco} (Stock: ${c.stock_act || 0}, Venta/mes: ${c.ritmo_mensual || 0})`).join(', ')
          : '';
      return {
        'SKU': s.sku,
        'Código Femaco': s.codigo_femaco || '',
        'Nombre de Producto': s.nombre_producto,
        'Es Maquilable': esMaquilable,
        'Stock Total Familia Maquila': stockFamilia,
        'U/E': s.ump || '',
        'Ventas 4 sem': s.total_4_sem_verificado || 0,
        'Stock': s.stock_act || 0,
        'Duración': Number(s.duracion_fisica_solo || 0).toFixed(1),
        'Observación Original': s.observacion || '',
        'Detalle Hermanos': familiaStr,
        'Extracción (Uds)': s.extraido || '?'
      };
    });

    // Hoja 3: Resumen
    const wsResumenData = [];
    keysToExport.forEach(key => {
      const group = groupedSug[key];
      const sortedItems = [...group.items].sort((a, b) => {
        const fListA = a.familia_skus || a.familia_maquila || [];
        const fListB = b.familia_skus || b.familia_maquila || [];
        const famA = fListA.length > 1 ? 'A' : 'B';
        const famB = fListB.length > 1 ? 'A' : 'B';
        if (famA !== famB) return famA.localeCompare(famB);
        return a.sku.localeCompare(b.sku);
      });

      sortedItems.forEach(s => {
        const sugerido = s.sugerencia_compra_inmediata_uds || 0;
        const dinamico = s.sugerencia_compra_dinamica || 0;
        const diferencia = dinamico - sugerido;
        const fList = s.familia_skus || s.familia_maquila || [];
        const isMaq = s.es_maquilable === true || fList.length > 1;
        const esMaquilable = isMaq ? 'Sí' : 'No';
        const stockFamilia = isMaq && s.stock_bruto_familia != null ? s.stock_bruto_familia : (s.stock_act || 0);
        wsResumenData.push({
          'SKU': s.sku,
          'Código Femaco': s.codigo_femaco || '',
          'Grupo': group.label,
          'Es Maquilable': esMaquilable,
          'Stock Total Familia Maquila': stockFamilia,
          'Formato': s.formato_compra || 'LINEAL',
          'Ventas 4 sem': s.total_4_sem_verificado || 0,
          'Stock': s.stock_act || 0,
          'Demanda espera 4 meses': s.demanda_espera_4_meses || 0,
          'Maquila recibida': s.maquila_recibida_4_meses || 0,
          'Maquila destinada': s.maquila_destinada_4_meses || 0,
          'Stock estimado llegada': s.stock_estimado_llegada || 0,
          'Cobertura objetivo meses': s.meses_cobertura_objetivo || 5.4,
          'Stock objetivo': s.stock_objetivo || 0,
          'Sugerencia bruta': s.sugerencia_bruta || 0,
          'Total compra familia': s.familia_compra_total || 0,
          'Duración': Number(s.duracion_fisica_solo || 0).toFixed(1),
          'Sugerido (Uds)': sugerido,
          'Sugerido Dinámico (Uds)': dinamico,
          'Diferencia (Dinámico - Sugerido)': diferencia,
          'Compra Masiva Año Nuevo Chino (Feb-Abr)': s.compra_masiva_cny_uds || 0
        });
      });
    });

    const wb = XLSX.utils.book_new();
    
    if (wsSugData.length > 0) {
      const wsSug = XLSX.utils.json_to_sheet(wsSugData);
      XLSX.utils.book_append_sheet(wb, wsSug, 'Sugerencias Automáticas');
    }
    
    if (wsObsData.length > 0) {
      const wsObs = XLSX.utils.json_to_sheet(wsObsData);
      XLSX.utils.book_append_sheet(wb, wsObs, 'Notas Manuales');
    }

    if (wsResumenData.length > 0) {
      const wsResumen = XLSX.utils.json_to_sheet(wsResumenData);
      XLSX.utils.book_append_sheet(wb, wsResumen, 'Resumen');
    }

    if (wsSugData.length === 0 && wsObsData.length === 0) {
      alert("No hay datos para exportar.");
      return;
    }

    XLSX.writeFile(wb, 'Plan_de_Compras.xlsx');
  };

  const handleOpenPiModal = async (customItems = null) => {
    let itemsToInclude = [];
    if (customItems && customItems.length > 0) {
      itemsToInclude = customItems;
    } else if (selectedSkusForPi.size > 0) {
      itemsToInclude = filteredData.filter(s => selectedSkusForPi.has(s.sku));
    } else {
      const urgentes = groupedSug['0000-URGENTE'] ? groupedSug['0000-URGENTE'].items : [];
      if (urgentes.length === 0 && sugList.length === 0) {
        alert("Selecciona al menos un SKU marcando su casilla para emitir una PI.");
        return;
      }
      itemsToInclude = urgentes.length > 0 ? urgentes : sugList.slice(0, 10);
    }

    const defaultEta = new Date();
    defaultEta.setDate(defaultEta.getDate() + LEAD_TIME_DAYS);
    const etaStr = defaultEta.toISOString().split('T')[0];
    let piNum = '19CL09067';
    try {
      const nextPi = await fetchSiguientePi();
      piNum = nextPi?.numero_pi || piNum;
    } catch (err) {
      alert(`No se pudo consultar el correlativo de PI: ${err.message}`);
      return;
    }

    const itemsFormatted = sortPiItems(itemsToInclude.map(s => {
      const sug = Number(s.sugerencia_compra_inmediata_uds || s.compra_masiva_cny_uds || 0);
      const qtty = Number(s.ump || 1);
      const roundedQty = qtty > 1 ? Math.ceil(sug / qtty) * qtty : sug;
      return {
        sku: s.sku,
        codigo_femaco: s.codigo_femaco || s.sku,
        nombre_producto: s.nombre_producto || '',
        descripcion_ingles: s.descripcion_ingles || '',
        categoria: s.categoria || '',
        subcategoria: s.subcategoria || '',
        formato_compra: s.formato_compra || 'LINEAL',
        clave_familia_compra: s.clave_familia_compra || '',
        nombre_familia_maquila: s.nombre_familia_maquila || '',
        familia_skus: s.familia_skus || [],
        unidades_sugeridas: roundedQty,
        cantidad: roundedQty,
        qtty: qtty,
        cajas: calculateBoxes(roundedQty, qtty)
      };
    }));

    setPiForm({
      numero_pi: piNum,
      proveedor: 'PROVEEDOR PRINCIPAL',
      fecha_pedido: new Date().toISOString().split('T')[0],
      fecha_eta: etaStr,
      lead_time_dias: LEAD_TIME_DAYS,
      observacion: 'Emisión automática de PI generada desde Plan de Compras S&OP',
      items: itemsFormatted
    });
    setPiImportResult(null);
    setPiImportError('');
    setShowPiModal(true);
  };

  const handleUpdatePiItemQty = (index, newQty) => {
    const val = Math.max(0, parseInt(newQty) || 0);
    setPiForm(prev => {
      const newItems = [...prev.items];
      newItems[index] = {
        ...newItems[index],
        cantidad: val,
        cajas: calculateBoxes(val, newItems[index].qtty)
      };
      return { ...prev, items: newItems };
    });
  };

  const handleUpdatePiItemBoxes = (index, newBoxes) => {
    const boxes = Math.max(0, Number(newBoxes) || 0);
    setPiForm(prev => {
      const newItems = [...prev.items];
      const qtty = Number(newItems[index].qtty) || 1;
      newItems[index] = {
        ...newItems[index],
        cajas: boxes,
        cantidad: Math.round(boxes * qtty)
      };
      return { ...prev, items: newItems };
    });
  };

  const handlePiExcelUpload = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setPiImportLoading(true);
    setPiImportError('');
    try {
      const workbook = XLSX.read(await file.arrayBuffer(), { type: 'array', cellDates: true });
      const parsed = parsePiWorkbook(workbook, XLSX, piForm.numero_pi);
      const reconciliation = reconcilePiItems(piForm.items, parsed.items, data);
      setPiForm(prev => ({ ...prev, items: sortPiItems(reconciliation.items) }));
      setPiImportResult({
        ...reconciliation,
        format: parsed.format,
        fileName: file.name,
        conflicts: reconciliation.conflicts,
      });
    } catch (err) {
      setPiImportResult(null);
      setPiImportError(err.message || 'No se pudo leer el Excel de la PI.');
    } finally {
      setPiImportLoading(false);
      event.target.value = '';
    }
  };

  const handleResolvePiConflict = (conflictKey, choice) => {
    const conflict = piImportResult?.conflicts?.find(item => item.key === conflictKey);
    if (!conflict) return;
    const selectedItem = choice === 'EXCEL' ? conflict.imported : conflict.current;
    setPiForm(form => {
      const newItems = [...form.items];
      const itemIndex = findPiItemIndex(newItems, conflict.current);
      if (itemIndex < 0) return form;
      newItems[itemIndex] = {
        ...selectedItem,
        cajas: calculateBoxes(selectedItem.cantidad, selectedItem.qtty),
        importedFromExcel: choice === 'EXCEL',
        qttyChanged: choice === 'EXCEL' && conflict.qttyChanged,
        qttyOriginal: conflict.current.qtty,
      };
      return { ...form, items: sortPiItems(newItems) };
    });
    setPiImportResult(prev => ({
      ...prev,
      conflicts: prev.conflicts.map(item => (
        item.key === conflictKey ? { ...item, choice } : item
      )),
    }));
  };

  const handleRemovePiItem = (index) => {
    setPiForm(prev => ({
      ...prev,
      items: prev.items.filter((_, i) => i !== index)
    }));
  };

  const handleDownloadPiExcel = () => {
    if (!piForm.items || piForm.items.length === 0) {
      alert('No hay ítems para descargar.');
      return;
    }

    const rows = piForm.items.map(it => ({
      'NÚMERO PI': piForm.numero_pi || '',
      'COD INTERNO': it.codigo_femaco || '',
      'SKU': it.sku || '',
      'DESCRIPTION (ENGLISH)': it.descripcion_ingles || '',
      'DESCRIPCIÓN (ESPAÑOL)': it.nombre_producto || '',
      'CANTIDAD': Number(it.cantidad) || 0,
      'CAJAS': calculateBoxes(it.cantidad, it.qtty),
      'QTTY (UNIDAD EMPAQUE)': Number(it.qtty) || 1
    }));
    const worksheet = XLSX.utils.json_to_sheet(rows, {
      header: ['NÚMERO PI', 'COD INTERNO', 'SKU', 'DESCRIPTION (ENGLISH)', 'DESCRIPCIÓN (ESPAÑOL)', 'CANTIDAD', 'CAJAS', 'QTTY (UNIDAD EMPAQUE)']
    });
    worksheet['!cols'] = [
      { wch: 16 }, { wch: 18 }, { wch: 18 }, { wch: 55 }, { wch: 55 }, { wch: 14 }, { wch: 12 }, { wch: 24 }
    ];
    const workbook = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(workbook, worksheet, 'PI');
    XLSX.writeFile(workbook, `${piForm.numero_pi || 'PI'}.xlsx`);
  };

  const handleConfirmSubmitPi = async (e) => {
    e.preventDefault();
    if (!piForm.numero_pi.trim()) {
      alert("Por favor ingresa un número de PI.");
      return;
    }
    if (!piForm.items || piForm.items.length === 0) {
      alert("No hay ítems en la PI.");
      return;
    }
    if (piForm.items.some(item => Number(item.cantidad) <= 0)) {
      alert("Todos los productos deben tener una cantidad de unidades mayor que cero.");
      return;
    }
    const unresolved = piImportResult?.conflicts?.filter(item => !item.choice) || [];
    if (unresolved.length > 0) {
      alert(`Debes resolver las ${unresolved.length} diferencias del Excel antes de emitir la PI.`);
      return;
    }
    setSubmittingPi(true);
    try {
      const res = await generarPiProveedor(piForm);
      alert(`✅ ${res.mensaje || 'PI emitida con éxito e inyectada a Tránsito.'}`);
      setShowPiModal(false);
      setSelectedSkusForPi(new Set());
      loadSopData();
    } catch (err) {
      alert("Error al emitir la PI: " + err.message);
    } finally {
      setSubmittingPi(false);
    }
  };

  const toggleSkuSelection = (sku) => {
    setSelectedSkusForPi(prev => {
      const next = new Set(prev);
      if (next.has(sku)) next.delete(sku);
      else next.add(sku);
      return next;
    });
  };

  const toggleGroupSelection = (groupItems) => {
    setSelectedSkusForPi(prev => {
      const next = new Set(prev);
      const allSelected = groupItems.every(it => next.has(it.sku));
      if (allSelected) {
        groupItems.forEach(it => next.delete(it.sku));
      } else {
        groupItems.forEach(it => next.add(it.sku));
      }
      return next;
    });
  };

  return (
    <div className="content-area">
      <main className="main-panel" style={{ maxWidth: '1200px', margin: '0 auto', width: '100%' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 800, margin: 0 }}>🛒 Plan de Compras</h1>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <div style={{ fontSize: '0.85rem', color: '#666', background: '#fff', padding: '6px 12px', borderRadius: 20, border: '1px solid #ddd', display: 'flex', flexDirection: 'column' }}>
              <span>⏱ Lead time estándar de reposición: <b>120 días</b></span>
              <span style={{ fontSize: '0.75rem', fontStyle: 'italic', marginTop: '2px' }}>Valor operativo provisional. Las ETA reales tienen prioridad cuando están disponibles.</span>
            </div>
            <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
              <button
                onClick={() => handleOpenPiModal()}
                style={{
                  padding: '8px 16px', background: '#2563eb', color: '#fff', border: 'none',
                  borderRadius: 8, cursor: 'pointer', fontWeight: 'bold', display: 'flex', alignItems: 'center', gap: 8,
                  boxShadow: '0 2px 4px rgba(37,99,235,0.25)'
                }}
                title="Generar PI formal para inyectar a Tránsito">
                <span>📝 Emitir PI</span>
                {selectedSkusForPi.size > 0 && (
                  <span style={{ background: '#fff', color: '#2563eb', padding: '1px 7px', borderRadius: 12, fontSize: '0.75rem', fontWeight: 800 }}>
                    {selectedSkusForPi.size}
                  </span>
                )}
              </button>
              <button 
                onClick={() => handleExportExcel(false)}
                style={{ padding: '8px 16px', background: '#1d6b3e', color: '#fff', border: 'none', borderRadius: 8, cursor: 'pointer', fontWeight: 'bold' }}>
                📥 Excel (Todo)
              </button>
              <button 
                onClick={() => handleExportExcel(true)}
                style={{ padding: '8px 16px', background: '#d32f2f', color: '#fff', border: 'none', borderRadius: 8, cursor: 'pointer', fontWeight: 'bold' }}>
                📥 Excel (Urgentes)
              </button>
            </div>
          </div>
        </div>

        {/* ── NAVEGACIÓN DE PESTAÑAS S&OP vs MRP ── */}
        <div style={{ display: 'flex', gap: 12, borderBottom: '2px solid #e2e8f0', marginBottom: 20 }}>
          <button
            onClick={() => setActiveTab('SOP')}
            style={{
              background: 'none', border: 'none', padding: '10px 18px', cursor: 'pointer',
              fontSize: '1rem', fontWeight: 700,
              color: activeTab === 'SOP' ? '#1d6b3e' : '#64748b',
              borderBottom: activeTab === 'SOP' ? '3px solid #1d6b3e' : 'none'
            }}>
            🛒 Abastecimiento S&OP (Productos)
          </button>
          <button
            onClick={() => {
              setActiveTab('MRP');
              if (mrpData.length === 0) loadMrpData();
            }}
            style={{
              background: 'none', border: 'none', padding: '10px 18px', cursor: 'pointer',
              fontSize: '1rem', fontWeight: 700,
              color: activeTab === 'MRP' ? '#9333ea' : '#64748b',
              borderBottom: activeTab === 'MRP' ? '3px solid #9333ea' : 'none',
              display: 'flex', alignItems: 'center', gap: 6
            }}>
            <span>📦 MRP Insumos de Maquila</span>
            {mrpResumen && mrpResumen.criticos > 0 && (
              <span style={{ background: '#ef4444', color: '#fff', padding: '1px 6px', borderRadius: 10, fontSize: '0.7rem', fontWeight: 800 }}>
                {mrpResumen.criticos} críticos
              </span>
            )}
          </button>
        </div>

        {/* ── CONTENIDO PRINCIPAL: S&OP vs MRP ── */}
        {activeTab === 'SOP' ? (
          <>
            {/* ── ADVERTENCIA DE REGLAS ── */}
            <div style={{ backgroundColor: '#fff3cd', border: '1px solid #ffeeba', color: '#856404', padding: '15px 20px', borderRadius: '8px', marginBottom: '25px', fontSize: '0.9rem', lineHeight: '1.5' }}>
              <h4 style={{ margin: '0 0 10px 0', fontSize: '1rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
                ⚠️ Precaución: Reglas de Cálculo del Motor
              </h4>
          <p style={{ margin: '0 0 8px 0' }}>Estas sugerencias de compra se generan de forma automática basándose en las siguientes reglas:</p>
          <ul style={{ margin: 0, paddingLeft: '20px' }}>
            <li><b>Target de Cobertura:</b> Las sugerencias cubren como mínimo <b>5,4 meses</b>. Si el crecimiento mensual del SKU es igual o superior al <b>5%</b>, se agrega <b>1 mes extra</b> (6,4 meses en total).</li>
            <li><b>Lead Time (Tránsito):</b> Se asume que los pedidos tardan <b>{LEAD_TIME_DAYS} días</b> en llegar.</li>
            <li><b>Ritmo de Venta:</b> El consumo mensual estimado se calcula en base al pico máximo histórico mensual del SKU.</li>
            <li><b>Filtro de Tránsito:</b> Si un SKU tiene al menos 1 unidad ya en tránsito (estado Morado), <b>NO</b> se sugiere volver a comprar.</li>
            <li><b>Disparador (Trigger):</b> Solo se sugiere comprar cuando el stock proyectado cae por debajo de 4 meses (Amarillo, Naranja o Rojo).</li>
          </ul>
        </div>

        {/* ── BANNER GESTIÓN POR MAQUILA ── */}
        <div style={{ backgroundColor: '#ebf8ff', border: '1px solid #90cdf4', color: '#2b6cb0', padding: '15px 20px', borderRadius: '8px', marginBottom: '25px', fontSize: '0.9rem', lineHeight: '1.5' }}>
          <h4 style={{ margin: '0 0 8px 0', fontSize: '1rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
            🏭 Gestión y transformación durante la espera
          </h4>
          <p style={{ margin: 0 }}>
            El stock familiar puede transformarse para cubrir déficits durante los cuatro meses de espera. Se atiende primero la mayor demanda y, entre las recetas disponibles, se elige el origen con menor costo total de conversión. Esto <b>no reemplaza la compra individual</b>: cada formato repone su propia cobertura al llegar el contenedor. Un SKU queda sin compra únicamente si su stock proyectado al arribo ya cubre su objetivo.
          </p>
        </div>

        {/* ── BANNER AÑO NUEVO CHINO (FEBRERO) ── */}
        <div style={{ backgroundColor: '#fff5f5', border: '1px solid #feb2b2', color: '#9b2c2c', padding: '15px 20px', borderRadius: '8px', marginBottom: '25px', fontSize: '0.9rem', lineHeight: '1.5' }}>
          <h4 style={{ margin: '0 0 8px 0', fontSize: '1rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
            🏮 Recomendación Estratégica: Compra Masiva por Año Nuevo Chino (Febrero)
          </h4>
          <p style={{ margin: '0 0 6px 0' }}>
            Las fábricas y puertos en China cierran durante semanas en febrero. Con el lead time de importación de <b>120 días</b>, los pedidos que deban arribar en <b>Febrero, Marzo y Abril</b> deben ordenarse anticipadamente en una sola <b>Compra Masiva Proyectada</b>.
          </p>
          <div style={{ display: 'flex', gap: 15, alignItems: 'center', marginTop: 10, flexWrap: 'wrap' }}>
            <span style={{ background: '#c53030', color: '#fff', padding: '4px 12px', borderRadius: 20, fontWeight: 'bold', fontSize: '0.85rem' }}>
              Volumen Consolidado Sugerido (Feb-Abr): {Number(totalCNYUds).toLocaleString('es-CL')} uds
            </span>
            <button
              onClick={() => setFilterCNY(!filterCNY)}
              style={{ padding: '6px 12px', background: filterCNY ? '#742a2a' : '#fff', color: filterCNY ? '#fff' : '#c53030', border: '1px solid #c53030', borderRadius: 6, cursor: 'pointer', fontWeight: 'bold', fontSize: '0.8rem' }}>
              {filterCNY ? '✓ Mostrando solo compras CNY' : '🏮 Filtrar solo SKUs con compra CNY'}
            </button>
          </div>
        </div>

        {loading ? (
          <div className="loader-wrap"><div className="spinner" /></div>
        ) : error ? (
          <div className="upload-result err">❌ {error}</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 30 }}>
            
            {/* ── FILTROS ── */}
            <div style={{ display: 'flex', gap: 15, flexWrap: 'wrap', alignItems: 'flex-end', background: '#fff', padding: 15, borderRadius: 8, border: '1px solid #ddd' }}>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5, minWidth: 280, flex: '1 1 320px' }}>
                <label htmlFor="purchase-search" style={{ fontSize: '0.8rem', fontWeight: 'bold', color: '#555' }}>Buscar producto</label>
                <input
                  id="purchase-search"
                  type="search"
                  value={filterSearch}
                  onChange={e => setFilterSearch(e.target.value)}
                  placeholder="SKU, código Femaco o descripción…"
                  style={{ padding: '7px 11px', borderRadius: 4, border: '1px solid #aaa', width: '100%' }}
                />
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                <label style={{ fontSize: '0.8rem', fontWeight: 'bold', color: '#555' }}>Nivel Alerta</label>
                <select value={filterAlert} onChange={e => setFilterAlert(e.target.value)} style={{ padding: '6px 10px', borderRadius: 4, border: '1px solid #ccc' }}>
                  <option value="ALL">Todas</option>
                  <option value="ROJO">🔴 Rojo</option>
                  <option value="NARANJA">🟠 Naranja</option>
                  <option value="AMARILLO">🟡 Amarillo</option>
                  <option value="MORADO">🟣 Morado</option>
                  <option value="VERDE">🟢 Verde</option>
                </select>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                <label style={{ fontSize: '0.8rem', fontWeight: 'bold', color: '#555' }}>Tránsito</label>
                <select value={filterTransit} onChange={e => setFilterTransit(e.target.value)} style={{ padding: '6px 10px', borderRadius: 4, border: '1px solid #ccc' }}>
                  <option value="ALL">Todos</option>
                  <option value="WITH">Con Tránsito (&gt;0)</option>
                  <option value="WITHOUT">Sin Tránsito (0)</option>
                </select>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                <label style={{ fontSize: '0.8rem', fontWeight: 'bold', color: '#555' }}>Comparación Modelos</label>
                <select value={filterComparacion} onChange={e => setFilterComparacion(e.target.value)} style={{ padding: '6px 10px', borderRadius: 4, border: '1px solid #ccc', background: '#e3f2fd' }}>
                  <option value="ALL">Todas</option>
                  <option value=">20%">Diferencia &gt;20%</option>
                  <option value="AMBAS">Ambos sugieren comprar</option>
                  <option value="SOLO_LEGACY">Solo Oficial (Legacy) compra</option>
                  <option value="SOLO_DINAMICA">Solo Dinámico compra</option>
                  <option value="SIN_ANALISIS">Sin análisis dinámico</option>
                </select>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                <label style={{ fontSize: '0.8rem', fontWeight: 'bold', color: '#555' }}>Crecimiento 2M</label>
                <select value={filterCrecimiento} onChange={e => setFilterCrecimiento(e.target.value)} style={{ padding: '6px 10px', borderRadius: 4, border: '1px solid #ccc' }}>
                  <option value="ALL">Todos</option>
                  <option value="ANOMALIES">Anomalías (Negativo o &gt;50%)</option>
                  <option value="NEG_2M">Crecimiento Negativo (2M)</option>
                  <option value="HIGH_50_2M">Crecimiento &gt;50% (2M)</option>
                </select>
              </div>

              {/* Selector de Agrupación (Mes / Semana) */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                <label style={{ fontSize: '0.8rem', fontWeight: 'bold', color: '#555' }}>Agrupación</label>
                <div style={{ display: 'flex', gap: 4 }}>
                  <button
                    type="button"
                    onClick={() => setGroupBy('MONTH')}
                    style={{
                      padding: '6px 12px',
                      borderRadius: 4,
                      border: '1.5px solid ' + (groupBy === 'MONTH' ? '#1d6b3e' : '#cbd5e1'),
                      background: groupBy === 'MONTH' ? '#1d6b3e' : '#ffffff',
                      color: groupBy === 'MONTH' ? '#ffffff' : '#475569',
                      fontWeight: 700,
                      fontSize: '0.8rem',
                      cursor: 'pointer'
                    }}
                    title="Agrupar compras por Mes calendario"
                  >
                    📅 Por Mes
                  </button>
                  <button
                    type="button"
                    onClick={() => setGroupBy('WEEK')}
                    style={{
                      padding: '6px 12px',
                      borderRadius: 4,
                      border: '1.5px solid ' + (groupBy === 'WEEK' ? '#1d6b3e' : '#cbd5e1'),
                      background: groupBy === 'WEEK' ? '#1d6b3e' : '#ffffff',
                      color: groupBy === 'WEEK' ? '#ffffff' : '#475569',
                      fontWeight: 700,
                      fontSize: '0.8rem',
                      cursor: 'pointer'
                    }}
                    title="Agrupar compras por Semana ISO"
                  >
                    📆 Por Semana
                  </button>
                </div>
              </div>
            </div>

            {/* ── SECCIÓN 1: SUGERENCIAS AUTOMÁTICAS ── */}
            <section>
              <h2 style={{ fontSize: '1.2rem', color: '#1d6b3e', marginBottom: 16, display: 'flex', alignItems: 'center', gap: 8 }}>
                🤖 Sugerencias del Motor
              </h2>
              
              {sortedGroupKeys.length === 0 ? (
                <div style={{ padding: 30, textAlign: 'center', background: '#f9f9f9', borderRadius: 8, color: '#888' }}>
                  No hay sugerencias de compra automáticas activas en este momento.
                </div>
              ) : (
                sortedGroupKeys.map(key => {
                  const group = groupedSug[key];
                  // Ordenar ítems dentro del grupo: Categoría -> Familia Maquila -> Fecha ideal
                  group.items.sort((a, b) => {
                    const catA = a.categoria || '';
                    const catB = b.categoria || '';
                    if (catA < catB) return -1;
                    if (catA > catB) return 1;
                    
                    const famA = a.nombre_familia_maquila || (a.familia_skus && a.familia_skus.length > 1 ? (a.familia_skus[0].codigo_femaco || a.familia_skus[0].sku) : '');
                    const famB = b.nombre_familia_maquila || (b.familia_skus && b.familia_skus.length > 1 ? (b.familia_skus[0].codigo_femaco || b.familia_skus[0].sku) : '');
                    if (famA && !famB) return -1;
                    if (!famA && famB) return 1;
                    if (famA && famB && famA !== famB) return famA.localeCompare(famB);

                    return a.idealDateObj - b.idealDateObj;
                  });
                  
                  const isUrgente = key === '0000-URGENTE';
                  
                  return (
                    <details key={key} open={isUrgente} style={{ marginBottom: 12, border: '1px solid var(--border)', borderRadius: 8, overflow: 'hidden', background: '#fff' }}>
                      <summary style={{ padding: '12px 16px', background: isUrgente ? '#FFEBEC' : '#f9f9f9', cursor: 'pointer', fontWeight: 700, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <div style={{ color: isUrgente ? '#E63946' : '#333' }}>
                          {group.label} 
                          <span style={{ marginLeft: 16, fontSize: '0.85rem', fontWeight: 'normal', color: 'var(--gray)' }}>
                            ({group.items.length} SKUs sugeridos)
                          </span>
                        </div>
                      </summary>
                      <div style={{ overflowX: 'auto', borderTop: '1px solid var(--border)' }}>
                        <table className="preview-table" style={{ margin: 0, border: 'none', borderRadius: 0 }}>
                          <thead>
                            <tr>
                              <th style={{ width: 36, textAlign: 'center' }}>
                                <input
                                  type="checkbox"
                                  title="Seleccionar todo el grupo"
                                  checked={group.items.length > 0 && group.items.every(it => selectedSkusForPi.has(it.sku))}
                                  onChange={() => toggleGroupSelection(group.items)}
                                />
                              </th>
                              <th>SKU / Cód. Femaco</th>
                              <th>Categoría</th>
                              <th>Estado & Maquila</th>
                              <th>Cobertura</th>
                              <th>Tránsito</th>
                              <th>Proyeccion 4 meses</th>
                              <th style={{ background: '#e8f5e9', borderLeft: '2px solid #a5d6a7', color: '#1b5e20' }}>Compra proyectada</th>
                              <th style={{ background: '#ffebee', color: '#b71c1c', borderLeft: '2px solid #ef9a9a' }}>🏮 Masiva CNY (Feb-Abr)</th>
                              <th style={{ background: '#e3f2fd', color: '#0d47a1' }}>Dinámico (Exp.)</th>
                              <th style={{ background: '#f5f5f5', color: '#333' }}>Comparativa</th>
                              <th>Detalle</th>
                            </tr>
                          </thead>
                          <tbody>
                            {group.items.map(s => {
                              const stockoutDate = new Date(s.idealDateObj);
                              stockoutDate.setDate(stockoutDate.getDate() + LEAD_TIME_DAYS);
                              const isMaq = Boolean(s.es_maquilable || (s.familia_skus && s.familia_skus.length > 1));
                              const movimientoMaquila = Number(s.maquila_recibida_4_meses || 0) > 0 || Number(s.maquila_destinada_4_meses || 0) > 0;
                              
                              return (
                                <tr key={s.sku} style={isMaq ? { background: '#fdfbfe' } : {}}>
                                  <td style={{ textAlign: 'center' }}>
                                    <input
                                      type="checkbox"
                                      checked={selectedSkusForPi.has(s.sku)}
                                      onChange={() => toggleSkuSelection(s.sku)}
                                    />
                                  </td>
                                  <td style={isMaq ? { borderLeft: '3px solid #9333ea' } : {}}>
                                    <div>
                                      <b>{s.sku}</b>
                                      {s.codigo_femaco && s.codigo_femaco !== s.sku && (
                                        <span style={{ marginLeft: 6, fontSize: '0.75rem', color: '#0369a1', fontWeight: 700 }}>
                                          [{s.codigo_femaco}]
                                        </span>
                                      )}
                                    </div>
                                    <div style={{ marginTop: 3, fontSize: '0.7rem', fontWeight: 800, color: '#475569' }}>
                                      FORMATO: {s.formato_compra || 'LINEAL'}
                                    </div>
                                    <div style={{ fontSize: '0.75rem', color: '#666', maxWidth: 180, whiteSpace: 'normal' }}>{s.nombre_producto}</div>
                                    {isMaq && (
                                      <div style={{ marginTop: 4, display: 'inline-flex', alignItems: 'center', gap: 4, background: '#f3e8ff', padding: '1px 6px', borderRadius: 4, fontSize: '0.68rem', color: '#6b21a8', fontWeight: 600, border: '1px solid #d8b4fe' }}>
                                        🧩 {s.nombre_familia_maquila || 'Familia Maquila'} ({s.familia_skus?.length || 1} SKUs)
                                      </div>
                                    )}
                                  </td>
                                  <td style={{ fontSize: '0.8rem', maxWidth: 120 }}>{s.categoria || '—'}</td>
                                  <td style={{ verticalAlign: 'top' }}>
                                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                                        <span style={{ 
                                          padding: '2px 8px', borderRadius: 12, fontSize: '0.75rem', fontWeight: 'bold', width: 'fit-content',
                                          background: s.nivel_alerta === 'ROJO' ? '#ffebee' : s.nivel_alerta === 'NARANJA' ? '#fff3e0' : s.nivel_alerta === 'AMARILLO' ? '#fffde7' : s.nivel_alerta === 'MORADO' ? '#f3e5f5' : '#e8f5e9',
                                          color: s.nivel_alerta === 'ROJO' ? '#c62828' : s.nivel_alerta === 'NARANJA' ? '#ef6c00' : s.nivel_alerta === 'AMARILLO' ? '#f57f17' : s.nivel_alerta === 'MORADO' ? '#6a1b9a' : '#2e7d32'
                                        }}>
                                          {s.nivel_alerta}
                                        </span>

                                        {s.estado && (s.estado.includes('BLOQUE') || s.condicion?.includes('BLOQUE')) && (
                                          <span style={{ padding: '2px 6px', borderRadius: 4, fontSize: '0.68rem', fontWeight: 'bold', background: '#fef3c7', color: '#92400e', border: '1px solid #fde68a' }}>
                                            BLOQUEADO
                                          </span>
                                        )}

                                        {s.estado && (s.estado.includes('DESCONTINUA') || s.condicion?.includes('DESCONTINUA')) && (
                                          <span style={{ padding: '2px 6px', borderRadius: 4, fontSize: '0.68rem', fontWeight: 'bold', background: '#fee2e2', color: '#991b1b', border: '1px solid #fca5a5' }}>
                                            DESCONTINUADO
                                          </span>
                                        )}
                                      </div>

                                      {/* Estado de Maquila Familiar */}
                                      {isMaq && (
                                        movimientoMaquila ? (
                                          <span title={`Recibe ${Number(s.maquila_recibida_4_meses || 0).toLocaleString('es-CL')} y destina ${Number(s.maquila_destinada_4_meses || 0).toLocaleString('es-CL')} unidades durante la espera.`} style={{ background: '#e0f2fe', color: '#0369a1', padding: '2px 6px', borderRadius: 4, fontSize: '0.68rem', fontWeight: 700, border: '1px solid #bae6fd', width: 'fit-content' }}>
                                            MAQUILA PROYECTADA
                                          </span>
                                        ) : (
                                          <span title={`Compra total de la familia: ${Number(s.familia_compra_total || 0).toLocaleString('es-CL')} unidades, desglosada por SKU.`} style={{ background: '#faf5ff', color: '#7e22ce', padding: '2px 6px', borderRadius: 4, fontSize: '0.68rem', fontWeight: 700, border: '1px solid #d8b4fe', width: 'fit-content' }}>
                                            🔄 FAMILIA MAQUILA
                                          </span>
                                        )
                                      )}

                                      {s.excepciones && s.excepciones.length > 0 && s.excepciones.map((ex, i) => (
                                        <span key={ex} title={s.explicacion_excepcion?.[i] || ex} style={{ background: '#FFF3EB', color: '#b35f1a', padding: '2px 6px', borderRadius: 4, fontSize: '0.65rem', border: '1px solid #F4864A', cursor: 'help', width: 'fit-content' }}>
                                          {ex.replace(/_/g, ' ')}
                                        </span>
                                      ))}
                                    </div>
                                  </td>
                                  <td>{Number(s.duracion_fisica_solo || 0).toFixed(1)} m</td>
                                  <td>{Number(s.cantidad_transito || 0).toLocaleString('es-CL')}</td>
                                  <td style={{ minWidth: 190, fontSize: '0.74rem', lineHeight: 1.45 }}>
                                    <div>Stock actual: <b>{Number(s.stock_act || 0).toLocaleString('es-CL')}</b></div>
                                    <div>Venta 4 sem.: <b>{Number(s.total_4_sem_verificado || 0).toLocaleString('es-CL')}</b></div>
                                    <div>Demanda espera: <b>{Number(s.demanda_espera_4_meses || 0).toLocaleString('es-CL')}</b></div>
                                    <div>Maquila recibida / destinada: <b>{Number(s.maquila_recibida_4_meses || 0).toLocaleString('es-CL')} / {Number(s.maquila_destinada_4_meses || 0).toLocaleString('es-CL')}</b></div>
                                    <div>Stock llegada: <b>{Number(s.stock_estimado_llegada || 0).toLocaleString('es-CL')}</b></div>
                                    <div>Objetivo ({Number(s.meses_cobertura_objetivo || 5.4).toFixed(1)} m): <b>{Number(s.stock_objetivo || 0).toLocaleString('es-CL')}</b></div>
                                    {Number(s.deficit_espera_4_meses || 0) > 0 && (
                                      <div style={{ color: '#b91c1c' }}>Deficit espera: <b>{Number(s.deficit_espera_4_meses).toLocaleString('es-CL')}</b></div>
                                    )}
                                    {s.ambiguedad_maquila && (
                                      <div style={{ color: '#b45309' }}>Revisar costos o proporciones de maquila</div>
                                    )}
                                  </td>
                                  
                                  <td style={{ fontWeight: 'bold', background: '#E7F7ED', color: '#1d6b3e', borderLeft: '2px solid #a5d6a7' }}>
                                    {Number(s.sugerencia_compra_inmediata_uds || 0).toLocaleString('es-CL')}
                                  </td>

                                  <td style={{ fontWeight: 'bold', background: '#FFF5F5', color: '#B71C1C', borderLeft: '2px solid #EF9A9A', textAlign: 'center' }}>
                                    {Number(s.compra_masiva_cny_uds || 0).toLocaleString('es-CL')}
                                  </td>
                                  
                                  <td style={{ background: '#e3f2fd', color: '#0d47a1', fontSize: '0.8rem', verticalAlign: 'top' }}>
                                    <div style={{ marginBottom: '4px' }}>
                                      <span style={{ color: '#555' }}>Compra dinámica:</span>{' '}
                                      <b>{s.sugerencia_compra_dinamica != null ? Number(s.sugerencia_compra_dinamica).toLocaleString('es-CL') : 'No disponible'}</b>
                                    </div>
                                    <div style={{ marginBottom: '4px' }}>
                                      <span style={{ color: '#555' }}>Cobertura:</span>{' '}
                                      <b>{s.cobertura_proyectada_meses != null ? `${Number(s.cobertura_proyectada_meses).toFixed(1)} meses` : 'No disponible'}</b>
                                    </div>
                                    <div>
                                      <span style={{ color: '#555' }}>Estado:</span>{' '}
                                      {s.estado_alerta ? (
                                        <span style={{
                                          padding: '2px 6px',
                                          borderRadius: '4px',
                                          display: 'inline-block',
                                          marginTop: '2px',
                                          fontWeight: 'bold',
                                          fontSize: '0.75rem'
                                        }} className={`dynamic-status-${s.estado_alerta.toLowerCase().replace(/ /g, '-')}`}>
                                          {s.estado_alerta}
                                        </span>
                                      ) : (
                                        <span style={{
                                          padding: '2px 6px',
                                          borderRadius: '4px',
                                          display: 'inline-block',
                                          marginTop: '2px',
                                          fontWeight: 'bold',
                                          fontSize: '0.75rem'
                                        }} className="dynamic-status-sin-analisis">
                                          Sin análisis
                                        </span>
                                      )}
                                    </div>
                                  </td>
                                  
                                  <td style={{ background: '#f5f5f5', fontSize: '0.8rem' }}>
                                    {s.recomendacion_coincide === 'No comparable por falta de datos' || !s.recomendacion_coincide ? (
                                      <span style={{ color: '#888' }}>Sin Análisis</span>
                                    ) : (
                                      <div>
                                        <div style={{ fontWeight: 'bold', color: (s.diferencia_porcentual_dinamica_legacy || 0) > 0.2 ? '#d32f2f' : '#2e7d32' }}>
                                          Dif: {s.diferencia_compra_dinamica_legacy > 0 ? '+' : ''}{Number(s.diferencia_compra_dinamica_legacy || 0).toLocaleString('es-CL')} 
                                          ({Number((s.diferencia_porcentual_dinamica_legacy || 0) * 100).toFixed(0)}%)
                                        </div>
                                        <div style={{ color: '#555', fontSize: '0.75rem', marginTop: 2 }}>{s.recomendacion_coincide}</div>
                                      </div>
                                    )}
                                  </td>
                                  
                                  <td>
                                    <button onClick={() => setSelectedSku(s)} style={{ padding: '4px 8px', background: '#2196f3', color: '#fff', border: 'none', borderRadius: 4, cursor: 'pointer', fontSize: '0.8rem' }}>
                                      Ver Detalle
                                    </button>
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    </details>
                  );
                })
              )}
            </section>

            <hr style={{ border: 'none', borderTop: '2px dashed #eee' }} />

            {/* ── SECCIÓN 2: REQUIERE REVISIÓN ── */}
            <section>
              <h2 style={{ fontSize: '1.2rem', color: '#b35f1a', marginBottom: 16, display: 'flex', alignItems: 'center', gap: 8 }}>
                ⚠️ Requiere Revisión (Excepciones)
              </h2>
              
              {revisionList.length === 0 ? (
                <div style={{ padding: 30, textAlign: 'center', background: '#f9f9f9', borderRadius: 8, color: '#888' }}>
                  No hay productos que requieran revisión actualmente.
                </div>
              ) : (
                <div style={{ overflowX: 'auto', background: '#fff', border: '1px solid var(--border)', borderRadius: 8 }}>
                  <table className="preview-table" style={{ margin: 0, border: 'none' }}>
                          <thead>
                            <tr>
                              <th>SKU</th>
                              <th>Nombre de Producto</th>
                              <th>Categoría</th>
                              <th>Stock Físico</th>
                              <th>Excepciones</th>
                              <th>Estado Compra</th>
                            </tr>
                          </thead>
                    <tbody>
                      {revisionList.map(s => (
                        <tr key={s.sku}>
                          <td><b>{s.sku}</b></td>
                          <td style={{ fontSize: '0.8rem', maxWidth: 200 }}>{s.nombre_producto}</td>
                          <td>{s.categoria || '—'}</td>
                          <td>{Number(s.stock_act || 0).toLocaleString('es-CL')}</td>
                          <td>
                            {s.excepciones && s.excepciones.length > 0 && (
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                                {s.excepciones.map((ex, i) => (
                                  <span key={ex} title={s.explicacion_excepcion?.[i] || ex} style={{ background: '#FFF3EB', color: '#b35f1a', padding: '4px 8px', borderRadius: 4, fontSize: '0.75rem', border: '1px solid #F4864A', cursor: 'help' }}>
                                    {ex.replace(/_/g, ' ')}
                                  </span>
                                ))}
                              </div>
                            )}
                          </td>
                          <td style={{ textAlign: 'center', fontWeight: 'bold', color: s.bloquea_compra_automatica ? '#E63946' : '#888' }}>
                            {s.bloquea_compra_automatica ? 'BLOQUEADA' : 'NO'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <hr style={{ border: 'none', borderTop: '2px dashed #eee' }} />

            {/* ── SECCIÓN 2: OBSERVACIONES HUMANAS ── */}
            <section>
              <h2 style={{ fontSize: '1.2rem', color: '#3A86C8', marginBottom: 16, display: 'flex', alignItems: 'center', gap: 8 }}>
                ✍️ Notas de Compra Manuales (Humano)
              </h2>
              
              {obsList.length === 0 ? (
                <div style={{ padding: 30, textAlign: 'center', background: '#f9f9f9', borderRadius: 8, color: '#888' }}>
                  No se encontraron notas que contengan la palabra "comprar".
                </div>
              ) : (
                <div style={{ overflowX: 'auto', background: '#fff', border: '1px solid var(--border)', borderRadius: 8 }}>
                  <table className="preview-table" style={{ margin: 0, border: 'none' }}>
                            <thead>
                            <tr>
                              <th>SKU</th>
                              <th>Nombre de Producto</th>
                              <th>Categoría</th>
                              <th>U/E</th>
                              <th>Stock Físico</th>
                              <th>Observación Original</th>
                              <th>Extracción (Uds)</th>
                            </tr>
                          </thead>
                    <tbody>
                      {obsList.map(s => (
                        <tr key={s.sku}>
                          <td><b>{s.sku}</b></td>
                          <td style={{ fontSize: '0.8rem', maxWidth: 200 }}>{s.nombre_producto}</td>
                          <td>{s.categoria || '—'}</td>
                          <td>{s.ump || '—'}</td>
                          <td>{Number(s.stock_act || 0).toLocaleString('es-CL')}</td>
                          <td style={{ fontSize: '0.8rem', fontStyle: 'italic', color: '#555', maxWidth: 300 }}>
                            "{s.observacion}"
                          </td>
                          <td style={{ textAlign: 'center' }}>
                            {s.extraido ? (
                              <span style={{ background: '#E8F2FB', color: '#1a6aa8', padding: '4px 10px', borderRadius: 12, fontWeight: 'bold' }}>
                                {Number(s.extraido).toLocaleString('es-CL')}
                              </span>
                            ) : (
                              <span style={{ color: '#ccc' }}>?</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

          </div>
        )}
        </>
      ) : (
        /* ── VISTA MRP DE INSUMOS DE MAQUILA ── */
        <div>
          {/* KPI CARDS */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 16, marginBottom: 24 }}>
            <div className="card" style={{ padding: '16px 20px', borderLeft: '4px solid #9333ea', background: '#fff' }}>
              <span style={{ fontSize: '0.8rem', color: '#888', textTransform: 'uppercase', fontWeight: 600 }}>Total Insumos</span>
              <div style={{ fontSize: '1.8rem', fontWeight: 700, margin: '6px 0', color: '#9333ea' }}>
                {mrpResumen?.total_materiales || mrpData.length}
              </div>
              <span style={{ fontSize: '0.8rem', color: '#666' }}>Etiquetas, mangas, cajas, insumos</span>
            </div>

            <div className="card" style={{ padding: '16px 20px', borderLeft: '4px solid #ef4444', background: '#fff' }}>
              <span style={{ fontSize: '0.8rem', color: '#888', textTransform: 'uppercase', fontWeight: 600 }}>Déficit Crítico 🔴</span>
              <div style={{ fontSize: '1.8rem', fontWeight: 700, margin: '6px 0', color: '#ef4444' }}>
                {mrpResumen?.criticos || mrpData.filter(m => m.urgencia === 'CRITICO').length}
              </div>
              <span style={{ fontSize: '0.8rem', color: '#dc2626' }}>Stock insuficiente vs órdenes activas</span>
            </div>

            <div className="card" style={{ padding: '16px 20px', borderLeft: '4px solid #f59e0b', background: '#fff' }}>
              <span style={{ fontSize: '0.8rem', color: '#888', textTransform: 'uppercase', fontWeight: 600 }}>Alerta de Stock 🟡</span>
              <div style={{ fontSize: '1.8rem', fontWeight: 700, margin: '6px 0', color: '#f59e0b' }}>
                {mrpResumen?.alertas || mrpData.filter(m => m.urgencia === 'ALERTA').length}
              </div>
              <span style={{ fontSize: '0.8rem', color: '#b45309' }}>Bajo stock mínimo de seguridad</span>
            </div>

            <div className="card" style={{ padding: '16px 20px', borderLeft: '4px solid #10b981', background: '#fff' }}>
              <span style={{ fontSize: '0.8rem', color: '#888', textTransform: 'uppercase', fontWeight: 600 }}>Presupuesto Reposición</span>
              <div style={{ fontSize: '1.8rem', fontWeight: 700, margin: '6px 0', color: '#10b981' }}>
                ${Number(mrpResumen?.presupuesto_reposicion_total || 0).toLocaleString('es-CL')}
              </div>
              <span style={{ fontSize: '0.8rem', color: '#047857' }}>Para cubrir órdenes y stock mín.</span>
            </div>
          </div>

          {/* TOOLBAR */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, flexWrap: 'wrap', gap: 10 }}>
            <div style={{ display: 'flex', gap: 8 }}>
              <button
                onClick={() => setMrpFilter('ALL')}
                style={{
                  padding: '6px 14px', borderRadius: 6, border: '1px solid #cbd5e1', cursor: 'pointer',
                  background: mrpFilter === 'ALL' ? '#9333ea' : '#fff', color: mrpFilter === 'ALL' ? '#fff' : '#475569',
                  fontWeight: 600, fontSize: '0.85rem'
                }}>
                Todos ({mrpData.length})
              </button>
              <button
                onClick={() => setMrpFilter('CRITICO')}
                style={{
                  padding: '6px 14px', borderRadius: 6, border: '1px solid #fca5a5', cursor: 'pointer',
                  background: mrpFilter === 'CRITICO' ? '#ef4444' : '#fff', color: mrpFilter === 'CRITICO' ? '#fff' : '#dc2626',
                  fontWeight: 600, fontSize: '0.85rem'
                }}>
                🔴 Críticos ({mrpData.filter(m => m.urgencia === 'CRITICO').length})
              </button>
              <button
                onClick={() => setMrpFilter('ALERTA')}
                style={{
                  padding: '6px 14px', borderRadius: 6, border: '1px solid #fde68a', cursor: 'pointer',
                  background: mrpFilter === 'ALERTA' ? '#f59e0b' : '#fff', color: mrpFilter === 'ALERTA' ? '#fff' : '#b45309',
                  fontWeight: 600, fontSize: '0.85rem'
                }}>
                🟡 Alertas ({mrpData.filter(m => m.urgencia === 'ALERTA').length})
              </button>
            </div>

            <button
              onClick={loadMrpData}
              style={{ padding: '6px 14px', background: '#f8fafc', border: '1px solid #cbd5e1', borderRadius: 6, cursor: 'pointer', fontSize: '0.85rem', color: '#475569', fontWeight: 600 }}>
              ↻ Actualizar Necesidades MRP
            </button>
          </div>

          {/* TABLA MRP */}
          {mrpLoading ? (
            <div className="loader-wrap"><div className="spinner" /></div>
          ) : mrpData.length === 0 ? (
            <div style={{ padding: 40, textAlign: 'center', background: '#fff', borderRadius: 8, color: '#888', border: '1px solid var(--border)' }}>
              No hay materiales registrados en el módulo de Maquila.
            </div>
          ) : (
            <div style={{ overflowX: 'auto', background: '#fff', border: '1px solid var(--border)', borderRadius: 8 }}>
              <table className="preview-table" style={{ margin: 0, border: 'none' }}>
                <thead>
                  <tr>
                    <th>SKU / Insumo</th>
                    <th>Categoría</th>
                    <th>Stock Físico</th>
                    <th style={{ background: '#fef2f2', color: '#991b1b' }}>Comprometido en Maquilas</th>
                    <th style={{ background: '#f8fafc' }}>Balance Proyectado</th>
                    <th>Stock Mínimo</th>
                    <th style={{ background: '#eff6ff', color: '#1e40af' }}>Sugerencia Reorden</th>
                    <th>Costo Unitario</th>
                    <th>Costo Estimado</th>
                    <th>Estado</th>
                  </tr>
                </thead>
                <tbody>
                  {mrpData
                    .filter(m => mrpFilter === 'ALL' || m.urgencia === mrpFilter)
                    .map(m => (
                      <tr key={m.sku}>
                        <td>
                          <div><b>{m.sku}</b></div>
                          <div style={{ fontSize: '0.78rem', color: '#64748b' }}>{m.nombre}</div>
                        </td>
                        <td><span style={{ fontSize: '0.75rem', background: '#f1f5f9', padding: '2px 6px', borderRadius: 4 }}>{m.categoria}</span></td>
                        <td><b>{Number(m.stock_actual).toLocaleString('es-CL')}</b> {m.unidad_medida}</td>
                        <td style={{ background: '#fef2f2', color: '#991b1b' }}>
                          <b>{Number(m.comprometido_ordenes).toLocaleString('es-CL')}</b> {m.unidad_medida}
                          {m.ordenes_pendientes > 0 && (
                            <div style={{ fontSize: '0.72rem', color: '#b91c1c' }}>
                              en {m.ordenes_pendientes} orden(es)
                            </div>
                          )}
                        </td>
                        <td style={{ background: '#f8fafc', fontWeight: 'bold', color: m.balance_proyectado < 0 ? '#dc2626' : '#1e293b' }}>
                          {Number(m.balance_proyectado).toLocaleString('es-CL')} {m.unidad_medida}
                        </td>
                        <td>{Number(m.stock_minimo).toLocaleString('es-CL')} {m.unidad_medida}</td>
                        <td style={{ background: '#eff6ff', fontWeight: 'bold', color: '#1d4ed8' }}>
                          {m.sugerencia_compra > 0 ? `${Number(m.sugerencia_compra).toLocaleString('es-CL')} ${m.unidad_medida}` : '—'}
                        </td>
                        <td>${Number(m.costo_unitario).toLocaleString('es-CL')}</td>
                        <td>${Number(m.costo_estimado_compra).toLocaleString('es-CL')}</td>
                        <td>
                          <span style={{
                            padding: '3px 8px', borderRadius: 12, fontSize: '0.75rem', fontWeight: 'bold',
                            background: m.urgencia === 'CRITICO' ? '#fee2e2' : m.urgencia === 'ALERTA' ? '#fef3c7' : '#dcfce7',
                            color: m.urgencia === 'CRITICO' ? '#b91c1c' : m.urgencia === 'ALERTA' ? '#b45309' : '#15803d'
                          }}>
                            {m.urgencia === 'CRITICO' ? '🔴 CRÍTICO' : m.urgencia === 'ALERTA' ? '🟡 ALERTA' : '🟢 OK'}
                          </span>
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* ── MODAL: GENERADOR DIRECTO DE PROFORMA INVOICE (PI) ── */}
      {showPiModal && (
        <div style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, background: 'rgba(15,23,42,0.6)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1200, padding: 20 }}>
          <div style={{ background: '#fff', borderRadius: 12, maxWidth: 960, width: '100%', maxHeight: '90vh', overflowY: 'auto', padding: 24, boxShadow: '0 25px 50px -12px rgba(0,0,0,0.25)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, borderBottom: '1px solid #e2e8f0', paddingBottom: 12 }}>
              <div>
                <h2 style={{ margin: 0, fontSize: '1.3rem', color: '#1e293b', display: 'flex', alignItems: 'center', gap: 8 }}>
                  📝 Emisión Directa de Proforma Invoice (PI)
                </h2>
                <span style={{ fontSize: '0.8rem', color: '#64748b' }}>
                  Inyecta automáticamente los ítems a Control de Embarques (Tránsito) y al Kardex
                </span>
              </div>
              <button onClick={() => setShowPiModal(false)} style={{ background: 'none', border: 'none', fontSize: '1.3rem', cursor: 'pointer', color: '#64748b' }}>✕</button>
            </div>

            <form onSubmit={handleConfirmSubmitPi}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 14, marginBottom: 16 }}>
                <div>
                  <label style={{ fontSize: '0.8rem', fontWeight: 700, color: '#475569', display: 'block', marginBottom: 4 }}>
                    Número de PI *
                  </label>
                  <input
                    type="text"
                    required
                    value={piForm.numero_pi}
                    onChange={e => setPiForm({ ...piForm, numero_pi: e.target.value.toUpperCase() })}
                    style={{ width: '100%', padding: '8px 10px', borderRadius: 6, border: '1px solid #cbd5e1', fontWeight: 700, boxSizing: 'border-box' }}
                  />
                </div>

                <div>
                  <label style={{ fontSize: '0.8rem', fontWeight: 700, color: '#475569', display: 'block', marginBottom: 4 }}>
                    Proveedor
                  </label>
                  <input
                    type="text"
                    value={piForm.proveedor}
                    onChange={e => setPiForm({ ...piForm, proveedor: e.target.value })}
                    style={{ width: '100%', padding: '8px 10px', borderRadius: 6, border: '1px solid #cbd5e1', boxSizing: 'border-box' }}
                  />
                </div>

                <div>
                  <label style={{ fontSize: '0.8rem', fontWeight: 700, color: '#475569', display: 'block', marginBottom: 4 }}>
                    Fecha Estimada Arribo (ETA)
                  </label>
                  <input
                    type="date"
                    value={piForm.fecha_eta}
                    onChange={e => setPiForm({ ...piForm, fecha_eta: e.target.value })}
                    style={{ width: '100%', padding: '8px 10px', borderRadius: 6, border: '1px solid #cbd5e1', boxSizing: 'border-box' }}
                  />
                </div>
              </div>

              <div style={{ marginBottom: 16 }}>
                <label style={{ fontSize: '0.8rem', fontWeight: 700, color: '#475569', display: 'block', marginBottom: 4 }}>
                  Observaciones / Notas
                </label>
                <input
                  type="text"
                  value={piForm.observacion}
                  onChange={e => setPiForm({ ...piForm, observacion: e.target.value })}
                  placeholder="Ej: Despacho marítimo, contenedor 40ft..."
                  style={{ width: '100%', padding: '8px 10px', borderRadius: 6, border: '1px solid #cbd5e1', boxSizing: 'border-box' }}
                />
              </div>

              <div style={{ marginBottom: 16, padding: 14, border: '1px solid #bfdbfe', borderRadius: 8, background: '#eff6ff' }}>
                <input
                  ref={piFileInputRef}
                  type="file"
                  accept=".xlsx,.xls"
                  onChange={handlePiExcelUpload}
                  style={{ display: 'none' }}
                />
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                  <div>
                    <div style={{ fontWeight: 800, color: '#1e3a8a' }}>Conciliar cantidades con Excel</div>
                    <div style={{ fontSize: '0.78rem', color: '#475569', marginTop: 2 }}>
                      Admite el Excel de PI descargado y el libro RRFF con bloques “Envío PI”.
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={piImportLoading}
                    onClick={() => piFileInputRef.current?.click()}
                    style={{ padding: '8px 14px', background: '#2563eb', color: '#fff', border: 'none', borderRadius: 6, cursor: 'pointer', fontWeight: 700 }}>
                    {piImportLoading ? 'Leyendo Excel…' : 'Subir Excel'}
                  </button>
                </div>
                {piImportError && (
                  <div style={{ marginTop: 10, color: '#b91c1c', fontSize: '0.82rem', fontWeight: 700 }}>{piImportError}</div>
                )}
                {piImportResult && (
                  <div style={{ marginTop: 10, color: '#1e3a8a', fontSize: '0.8rem' }}>
                    <b>{piImportResult.fileName}</b>: {piImportResult.imported} productos leídos, {piImportResult.added} agregados,
                    {' '}{piImportResult.unchanged} sin cambios y {piImportResult.conflicts.length} con diferencias.
                  </div>
                )}
              </div>

              {piImportResult?.conflicts?.length > 0 && (
                <div style={{ marginBottom: 16, border: '1px solid #f59e0b', borderRadius: 8, overflow: 'hidden' }}>
                  <div style={{ padding: '10px 14px', background: '#fffbeb', color: '#92400e', fontWeight: 800 }}>
                    Resolver diferencias ({piImportResult.conflicts.filter(item => !item.choice).length} pendientes)
                  </div>
                  <div style={{ padding: 12, display: 'grid', gap: 10 }}>
                    {piImportResult.conflicts.map(conflict => (
                      <div key={conflict.key} style={{ border: '1px solid #fde68a', borderRadius: 7, padding: 10, background: '#fff' }}>
                        <div style={{ fontWeight: 800, color: '#1e293b', marginBottom: 7 }}>
                          {conflict.current.sku} · {conflict.current.nombre_producto}
                          {conflict.qttyChanged && (
                            <span style={{ marginLeft: 8, padding: '2px 6px', borderRadius: 4, background: '#fee2e2', color: '#b91c1c', fontSize: '0.7rem' }}>
                              U/E CAMBIÓ
                            </span>
                          )}
                        </div>
                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 8 }}>
                          <label style={{ display: 'block', padding: 8, border: conflict.choice === 'ACTUAL' ? '2px solid #2563eb' : '1px solid #cbd5e1', borderRadius: 6, cursor: 'pointer' }}>
                            <input
                              type="radio"
                              name={`conflict-${conflict.key}`}
                              checked={conflict.choice === 'ACTUAL'}
                              onChange={() => handleResolvePiConflict(conflict.key, 'ACTUAL')}
                              style={{ marginRight: 7 }}
                            />
                            <b>Conservar PI actual</b>
                            <div style={{ marginTop: 4, fontSize: '0.76rem', color: '#475569' }}>
                              {Number(conflict.current.cantidad || 0).toLocaleString('es-CL')} uds · U/E {conflict.current.qtty} · {calculateBoxes(conflict.current.cantidad, conflict.current.qtty).toLocaleString('es-CL')} cajas
                            </div>
                          </label>
                          <label style={{ display: 'block', padding: 8, border: conflict.choice === 'EXCEL' ? '2px solid #16a34a' : '1px solid #cbd5e1', borderRadius: 6, cursor: 'pointer' }}>
                            <input
                              type="radio"
                              name={`conflict-${conflict.key}`}
                              checked={conflict.choice === 'EXCEL'}
                              onChange={() => handleResolvePiConflict(conflict.key, 'EXCEL')}
                              style={{ marginRight: 7 }}
                            />
                            <b>Usar Excel</b>
                            <div style={{ marginTop: 4, fontSize: '0.76rem', color: '#475569' }}>
                              {Number(conflict.imported.cantidad || 0).toLocaleString('es-CL')} uds · U/E {conflict.imported.qtty} · {calculateBoxes(conflict.imported.cantidad, conflict.imported.qtty).toLocaleString('es-CL')} cajas
                            </div>
                          </label>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* TABLA ITEMS */}
              <div style={{ marginBottom: 16, border: '1px solid #e2e8f0', borderRadius: 8, overflow: 'hidden' }}>
                <table className="preview-table" style={{ margin: 0, width: '100%' }}>
                  <thead>
                    <tr style={{ background: '#f8fafc' }}>
                      <th>Código</th>
                      <th>Producto</th>
                      <th style={{ width: 125 }}>Unidades sugeridas</th>
                      <th style={{ width: 130 }}>Unidades</th>
                      <th style={{ width: 110 }}>Cajas</th>
                      <th style={{ width: 130 }}>U/E</th>
                      <th style={{ width: 40 }}></th>
                    </tr>
                  </thead>
                  <tbody>
                    {piForm.items.map((it, idx) => (
                      <tr key={it.sku} style={it.qttyChanged ? { background: '#fff7ed' } : {}}>
                        <td><b>{it.codigo_femaco || it.sku}</b></td>
                        <td style={{ fontSize: '0.8rem', maxWidth: 220 }}>{it.nombre_producto}</td>
                        <td style={{ textAlign: 'right', fontWeight: 800, color: '#475569', background: '#f8fafc' }}>
                          {Number(it.unidades_sugeridas || 0).toLocaleString('es-CL')}
                        </td>
                        <td>
                          <input
                            type="number"
                            min="0"
                            value={it.cantidad}
                            onChange={e => handleUpdatePiItemQty(idx, e.target.value)}
                            style={{ width: '100%', padding: '4px 8px', borderRadius: 4, border: '1px solid #94a3b8', fontWeight: 700, boxSizing: 'border-box' }}
                          />
                        </td>
                        <td>
                          <input
                            type="number"
                            step="0.001"
                            min="0"
                            value={it.cajas ?? calculateBoxes(it.cantidad, it.qtty)}
                            onChange={e => handleUpdatePiItemBoxes(idx, e.target.value)}
                            style={{ width: '100%', padding: '4px 8px', borderRadius: 4, border: '1px solid #94a3b8', boxSizing: 'border-box' }}
                          />
                        </td>
                        <td style={{ fontSize: '0.8rem', color: it.qttyChanged ? '#b45309' : '#64748b', fontWeight: it.qttyChanged ? 800 : 500 }}>
                          {it.qttyChanged && it.qttyOriginal ? `${it.qttyOriginal} → ` : ''}{it.qtty > 1 ? `${it.qtty} uds` : '1 ud'}
                          {it.qttyChanged && <div style={{ fontSize: '0.65rem' }}>Actualizada por Excel</div>}
                        </td>
                        <td>
                          <button
                            type="button"
                            onClick={() => handleRemovePiItem(idx)}
                            style={{ background: 'none', border: 'none', color: '#ef4444', cursor: 'pointer', fontWeight: 'bold' }}>
                            ✕
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* TOTALES */}
              <div style={{ background: '#f1f5f9', padding: '12px 16px', borderRadius: 8, display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
                <span style={{ fontSize: '0.9rem', color: '#475569' }}>
                  Total Ítems: <b>{piForm.items.length} SKUs</b> · Unidades totales:{' '}
                  <b>{piForm.items.reduce((acc, it) => acc + (Number(it.cantidad) || 0), 0).toLocaleString('es-CL')} uds</b>
                </span>
                <span style={{ fontSize: '1.1rem', fontWeight: 800, color: '#1e293b' }}>
                  {piForm.items.reduce((acc, it) => acc + calculateBoxes(it.cantidad, it.qtty), 0).toLocaleString('es-CL', { maximumFractionDigits: 3 })} cajas
                </span>
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 12 }}>
                <button
                  type="button"
                  onClick={handleDownloadPiExcel}
                  style={{ padding: '9px 18px', background: '#1d6b3e', color: '#fff', border: 'none', borderRadius: 6, cursor: 'pointer', fontWeight: 700 }}>
                  Descargar PI Excel
                </button>
                <button
                  type="button"
                  onClick={() => setShowPiModal(false)}
                  style={{ padding: '9px 18px', background: '#fff', border: '1px solid #cbd5e1', borderRadius: 6, cursor: 'pointer', fontWeight: 600 }}>
                  Cancelar
                </button>
                <button
                  type="submit"
                  disabled={submittingPi || Boolean(piImportResult?.conflicts?.some(item => !item.choice))}
                  style={{ padding: '9px 22px', background: '#2563eb', color: '#fff', border: 'none', borderRadius: 6, cursor: 'pointer', fontWeight: 700 }}>
                  {submittingPi ? 'Inyectando a Tránsito...' : 'Confirmar PI y emitir a Tránsito'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
      </main>
      {selectedSku && <SkuDetailModal skuData={selectedSku} onClose={() => setSelectedSku(null)} allProducts={data} />}
    </div>
  );
}
