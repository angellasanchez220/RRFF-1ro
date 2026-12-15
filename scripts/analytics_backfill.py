"""Backfill seguro de hechos analíticos. No aplica cambios sin --apply."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from src.analytics_transformer import transform_sellin, transform_sellout, transform_inventory
from src.loader import ANALYTICS_TABLES, _build_engine, _upsert_analytics_rows
from scripts.analytics_staging_guard import inspect_target, require_isolated_database

BUILDERS = {
    "analytics_sellout_mensual.csv": transform_sellout,
    "analytics_sellin_mensual.csv": transform_sellin,
    "analytics_inventario_tienda_mensual.csv": transform_inventory,
}

def plan_backfill(raw_dir: Path, apply: bool = False):
    if apply:
        # Falla antes de intentar siquiera abrir una conexión no acreditada.
        inspect_target()
    engine = _build_engine() if apply else None
    if engine is not None:
        require_isolated_database(engine)
    report=[]
    for filename,builder in BUILDERS.items():
        df=builder(raw_dir)
        if df is None:
            report.append({"source":filename,"status":"missing"}); continue
        table=ANALYTICS_TABLES[filename]
        summary=_upsert_analytics_rows(df,table,engine,dry_run=not apply)
        source_path = raw_dir / {"analytics_sellout_mensual.csv":"sellout_historico.csv",
                                 "analytics_sellin_mensual.csv":"sellin_historico.csv",
                                 "analytics_inventario_tienda_mensual.csv":"estado_inventario_hc.csv"}[filename]
        numeric_totals = {}
        for column in df.select_dtypes(include="number").columns:
            numeric_totals[column] = float(df[column].sum(min_count=1)) if df[column].notna().any() else None
        key_columns = [column for column in ("periodo", "sku") if column in df]
        report.append({"source":filename,"source_path":str(source_path),
                       "source_bytes":source_path.stat().st_size if source_path.exists() else None,
                       "status":"applied" if apply else "dry-run", "columns":list(df.columns),
                       "distinct_skus":int(df["sku"].nunique()) if "sku" in df else None,
                       "null_key_rows":int(df[key_columns].isna().any(axis=1).sum()) if key_columns else None,
                       "numeric_totals":numeric_totals, **summary})
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw-dir',type=Path,default=ROOT/'data'/'raw')
    parser.add_argument('--apply',action='store_true',help='Aplica cambios atómicos. Sin este flag solo simula.')
    args=parser.parse_args()
    print(json.dumps(plan_backfill(args.raw_dir,args.apply),ensure_ascii=False,indent=2,default=str))

if __name__=='__main__': main()
