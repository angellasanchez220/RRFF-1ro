export const DASHBOARD_SCHEMA_VERSION = 1;

export const CARD_CATALOG = [
  {type:'executive',name:'KPIs ejecutivos',description:'Resumen multifuente con comparaciones.',section:'Resumen ejecutivo',source:'Fuentes analíticas',metrics:['sell_out','inventario','transito','sell_out_clp','sell_in_clp'],dimensions:[],filters:['periodo','familia','tienda'],visualizations:['kpi'],initial:{w:12,h:2},min:{w:6,h:2},defaultConfig:{}},
  {type:'trend',name:'Evolución comercial',description:'Serie mensual de Sell In o Sell Out.',section:'Ventas',source:'Hechos mensuales',metrics:['sell_out_clp','sell_out_unidades','sell_in_clp','sell_in_unidades'],dimensions:['periodo'],filters:['periodo','sku','familia','tienda'],visualizations:['line','area','table'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{metric:'sell_out_clp',visualization:'line'}},
  {type:'ranking',name:'Ranking dinámico',description:'Top o Bottom por dimensión.',section:'Productos',source:'Fuentes analíticas',metrics:['sell_out','inventario','transito','forecast','sell_out_clp','sell_out_unidades','sell_in_clp','sell_in_unidades','inventario_unidades'],dimensions:['producto','tienda','formato','codigo'],filters:['periodo','sku','familia','formato','tienda'],visualizations:['bar','table'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{metric:'sell_out',dimension:'producto',limit:10,bottom:false,visualization:'bar'}},
  {type:'pareto',name:'Pareto dinámico',description:'Participación acumulada configurable.',section:'Productos',source:'Fuentes analíticas',metrics:['sell_out','inventario','forecast','sell_out_clp','sell_out_unidades','sell_in_clp','sell_in_unidades'],dimensions:['producto','tienda','formato'],filters:['periodo','familia','formato','tienda'],visualizations:['pareto','table'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{metric:'sell_out',dimension:'producto',target:75,visualization:'pareto'}},
  {type:'comparison',name:'Comparación temporal',description:'Mes anterior o mismo mes del año anterior.',section:'Ventas',source:'Hechos mensuales',metrics:['sell_out_clp','sell_out_unidades','sell_in_clp','sell_in_unidades'],dimensions:['periodo'],filters:['periodo','familia','tienda'],visualizations:['kpi','table'],initial:{w:6,h:2},min:{w:4,h:2},defaultConfig:{metric:'sell_out_clp',mode:'previous_period'}},
  {type:'contribution',name:'Contribución al crecimiento',description:'Aportes positivos y negativos al cambio.',section:'Ventas',source:'Hechos mensuales',metrics:['sell_out_clp','sell_out_unidades'],dimensions:['producto','tienda'],filters:['periodo','familia','tienda'],visualizations:['table','waterfall'],initial:{w:6,h:4},min:{w:5,h:3},defaultConfig:{metric:'sell_out_clp',dimension:'producto'}},
  {type:'abcxyz',name:'Matriz ABC/XYZ',description:'Valor y estabilidad de demanda.',section:'Productos',source:'Sell Out mensual',metrics:['sell_out_unidades'],dimensions:['producto'],filters:['periodo','familia','formato'],visualizations:['matrix','table'],initial:{w:6,h:3},min:{w:4,h:3},defaultConfig:{thresholdA:80,thresholdB:95}},
  {type:'heatmap',name:'Mapa SKU × tienda',description:'Comportamiento por producto y tienda.',section:'Tiendas',source:'Sell Out mensual',metrics:['sell_out_clp','sell_out_unidades'],dimensions:['producto','tienda'],filters:['periodo','familia','tienda'],visualizations:['heatmap','table'],initial:{w:12,h:4},min:{w:6,h:3},defaultConfig:{metric:'sell_out_unidades',limit:15}},
  {type:'forecast',name:'Versiones de Forecast',description:'Historial y comparación de corridas.',section:'Forecast',source:'Versiones de forecast',metrics:['forecast'],dimensions:['producto','periodo'],filters:['sku'],visualizations:['table'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{}},
  {type:'purchases',name:'Compras y PI',description:'Pedidos y despachos verificables.',section:'Compras',source:'Órdenes de compra',metrics:['cantidad_pedida','cantidad_despachada'],dimensions:['producto','familia','periodo'],filters:[],visualizations:['table','bar'],initial:{w:6,h:4},min:{w:5,h:3},defaultConfig:{}},
  {type:'maquila',name:'Necesidades de maquila',description:'Necesidad sugerida, no ejecución efectiva.',section:'Maquila',source:'Órdenes y recetas de maquila',metrics:['cantidad_a_maquilar'],dimensions:['producto','familia'],filters:[],visualizations:['table','bar'],initial:{w:6,h:4},min:{w:5,h:3},defaultConfig:{}},
  {type:'alerts',name:'Alertas analíticas',description:'Riesgos y datos incompletos.',section:'Alertas',source:'Reglas operacionales',metrics:['riesgo'],dimensions:['producto'],filters:['familia','formato'],visualizations:['table'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{}},
  {type:'quality',name:'Calidad de datos',description:'Disponibilidad, unicidad y completitud.',section:'Calidad de datos',source:'Metadatos',metrics:['registros'],dimensions:['fuente'],filters:[],visualizations:['table'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{}},
  {type:'product360',name:'Ficha 360° de producto',description:'Buscador y detalle consolidado.',section:'Productos',source:'Fuentes compatibles',metrics:[],dimensions:['producto'],filters:['sku'],visualizations:['detail'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{}},
  {type:'store360',name:'Ficha 360° de tienda',description:'Buscador y detalle por tienda.',section:'Tiendas',source:'Fuentes compatibles',metrics:[],dimensions:['tienda'],filters:['tienda'],visualizations:['detail'],initial:{w:6,h:3},min:{w:4,h:2},defaultConfig:{}},
];

export const catalogByType = Object.fromEntries(CARD_CATALOG.map(card=>[card.type,card]));
const uid=()=>globalThis.crypto?.randomUUID?.()||`card-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const clone=value=>JSON.parse(JSON.stringify(value));

export function createCard(type,overrides={},idFactory=uid){
  const definition=catalogByType[type];
  if(!definition) return {instanceId:idFactory(),type,unavailable:true,title:`Tarjeta no disponible: ${type}`,config:{},layout:{w:6,h:2}};
  return {instanceId:idFactory(),type,title:definition.name,hidden:false,linked:false,lockedFilters:false,
    config:{...clone(definition.defaultConfig),...(overrides.config||{})},
    filters:{...(overrides.filters||{})},layout:{...definition.initial,...(overrides.layout||{})},...overrides};
}

export function duplicateCard(card,idFactory=uid){
  const copy=clone(card); copy.instanceId=idFactory(); copy.title=`${card.title||catalogByType[card.type]?.name||card.type} (copia)`; return copy;
}

export function reorderCards(cards,fromId,toId){
  const result=cards.map(clone),from=result.findIndex(x=>x.instanceId===fromId),to=result.findIndex(x=>x.instanceId===toId);
  if(from<0||to<0||from===to)return result; const [moving]=result.splice(from,1);result.splice(to,0,moving);return result;
}

export function resizeCard(card,width,height){
  const definition=catalogByType[card.type]; const min=definition?.min||{w:3,h:2};
  return {...card,layout:{...card.layout,w:Math.max(min.w,Math.min(12,Number(width)||min.w)),h:Math.max(min.h,Math.min(8,Number(height)||min.h))}};
}

export function updateCard(cards,id,patch){return cards.map(card=>card.instanceId===id?{...card,...patch}:card)}
export function updateCardConfig(cards,id,patch){return cards.map(card=>card.instanceId===id?{...card,config:{...card.config,...patch}}:card)}
export function removeCard(cards,id){return cards.filter(card=>card.instanceId!==id)}
export function setCardHidden(cards,id,hidden){return updateCard(cards,id,{hidden})}

export function serializeDashboard({cards,globalFilters={},sectionFilters={},mode='explore'}){
  return {schemaVersion:DASHBOARD_SCHEMA_VERSION,cards:clone(cards),globalFilters:clone(globalFilters),sectionFilters:clone(sectionFilters),preferences:{mode:mode==='presentation'?'explore':mode}};
}

export function restoreDashboard(raw,idFactory=uid){
  const input=raw&&typeof raw==='object'?raw:{}; const seen=new Set();
  const cards=(Array.isArray(input.cards)?input.cards:[]).map(item=>{
    const instanceId=item.instanceId&&!seen.has(item.instanceId)?item.instanceId:idFactory(); seen.add(instanceId);
    if(!catalogByType[item.type])return {...createCard(item.type,{},()=>instanceId),...item,instanceId,unavailable:true};
    return createCard(item.type,{...item,instanceId,config:{...catalogByType[item.type].defaultConfig,...(item.config||{})}},()=>instanceId);
  });
  return {schemaVersion:DASHBOARD_SCHEMA_VERSION,cards,globalFilters:clone(input.globalFilters||{}),sectionFilters:clone(input.sectionFilters||{}),preferences:clone(input.preferences||{})};
}

const makePreset=(id,name,description,types)=>({id,name,description,system:true,config:serializeDashboard({cards:types.map(([type,config])=>createCard(type,{config},()=>`${id}-${type}-${Math.random().toString(36).slice(2,7)}`))})});
export const SYSTEM_VIEWS=[
  makePreset('gerencia','Gerencia','Pulso ejecutivo, demanda reciente, inventario y riesgos.',[['executive',{}],['ranking',{dimension:'producto',metric:'sell_out',limit:10}],['pareto',{metric:'sell_out',target:75}],['ranking',{dimension:'producto',metric:'inventario',limit:10}],['alerts',{}]]),
  makePreset('controller','Controller','Control operacional, cobertura, compras y calidad de información.',[['executive',{}],['ranking',{metric:'inventario',limit:10}],['ranking',{metric:'forecast',limit:10}],['purchases',{}],['alerts',{}],['quality',{}],['comparison',{metric:'sell_out_unidades'}]]),
  makePreset('comercial','Comercial','Rankings, Pareto y participación sobre la demanda disponible.',[['ranking',{dimension:'producto',metric:'sell_out',limit:20}],['ranking',{dimension:'formato',metric:'sell_out',limit:10}],['pareto',{metric:'sell_out',target:80}],['trend',{}],['heatmap',{}]]),
  makePreset('abastecimiento','Abastecimiento','Inventario, riesgos, compras y demanda proyectada.',[['ranking',{metric:'inventario',limit:20}],['ranking',{metric:'forecast',limit:20}],['alerts',{}],['purchases',{}],['forecast',{}]]),
  makePreset('maquila','Maquila','Necesidades, materiales y distribución verificable.',[['maquila',{}],['ranking',{dimension:'formato',metric:'sell_out',limit:10}],['alerts',{}]]),
  makePreset('personalizada','Personalizada','Espacio configurable mediante el catálogo.',[]),
];

export function effectiveFilters(globalFilters,card,crossFilter={}){
  const base=card.lockedFilters?{}:globalFilters; const compatible=catalogByType[card.type]?.filters||[];
  const cross=card.linked?Object.fromEntries(Object.entries(crossFilter).filter(([key])=>compatible.includes(key))):{};
  return {...base,...cross,...(card.filters||{})};
}
