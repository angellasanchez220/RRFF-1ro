"""Persistencia analítica aditiva de fuentes RAW.

Conserva granularidad mensual por producto/tienda y campos monetarios sin
intervenir en las transformaciones usadas por planificación.
"""
from pathlib import Path
import pandas as pd

CHUNK = 250_000


def _number(series):
    return pd.to_numeric(series.astype(str).str.replace('.', '', regex=False)
                         .str.replace(',', '.', regex=False)
                         .str.replace(r'[^\d.-]', '', regex=True), errors='coerce')


def _clean_text(series):
    return series.fillna('').astype(str).str.strip().str.replace(r'\.0$', '', regex=True)


def _monthly_csv(path: Path, columns: list[str], mapping: dict[str, str],
                 group: list[str], sums: list[str], date_column: str, sep=';'):
    if not path.exists():
        return None
    partials = []
    for chunk in pd.read_csv(path, sep=sep, encoding='utf-8-sig', dtype=str,
                             usecols=lambda c: c in columns, chunksize=CHUNK,
                             quotechar='"', on_bad_lines='skip'):
        chunk = chunk.rename(columns=mapping)
        if date_column not in chunk:
            continue
        chunk['periodo'] = pd.to_datetime(chunk[date_column], errors='coerce').dt.to_period('M').dt.to_timestamp()
        for col in group:
            if col != 'periodo' and col in chunk:
                chunk[col] = _clean_text(chunk[col])
        for col in sums:
            chunk[col] = _number(chunk[col]) if col in chunk else 0.0
        valid = chunk.dropna(subset=['periodo'])
        valid = valid[valid.get('sku', '').ne('')]
        partials.append(valid.groupby(group, dropna=False)[sums].sum(min_count=1).reset_index())
    if not partials:
        return pd.DataFrame(columns=group+sums)
    return pd.concat(partials).groupby(group, dropna=False)[sums].sum(min_count=1).reset_index()


def transform_sellout(raw_dir: Path):
    return _monthly_csv(raw_dir/'sellout_historico.csv',
        ['Fecha','SKU','Codigo_Femaco','Nombre_Producto','Local_ID','Local','Zona','Canal','Cantidad','Venta_Neta'],
        {'Fecha':'fecha','SKU':'sku','Codigo_Femaco':'codigo_femaco','Nombre_Producto':'producto',
         'Local_ID':'tienda_id','Local':'tienda','Zona':'zona','Canal':'canal',
         'Cantidad':'unidades','Venta_Neta':'venta_neta'},
        ['periodo','sku','codigo_femaco','producto','tienda_id','tienda','zona','canal'],
        ['unidades','venta_neta'], 'fecha')


def transform_sellin(raw_dir: Path):
    df = _monthly_csv(raw_dir/'sellin_historico.csv',
        ['Fecha_emision_OC','OC','SKU','Codigo_Femaco','Nombre_Producto','Local_ID','Local','Zona',
         'Unidades_Informadas','Unidades_Confirmadas','Costo','Neto_OC','Monto_Neto','Estado OC'],
        {'Fecha_emision_OC':'fecha','OC':'oc','SKU':'sku','Codigo_Femaco':'codigo_femaco',
         'Nombre_Producto':'producto','Local_ID':'tienda_id','Local':'tienda','Zona':'zona',
         'Unidades_Informadas':'unidades_informadas','Unidades_Confirmadas':'unidades',
         'Costo':'costo','Neto_OC':'neto_oc','Monto_Neto':'monto_neto','Estado OC':'estado_oc'},
        ['periodo','oc','sku','codigo_femaco','producto','tienda_id','tienda','zona','estado_oc'],
        ['unidades_informadas','unidades','costo','neto_oc','monto_neto'], 'fecha')
    return df


def transform_inventory(raw_dir: Path):
    path = raw_dir/'estado_inventario_hc.csv'
    if not path.exists(): return None
    cols=['Fecha Carga','SKU','Codigo_Femaco','Producto','Local_ID','Local','Zona','Formato',
          'Stock Disponible','Stock Físico','OC_X_RECIBIR','TRF_POR_RECIBIR','Precio','Valor_Stock']
    mapping={'Fecha Carga':'fecha','SKU':'sku','Codigo_Femaco':'codigo_femaco','Producto':'producto',
             'Local_ID':'tienda_id','Local':'tienda','Zona':'zona','Formato':'formato',
             'Stock Disponible':'stock_disponible','Stock Físico':'stock_fisico',
             'OC_X_RECIBIR':'oc_por_recibir','TRF_POR_RECIBIR':'trf_por_recibir',
             'Precio':'precio','Valor_Stock':'valor_stock'}
    frames=[]
    for chunk in pd.read_csv(path, sep=';', encoding='utf-8-sig', dtype=str, usecols=lambda c:c in cols,
                             chunksize=CHUNK, quotechar='"', on_bad_lines='skip'):
        chunk=chunk.rename(columns=mapping); chunk['fecha']=pd.to_datetime(chunk['fecha'], errors='coerce')
        chunk['periodo']=chunk['fecha'].dt.to_period('M').dt.to_timestamp()
        for c in ['sku','codigo_femaco','producto','tienda_id','tienda','zona','formato']: chunk[c]=_clean_text(chunk[c])
        for c in ['stock_disponible','stock_fisico','oc_por_recibir','trf_por_recibir','precio','valor_stock']: chunk[c]=_number(chunk[c])
        chunk=chunk.dropna(subset=['fecha']); chunk=chunk[chunk.sku.ne('')]
        keys=['periodo','sku','codigo_femaco','producto','tienda_id','tienda','zona','formato']
        latest=chunk.sort_values('fecha').groupby(keys,dropna=False).tail(1)
        frames.append(latest[keys+['fecha','stock_disponible','stock_fisico','oc_por_recibir','trf_por_recibir','precio','valor_stock']])
    if not frames: return pd.DataFrame()
    all_rows=pd.concat(frames).sort_values('fecha')
    keys=['periodo','sku','codigo_femaco','producto','tienda_id','tienda','zona','formato']
    return all_rows.groupby(keys,dropna=False).tail(1).reset_index(drop=True)


def build_analytics_sources(raw_dir: Path, processed_dir: Path):
    processed_dir.mkdir(parents=True, exist_ok=True)
    outputs={}
    for name, builder in [('analytics_sellout_mensual.csv',transform_sellout),
                          ('analytics_sellin_mensual.csv',transform_sellin),
                          ('analytics_inventario_tienda_mensual.csv',transform_inventory)]:
        df=builder(raw_dir)
        if df is not None:
            target=processed_dir/name; df.to_csv(target,index=False,encoding='utf-8-sig',sep=';')
            outputs[name]=target
        else: outputs[name]=None
    return outputs
