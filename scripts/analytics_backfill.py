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

BUILDERS = {
    "analytics_sellout_mensual.csv": transform_sellout,
    "analytics_sellin_mensual.csv": transform_sellin,
    "analytics_inventario_tienda_mensual.csv": transform_inventory,
}

def plan_backfill(raw_dir: Path, apply: bool = False):
    engine = _build_engine() if apply else None
    report=[]
    for filename,builder in BUILDERS.items():
        df=builder(raw_dir)
        if df is None:
            report.append({"source":filename,"status":"missing"}); continue
        table=ANALYTICS_TABLES[filename]
        summary=_upsert_analytics_rows(df,table,engine,dry_run=not apply)
        report.append({"source":filename,"status":"applied" if apply else "dry-run",**summary})
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw-dir',type=Path,default=ROOT/'data'/'raw')
    parser.add_argument('--apply',action='store_true',help='Aplica cambios atómicos. Sin este flag solo simula.')
    args=parser.parse_args()
    print(json.dumps(plan_backfill(args.raw_dir,args.apply),ensure_ascii=False,indent=2,default=str))

if __name__=='__main__': main()
