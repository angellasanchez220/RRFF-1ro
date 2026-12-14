"""Motor analítico sobre las fuentes reales consolidadas por RRFF.

Las funciones puras de ranking y Pareto se mantienen separadas del acceso a BD
para poder verificar sus reglas sin una base disponible.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import math
import pandas as pd
from sqlalchemy import text
from sqlalchemy import inspect
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from io import BytesIO
from api.services.analytics_advanced import classify_abc, classify_xyz, growth_contribution, build_heatmap


FIELD_CANDIDATES = {
    "sku": ["sku"],
    "codigo": ["codigo_femaco"],
    "producto": ["nombre_producto", "producto"],
    "familia": ["familia", "categoria", "subcategoria"],
    "formato": ["formato", "tipo_producto"],
    "sell_out": ["total_4_sem_verificado", "ritmo_4_semanas_30d", "sellout_mes_anterior_estimado"],
    "sell_in": ["sellin_mes_anterior", "sellin_mes_anterior_estimado"],
    "inventario": ["stock_act"],
    "transito": ["cantidad_transito", "transito"],
    "cobertura": ["duracion_actual", "meses_stock", "cobertura_actual"],
    "forecast": ["sugerencia_compra_inmediata_uds", "sugerencia_final"],
}

SOURCE_DEFS = {
    "sell_out_unidades": ("analytics_sellout_mensual", "unidades", "real"),
    "sell_out_clp": ("analytics_sellout_mensual", "venta_neta", "real"),
    "sell_in_unidades": ("analytics_sellin_mensual", "unidades", "real"),
    "sell_in_clp": ("analytics_sellin_mensual", "monto_neto", "real"),
    "inventario_unidades": ("analytics_inventario_tienda_mensual", "stock_fisico", "snapshot"),
    "inventario_clp": ("analytics_inventario_tienda_mensual", "valor_stock", "snapshot"),
}


def _finite(value: Any) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else 0.0
    except (TypeError, ValueError):
        return 0.0


def resolve_fields(columns) -> dict[str, str | None]:
    available = set(columns)
    return {key: next((c for c in choices if c in available), None)
            for key, choices in FIELD_CANDIDATES.items()}


def apply_filters(df: pd.DataFrame, filters: dict[str, Any], fields: dict) -> pd.DataFrame:
    result = df.copy()
    for key in ("sku", "codigo", "familia", "formato"):
        values, column = filters.get(key), fields.get(key)
        if values and column:
            if not isinstance(values, list):
                values = [values]
            wanted = {str(v).strip() for v in values}
            result = result[result[column].fillna("").astype(str).str.strip().isin(wanted)]
    return result


def aggregate_dimension(df: pd.DataFrame, dimension: str, metric: str, fields: dict) -> list[dict]:
    dim_col, metric_col = fields.get(dimension), fields.get(metric)
    if not dim_col or not metric_col or df.empty:
        return []
    work = df[[dim_col, metric_col]].copy()
    work[dim_col] = work[dim_col].fillna("Sin clasificación").astype(str)
    work[metric_col] = pd.to_numeric(work[metric_col], errors="coerce").fillna(0)
    grouped = work.groupby(dim_col, dropna=False)[metric_col].sum().sort_values(ascending=False)
    return [{"id": str(k), "descripcion": str(k), "valor": _finite(v)} for k, v in grouped.items()]


def ranking(rows: list[dict], limit: int = 20, bottom: bool = False) -> list[dict]:
    ordered = sorted(rows, key=lambda r: (_finite(r["valor"]), r["id"]), reverse=not bottom)
    universe = sum(_finite(r["valor"]) for r in rows)
    visible = ordered if limit <= 0 else ordered[:limit]
    cumulative = 0.0
    out = []
    for pos, row in enumerate(visible, 1):
        value = _finite(row["valor"])
        share = value / universe * 100 if universe > 0 else None
        cumulative += share or 0
        out.append({**row, "posicion": pos, "participacion_pct": share,
                    "participacion_acumulada_pct": cumulative if share is not None else None})
    return out


def pareto(rows: list[dict], target: float = 75) -> dict:
    target = min(100.0, max(0.0, _finite(target)))
    positives = sorted((r for r in rows if _finite(r["valor"]) > 0),
                       key=lambda r: _finite(r["valor"]), reverse=True)
    universe = sum(_finite(r["valor"]) for r in positives)
    selected, cumulative = [], 0.0
    if universe > 0:
        for row in positives:
            share = _finite(row["valor"]) / universe * 100
            cumulative += share
            selected.append({**row, "participacion_pct": share,
                             "participacion_acumulada_pct": cumulative})
            if cumulative >= target:
                break
    return {"objetivo_pct": target, "alcanzado_pct": cumulative,
            "elementos_incluidos": len(selected), "elementos_totales": len(rows),
            "valor_seleccionado": sum(_finite(r["valor"]) for r in selected),
            "valor_universo": universe, "items": selected}


def compare_periods(current: float | None, previous: float | None) -> dict:
    if current is None or previous is None:
        return {"actual": current, "comparado": previous, "diferencia": None,
                "variacion_pct": None, "status": "datos_incompletos"}
    difference = _finite(current) - _finite(previous)
    return {"actual": _finite(current), "comparado": _finite(previous),
            "diferencia": difference,
            "variacion_pct": difference / abs(_finite(previous)) * 100 if _finite(previous) != 0 else None,
            "status": "ok" if previous != 0 else "base_cero"}


class AnalyticsService:
    def __init__(self, engine):
        self.engine = engine

    def dataset(self):
        with self.engine.connect() as conn:
            df = pd.read_sql(text("SELECT * FROM planificacion_sop"), conn)
        return df, resolve_fields(df.columns)

    def _has_table(self, table):
        return inspect(self.engine).has_table(table)

    def fact_dataset(self, metric: str):
        definition = SOURCE_DEFS.get(metric)
        if not definition:
            return None, None
        table, value_col, kind = definition
        if not self._has_table(table):
            return None, {"metric": metric, "available": False, "reason": f"Falta tabla {table}"}
        with self.engine.connect() as conn:
            df = pd.read_sql(text(f'SELECT * FROM {table}'), conn)
            if self._has_table('dim_productos') and 'sku' in df:
                dim = pd.read_sql(text('SELECT sku, familia, categoria, subcategoria, formato FROM dim_productos'), conn)
                dim['sku'] = dim['sku'].fillna('').astype(str).str.strip()
                dim = dim.drop_duplicates('sku', keep='last')
                missing = [c for c in ('familia','categoria','subcategoria','formato') if c not in df]
                if missing:
                    df['sku'] = df['sku'].fillna('').astype(str).str.strip()
                    df = df.merge(dim[['sku',*missing]], on='sku', how='left', validate='many_to_one')
        df["valor"] = pd.to_numeric(df.get(value_col), errors="coerce")
        return df, {"metric": metric, "available": True, "source": table,
                    "value_column": value_col, "kind": kind}

    @staticmethod
    def _filter_fact(df, filters):
        result=df.copy()
        mapping={"sku":"sku","codigo":"codigo_femaco","tienda":"tienda",
                 "tienda_id":"tienda_id","familia":"familia","formato":"formato"}
        for key,col in mapping.items():
            values=(filters or {}).get(key)
            if values and col in result:
                values=values if isinstance(values,list) else [values]
                result=result[result[col].fillna('').astype(str).isin([str(v) for v in values])]
        if "periodo" in result:
            dates=pd.to_datetime(result["periodo"],errors="coerce")
            if (filters or {}).get("desde"): result=result[dates >= pd.to_datetime(filters["desde"])]
            if (filters or {}).get("hasta"): result=result[dates <= pd.to_datetime(filters["hasta"])]
        return result

    @staticmethod
    def _fact_dimension(df, dimension):
        candidates={"producto":["sku","producto"],"sku":["sku"],"codigo":["codigo_femaco"],
                    "tienda":["tienda_id","tienda"],"formato":["formato"],"periodo":["periodo"]}
        cols=[c for c in candidates.get(dimension,[dimension]) if c in df]
        if not cols: return []
        work=df.copy()
        for c in cols: work[c]=work[c].fillna('Sin clasificación').astype(str)
        work["_id"]=work[cols[0]]
        work["_description"]=work[cols[-1]]
        grouped=work.groupby(["_id","_description"],dropna=False)["valor"].sum(min_count=1).reset_index()
        return [{"id":str(r["_id"]),"descripcion":str(r["_description"]),"valor":_finite(r["valor"])}
                for _,r in grouped.iterrows()]

    @staticmethod
    def _snapshot_scope(df, source, filters):
        if source and source.get("kind") == "snapshot" and "periodo" in df and not any((filters or {}).get(k) for k in ("desde","hasta")):
            periods=pd.to_datetime(df["periodo"],errors="coerce")
            if periods.notna().any(): return df[periods == periods.max()]
        return df

    def context(self, filters=None):
        df, fields = self.dataset()
        filtered = apply_filters(df, filters or {}, fields)
        return filtered, fields

    def metadata(self):
        df, fields = self.dataset()
        options = {}
        for key in ("familia", "formato", "sku", "codigo"):
            col = fields.get(key)
            options[key] = sorted(df[col].dropna().astype(str).unique().tolist()) if col else []
        enabled = {k: bool(v) for k, v in fields.items()}
        sources={metric:{"available":self._has_table(table),"source":table,"column":column,"kind":kind}
                 for metric,(table,column,kind) in SOURCE_DEFS.items()}
        for dimension,table in (("tienda","analytics_sellout_mensual"),):
            if self._has_table(table):
                with self.engine.connect() as conn:
                    vals=conn.execute(text(f"SELECT DISTINCT tienda FROM {table} WHERE tienda IS NOT NULL AND tienda <> '' ORDER BY tienda")).scalars().all()
                options[dimension]=list(vals)
        return {"fields": fields, "metrics_available": enabled, "sources":sources,"options": options,
                "rows": len(df), "updated_at": datetime.now(timezone.utc).isoformat()}

    def overview(self, filters=None):
        df, fields = self.context(filters)
        total = lambda metric: _finite(pd.to_numeric(df[fields[metric]], errors="coerce").sum()) if fields.get(metric) else None
        stock = total("inventario")
        sales = total("sell_out")
        coverage = stock / (sales / 4.33) if stock is not None and sales and sales > 0 else None
        return {"kpis": {"sell_out_unidades": sales, "sell_in_unidades": total("sell_in"),
                         "inventario_unidades": stock, "transito_unidades": total("transito"),
                         "sku_activos": int(df[fields["sku"]].nunique()) if fields.get("sku") else len(df),
                         "cobertura_semanas": coverage},
                "availability": {"sell_out_clp": "Datos monetarios no disponibles en la fuente consolidada",
                                 "sell_in_clp": "Datos monetarios no disponibles en la fuente consolidada",
                                 "margen": "Costo y precio de venta aún no están integrados"},
                "rows": len(df)}

    def executive(self, filters=None):
        """Resumen multifuente; cada KPI explicita periodo y base comparada."""
        kpis = {}
        for metric in ("sell_out_clp", "sell_out_unidades", "sell_in_clp", "sell_in_unidades"):
            fact, source = self.fact_dataset(metric)
            if fact is None or "periodo" not in fact:
                kpis[metric] = {"available": False, "source": source}
                continue
            scoped = self._filter_fact(fact, filters or {}).copy()
            scoped["periodo"] = pd.to_datetime(scoped["periodo"], errors="coerce")
            monthly = scoped.dropna(subset=["periodo"]).groupby("periodo").valor.sum(min_count=1).sort_index()
            if monthly.empty:
                kpis[metric] = {"available": False, "source": source, "reason": "Sin periodos para los filtros"}
                continue
            current_period = monthly.index[-1]
            current = _finite(monthly.iloc[-1])
            previous_period = current_period - pd.DateOffset(months=1)
            previous_year = current_period - pd.DateOffset(years=1)
            prior = monthly.get(previous_period)
            yoy = monthly.get(previous_year)
            ytd_current = monthly[(monthly.index.year == current_period.year) & (monthly.index.month <= current_period.month)].sum()
            ytd_previous = monthly[(monthly.index.year == current_period.year - 1) & (monthly.index.month <= current_period.month)].sum()
            kpis[metric] = {
                "available": True, "value": current, "period": str(current_period.date()), "source": source,
                "previous": compare_periods(current, None if pd.isna(prior) else prior),
                "previous_year": compare_periods(current, None if pd.isna(yoy) else yoy),
                "ytd": compare_periods(_finite(ytd_current), _finite(ytd_previous) if ytd_previous != 0 else None),
                "trend": "up" if prior is not None and current > prior else ("down" if prior is not None and current < prior else "flat"),
            }
        sales_metric = "sell_out_clp" if kpis.get("sell_out_clp", {}).get("available") else "sell_out_unidades"
        product_rank = self.ranked("producto", sales_metric, filters, 0, False).get("items", [])
        store_rank = self.ranked("tienda", sales_metric, filters, 0, False).get("items", [])
        def concentration(items, n=10):
            total = sum(_finite(x.get("valor")) for x in items)
            top = sum(_finite(x.get("valor")) for x in items[:n])
            return {"top": n, "share_pct": top / total * 100 if total else None, "universe": len(items)}
        inventory, inventory_source = self.fact_dataset("inventario_clp")
        inventory_value = None
        inventory_period = None
        if inventory is not None and "periodo" in inventory:
            scoped = self._snapshot_scope(self._filter_fact(inventory, filters or {}), inventory_source, filters)
            inventory_value = _finite(scoped.valor.sum())
            periods = pd.to_datetime(scoped.periodo, errors="coerce")
            inventory_period = str(periods.max().date()) if periods.notna().any() else None
        return {
            "kpis": kpis,
            "concentration": {"products": concentration(product_rank), "stores": concentration(store_rank)},
            "participation": {
                "family": self.ranked("familia", sales_metric, filters, 0, False).get("items", []),
                "format": self.ranked("formato", sales_metric, filters, 0, False).get("items", []),
            },
            "inventory_value": {"value": inventory_value, "period": inventory_period, "source": inventory_source},
            "risks": self.alerts(filters),
            "metric_used_for_participation": sales_metric,
        }

    def ranked(self, dimension, metric, filters=None, limit=20, bottom=False):
        if metric in SOURCE_DEFS:
            fact,source=self.fact_dataset(metric)
            if fact is None: return {"items":[],"dimension":dimension,"metric":metric,"source":source}
            scoped=self._snapshot_scope(self._filter_fact(fact,filters or {}),source,filters)
            rows=self._fact_dimension(scoped,dimension)
            return {"items":ranking(rows,limit,bottom),"dimension":dimension,"metric":metric,"source":source}
        df, fields = self.context(filters)
        return {"items": ranking(aggregate_dimension(df, dimension, metric, fields), limit, bottom),
                "dimension": dimension, "metric": metric}

    def pareto(self, dimension, metric, filters=None, target=75):
        if metric in SOURCE_DEFS:
            fact,source=self.fact_dataset(metric)
            if fact is None: return {**pareto([],target),"source":source}
            scoped=self._snapshot_scope(self._filter_fact(fact,filters or {}),source,filters)
            result=pareto(self._fact_dimension(scoped,dimension),target)
            return {**result,"source":source}
        df, fields = self.context(filters)
        return pareto(aggregate_dimension(df, dimension, metric, fields), target)

    def quality(self):
        df, fields = self.dataset()
        sku = fields.get("sku")
        return {"source": "planificacion_sop", "records": len(df),
                "duplicate_sku": int(df.duplicated(sku).sum()) if sku else None,
                "missing_sku": int(df[sku].isna().sum()) if sku else None,
                "columns": len(df.columns), "fields": fields,
                "warnings": [f"{key}: dato no disponible" for key, value in fields.items() if not value],
                "updated_at": datetime.now(timezone.utc).isoformat()}

    def series(self, metric, filters=None, dimension="periodo"):
        fact,source=self.fact_dataset(metric)
        if fact is None: return {"items":[],"source":source}
        return {"items":self._fact_dimension(self._filter_fact(fact,filters or {}),dimension),"source":source}

    def comparison(self, metric, filters=None, mode="previous_period"):
        fact,source=self.fact_dataset(metric)
        if fact is None or "periodo" not in fact: return {**compare_periods(None,None),"source":source}
        filtered=self._filter_fact(fact,filters or {})
        monthly=filtered.assign(periodo=pd.to_datetime(filtered.periodo)).groupby('periodo').valor.sum().sort_index()
        if monthly.empty: return {**compare_periods(None,None),"source":source}
        current_date=monthly.index[-1]
        previous_date=current_date-pd.DateOffset(years=1) if mode=='previous_year' else current_date-pd.DateOffset(months=1)
        result=compare_periods(monthly.get(current_date),monthly.get(previous_date))
        return {**result,"periodo_actual":str(current_date.date()),"periodo_comparado":str(previous_date.date()),"source":source,
                "warning":"El último periodo puede estar incompleto" if current_date.month==datetime.now().month else None}

    def export_xlsx(self, metric, dimension, filters=None, mode="ranking", limit=0, target=75):
        payload=self.pareto(dimension,metric,filters,target) if mode=='pareto' else self.ranked(dimension,metric,filters,limit,False)
        rows=payload.get('items',[]); wb=Workbook(); ws=wb.active; ws.title='Datos'
        headers=list(rows[0].keys()) if rows else ['estado']; ws.append(headers)
        if rows:
            for row in rows: ws.append([row.get(h) for h in headers])
        else: ws.append(['Datos no disponibles'])
        for cell in ws[1]: cell.font=Font(bold=True,color='FFFFFF'); cell.fill=PatternFill('solid',fgColor='24352B')
        meta=wb.create_sheet('Metadata'); metadata=[('Fecha generación',datetime.now(timezone.utc).isoformat()),('Métrica',metric),
            ('Dimensión',dimension),('Modo',mode),('Filtros',str(filters or {})),('Fuente',str(payload.get('source') or 'planificacion_sop')),
            ('Definición','Participación calculada sobre el universo filtrado antes de limitar resultados')]
        for row in metadata: meta.append(row)
        meta.column_dimensions['A'].width=24; meta.column_dimensions['B'].width=80
        out=BytesIO(); wb.save(out); out.seek(0); return out

    def abc(self, metric, filters=None, threshold_a=80, threshold_b=95):
        fact,source=self.fact_dataset(metric)
        if fact is None: return {**classify_abc([],threshold_a,threshold_b),'source':source}
        rows=self._fact_dimension(self._filter_fact(fact,filters or {}),'producto')
        return {**classify_abc(rows,threshold_a,threshold_b),'source':source}

    def xyz(self, metric='sell_out_unidades', filters=None, threshold_x=.5, threshold_y=1.0, min_periods=6):
        fact,source=self.fact_dataset(metric)
        if fact is None or 'periodo' not in fact: return {**classify_xyz([],threshold_x,threshold_y,min_periods),'source':source}
        scoped=self._filter_fact(fact,filters or {})
        monthly=scoped.groupby(['sku','periodo'],dropna=False).valor.sum(min_count=1).reset_index()
        records=[{'id':r.sku,'periodo':str(r.periodo),'valor':r.valor,'missing':pd.isna(r.valor)} for r in monthly.itertuples()]
        return {**classify_xyz(records,threshold_x,threshold_y,min_periods),'source':source}

    def abc_xyz(self, metric='sell_out_unidades', filters=None, threshold_a=80, threshold_b=95,
                threshold_x=.5, threshold_y=1.0, min_periods=6):
        abc=self.abc(metric,filters,threshold_a,threshold_b); xyz=self.xyz(metric,filters,threshold_x,threshold_y,min_periods)
        xyz_map={x['id']:x for x in xyz['items']}; items=[]
        for row in abc['items']:
            x=xyz_map.get(row['id'],{'xyz':'N'}); items.append({**row,**x,'matrix':f"{row['abc']}{x['xyz']}"})
        summary=[]
        for a in 'ABC':
            for x in 'XYZN': summary.append({'cell':f'{a}{x}','skus':sum(i['matrix']==f'{a}{x}' for i in items)})
        return {'items':items,'summary':summary,'source':abc.get('source')}

    def contribution(self, metric, filters=None, dimension='producto', mode='previous_period'):
        fact,source=self.fact_dataset(metric)
        if fact is None or 'periodo' not in fact: return {**growth_contribution([],[]),'source':source}
        scoped=self._filter_fact(fact,filters or {}); periods=pd.to_datetime(scoped.periodo,errors='coerce')
        if not periods.notna().any(): return {**growth_contribution([],[]),'source':source}
        current=periods.max(); previous=current-pd.DateOffset(years=1 if mode=='previous_year' else 0,months=0 if mode=='previous_year' else 1)
        current_rows=self._fact_dimension(scoped[periods==current],dimension)
        previous_rows=self._fact_dimension(scoped[periods==previous],dimension)
        return {**growth_contribution(current_rows,previous_rows),'periodo_actual':str(current.date()),
                'periodo_anterior':str(previous.date()),'source':source}

    def heatmap(self, metric, filters=None, rows='sku', columns='tienda', limit=30):
        fact,source=self.fact_dataset(metric)
        if fact is None: return {**build_heatmap([]),'source':source}
        scoped=self._filter_fact(fact,filters or {})
        if rows not in scoped or columns not in scoped: return {**build_heatmap([]),'source':source}
        records=scoped.groupby([rows,columns],dropna=False).valor.sum(min_count=1).reset_index().to_dict('records')
        return {**build_heatmap(records,rows,columns,'valor',limit,limit),'source':source}

    def product_detail(self, sku):
        result={'sku':str(sku),'sources':{},'commercial':{},'inventory':[], 'operational':{}}
        with self.engine.connect() as conn:
            if self._has_table('dim_productos'):
                row=conn.execute(text('SELECT * FROM dim_productos WHERE sku=:sku'),{'sku':str(sku)}).mappings().first()
                result['identification']=dict(row) if row else None
            if self._has_table('planificacion_sop'):
                row=conn.execute(text('SELECT * FROM planificacion_sop WHERE sku=:sku'),{'sku':str(sku)}).mappings().first()
                result['operational']=dict(row) if row else {}
        for metric in ('sell_out_unidades','sell_out_clp','sell_in_unidades','sell_in_clp'):
            data=self.series(metric,{'sku':[str(sku)]}); result['commercial'][metric]=data['items']; result['sources'][metric]=data.get('source')
        fact,source=self.fact_dataset('inventario_unidades')
        if fact is not None:
            inv=self._filter_fact(fact,{'sku':[str(sku)]}); result['inventory']=inv.where(pd.notna(inv),None).to_dict('records')
        return result

    def store_detail(self, store):
        result={'store':str(store),'commercial':{},'inventory':[],'sources':{}}
        for metric in ('sell_out_unidades','sell_out_clp'):
            data=self.series(metric,{'tienda':[str(store)]}); result['commercial'][metric]=data['items']; result['sources'][metric]=data.get('source')
        result['top_products']=self.ranked('producto','sell_out_clp',{'tienda':[str(store)]},20,False)['items']
        fact,_=self.fact_dataset('inventario_unidades')
        if fact is not None:
            inv=self._filter_fact(fact,{'tienda':[str(store)]})
            result['inventory']=inv.where(pd.notna(inv),None).to_dict('records')
        return result

    def alerts(self, filters=None):
        df,fields=self.context(filters); alerts=[]; now=datetime.now(timezone.utc).isoformat()
        for _,row in df.iterrows():
            sku=str(row.get(fields.get('sku')) or ''); stock=_finite(row.get(fields.get('inventario'))) if fields.get('inventario') else 0
            sales=_finite(row.get(fields.get('sell_out'))) if fields.get('sell_out') else 0
            coverage=stock/(sales/4.33) if sales>0 else None
            if sales>0 and stock<=0: alerts.append({'entity':sku,'indicator':'stock','value':stock,'threshold':0,'reason':'Producto relevante sin inventario','priority':'alta','updated_at':now})
            elif coverage is not None and coverage<2: alerts.append({'entity':sku,'indicator':'cobertura_semanas','value':coverage,'threshold':2,'reason':'Riesgo de quiebre','priority':'alta','updated_at':now})
            elif coverage is not None and coverage>16: alerts.append({'entity':sku,'indicator':'cobertura_semanas','value':coverage,'threshold':16,'reason':'Posible sobrestock','priority':'media','updated_at':now})
            elif sales==0 and stock>0: alerts.append({'entity':sku,'indicator':'sell_out','value':0,'threshold':0,'reason':'Inventario sin movimiento reciente','priority':'media','updated_at':now})
        return {'items':alerts,'count':len(alerts),'external_notifications':False}

    def forecast_versions(self, limit=20):
        if not self._has_table('forecast_versiones'):
            return {'items': [], 'available': False, 'reason': 'Aún no existen corridas versionadas'}
        with self.engine.connect() as conn:
            rows=conn.execute(text('''
                SELECT version_id, generated_at, base_date, parameters, source,
                       (SELECT COUNT(*) FROM forecast_version_detalle d WHERE d.version_id=v.version_id) AS rows
                FROM forecast_versiones v ORDER BY generated_at DESC LIMIT :limit
            '''),{'limit':limit}).mappings().all()
        return {'items':[dict(r) for r in rows],'available':True}

    def forecast_comparison(self, current_version=None, previous_version=None):
        if not self._has_table('forecast_versiones') or not self._has_table('forecast_version_detalle'):
            return {'items': [], 'available': False, 'reason': 'Aún no existen corridas versionadas'}
        versions=self.forecast_versions(2)['items']
        current_version=current_version or (versions[0]['version_id'] if versions else None)
        previous_version=previous_version or (versions[1]['version_id'] if len(versions)>1 else None)
        if not current_version or not previous_version:
            return {'items': [], 'available': False, 'reason': 'Se requieren al menos dos versiones'}
        with self.engine.connect() as conn:
            rows=conn.execute(text('''
                SELECT c.sku, c.periodo_proyectado, c.horizonte, c.metrica,
                       c.valor AS actual, p.valor AS anterior, c.valor-p.valor AS diferencia
                FROM forecast_version_detalle c
                FULL OUTER JOIN forecast_version_detalle p
                  ON p.sku=c.sku AND p.periodo_proyectado=c.periodo_proyectado AND p.metrica=c.metrica
                 AND p.version_id=:previous
                WHERE c.version_id=:current
                ORDER BY ABS(COALESCE(c.valor,0)-COALESCE(p.valor,0)) DESC
            '''),{'current':current_version,'previous':previous_version}).mappings().all()
        return {'items':[dict(r) for r in rows], 'available':True,
                'current_version':current_version,'previous_version':previous_version}

    def purchases_analytics(self):
        """Lectura analítica de PI/OC; no altera numeración ni estados operativos."""
        if not self._has_table('ordenes_compra_registro') or not self._has_table('ordenes_compra_detalle'):
            return {'available':False,'reason':'Tablas de órdenes de compra no disponibles','items':[]}
        with self.engine.connect() as conn:
            rows=conn.execute(text('''
                SELECT d.numero_oc, d.sku, d.codigo_femaco, d.nombre_producto,
                       d.nombre_familia AS familia, d.cantidad_pedida, d.cantidad_despachada,
                       d.diferencia, d.estado_entrega, r.etapa, r.estado_oc,
                       r.fecha_pedido, r.fecha_entrega
                FROM ordenes_compra_detalle d
                JOIN ordenes_compra_registro r ON r.id=d.oc_id
                ORDER BY COALESCE(r.fecha_pedido,r.fecha_entrega) DESC, d.numero_oc, d.sku
            ''')).mappings().all()
        items=[dict(r) for r in rows]
        by_product={}
        for row in items:
            key=str(row.get('sku') or row.get('codigo_femaco') or 'Sin código')
            agg=by_product.setdefault(key,{'id':key,'producto':row.get('nombre_producto'),'familia':row.get('familia'),
                                           'pedida':0.0,'despachada':0.0,'diferencia':0.0})
            agg['pedida']+=_finite(row.get('cantidad_pedida')); agg['despachada']+=_finite(row.get('cantidad_despachada'))
            agg['diferencia']+=_finite(row.get('diferencia'))
        ranking_rows=sorted(by_product.values(),key=lambda x:x['pedida'],reverse=True)
        return {'available':True,'source':'ordenes_compra_registro + ordenes_compra_detalle','items':items,
                'summary':{'orders':len({str(x.get('numero_oc')) for x in items}),
                           'requested_units':sum(_finite(x.get('cantidad_pedida')) for x in items),
                           'dispatched_units':sum(_finite(x.get('cantidad_despachada')) for x in items)},
                'by_product':ranking_rows}

    def maquila_analytics(self):
        """Necesidad sugerida; no se presenta como producción ejecutada."""
        if not self._has_table('ordenes_maquila') or not self._has_table('orden_maquila_detalle'):
            return {'available':False,'reason':'Tablas de maquila no disponibles','items':[]}
        with self.engine.connect() as conn:
            rows=conn.execute(text('''
                SELECT o.numero_oc, o.estado_oc, o.estado_procesamiento, d.sku, d.nombre_producto,
                       d.cantidad_solicitada, d.cantidad_pendiente, d.cantidad_a_maquilar,
                       d.es_maquilable, d.estado_analisis,
                       COALESCE(p.familia,p.categoria,p.subcategoria) AS familia
                FROM orden_maquila_detalle d
                JOIN ordenes_maquila o ON o.id=d.orden_id
                LEFT JOIN dim_productos p ON p.sku=d.sku
                WHERE o.activa=TRUE
                ORDER BY d.cantidad_a_maquilar DESC, d.sku
            ''')).mappings().all()
            materials=[]
            if self._has_table('receta_maquila_componentes'):
                materials=conn.execute(text('''
                    SELECT c.sku_componente AS sku, c.nombre_componente AS nombre,
                           SUM(d.cantidad_a_maquilar*c.cantidad_por_unidad) AS requerido,
                           MAX(m.stock_actual) AS disponible
                    FROM orden_maquila_detalle d
                    JOIN receta_maquila_componentes c ON c.receta_id=d.receta_maquila_id
                    LEFT JOIN materiales_maquila m ON m.sku=c.sku_componente
                    JOIN ordenes_maquila o ON o.id=d.orden_id
                    WHERE o.activa=TRUE AND d.cantidad_a_maquilar>0 AND c.tipo_componente='MATERIAL'
                    GROUP BY c.sku_componente,c.nombre_componente
                    ORDER BY requerido DESC
                ''')).mappings().all()
        items=[dict(r) for r in rows]
        return {'available':True,'source':'ordenes_maquila + orden_maquila_detalle + recetas','items':items,
                'materials':[dict(r) for r in materials],
                'summary':{'suggested_units':sum(_finite(x.get('cantidad_a_maquilar')) for x in items),
                           'products':len({str(x.get('sku')) for x in items if _finite(x.get('cantidad_a_maquilar'))>0}),
                           'blocked':sum(not bool(x.get('es_maquilable')) and _finite(x.get('cantidad_pendiente'))>0 for x in items)},
                'warning':'Necesidad calculada o sugerida; no equivale a maquila efectivamente ejecutada'}
