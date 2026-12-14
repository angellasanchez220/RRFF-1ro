"""Motores analíticos puros para clasificaciones, contribuciones y matrices."""
from __future__ import annotations
import math
from collections import defaultdict

def _num(value):
    try:
        result=float(value)
        return result if math.isfinite(result) else 0.0
    except (TypeError,ValueError): return 0.0

def classify_abc(rows, threshold_a=80.0, threshold_b=95.0):
    if not 0 < threshold_a < threshold_b <= 100:
        raise ValueError('Los umbrales ABC deben cumplir 0 < A < B <= 100')
    ordered=sorted(rows,key=lambda r:_num(r.get('valor')),reverse=True)
    total=sum(max(0,_num(r.get('valor'))) for r in ordered)
    cumulative=0.0; result=[]
    for row in ordered:
        value=max(0,_num(row.get('valor'))); before=cumulative
        share=value/total*100 if total>0 else None; cumulative+=share or 0
        category='A' if before < threshold_a else ('B' if before < threshold_b else 'C')
        result.append({**row,'abc':category,'participacion_pct':share,'participacion_acumulada_pct':cumulative})
    return {'items':result,'threshold_a':threshold_a,'threshold_b':threshold_b,'total':total,
            'summary':[{ 'abc':c,'skus':sum(x['abc']==c for x in result),
                         'participacion_pct':sum((x['participacion_pct'] or 0) for x in result if x['abc']==c)} for c in 'ABC']}

def classify_xyz(records, threshold_x=.5, threshold_y=1.0, min_periods=6):
    grouped=defaultdict(list)
    for row in records: grouped[str(row.get('id') or row.get('sku'))].append(row)
    output=[]
    for key,rows in grouped.items():
        observed=[_num(r.get('valor')) for r in rows if not r.get('missing',False)]
        missing=sum(bool(r.get('missing',False)) for r in rows); periods=len(observed)
        mean=sum(observed)/periods if periods else 0
        variance=sum((v-mean)**2 for v in observed)/periods if periods else 0
        std=math.sqrt(variance); cv=std/mean if mean>0 else None; zeros=sum(v==0 for v in observed)
        intermittent=periods>0 and zeros/periods>=.5
        if periods<min_periods or mean<=0: xyz='N'
        elif intermittent or cv>threshold_y: xyz='Z'
        elif cv<=threshold_x: xyz='X'
        else: xyz='Y'
        output.append({'id':key,'xyz':xyz,'promedio':mean,'desviacion':std,'cv':cv,
                       'periodos':periods,'periodos_cero':zeros,'periodos_sin_dato':missing,
                       'demanda_intermitente':intermittent})
    return {'items':output,'threshold_x':threshold_x,'threshold_y':threshold_y,'min_periods':min_periods}

def growth_contribution(current_rows, previous_rows):
    current={str(r['id']):_num(r.get('valor')) for r in current_rows}; previous={str(r['id']):_num(r.get('valor')) for r in previous_rows}
    total_change=sum(current.values())-sum(previous.values()); result=[]
    for key in set(current)|set(previous):
        actual=current.get(key,0); prior=previous.get(key,0); diff=actual-prior
        result.append({'id':key,'actual':actual,'anterior':prior,'diferencia':diff,
                       'variacion_pct':diff/abs(prior)*100 if prior else None,
                       'contribucion_pct':diff/total_change*100 if total_change else None})
    result.sort(key=lambda x:abs(x['diferencia']),reverse=True)
    return {'items':result,'cambio_total':total_change}

def build_heatmap(records, row_key='sku', column_key='tienda', value_key='valor', max_rows=30, max_columns=30):
    row_totals=defaultdict(float); col_totals=defaultdict(float); values={}
    for item in records:
        r=str(item.get(row_key,'')); c=str(item.get(column_key,'')); raw=item.get(value_key)
        if not r or not c: continue
        if raw is not None: row_totals[r]+=_num(raw); col_totals[c]+=_num(raw)
        values[(r,c)]=None if raw is None else values.get((r,c),0)+_num(raw)
    rows=[x for x,_ in sorted(row_totals.items(),key=lambda x:x[1],reverse=True)[:max_rows]]
    columns=[x for x,_ in sorted(col_totals.items(),key=lambda x:x[1],reverse=True)[:max_columns]]
    cells=[]
    for r in rows:
        for c in columns:
            value=values.get((r,c)); cells.append({'row':r,'column':c,'valor':value,
                'status':'missing' if value is None else ('negative' if value<0 else ('zero' if value==0 else 'value'))})
    return {'rows':rows,'columns':columns,'cells':cells}
