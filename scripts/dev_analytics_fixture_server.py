"""Servidor visual aislado para Analítica. Solo desarrollo; no conecta a PostgreSQL."""
from __future__ import annotations
import argparse, json, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

ROOT=Path(__file__).resolve().parents[1]
DIST=ROOT/'rrff-app'/'dist'
PRODUCTS=[('6309001','Lineal CR 25 mm'),('6309002','PDQ montaje'),('PQ1041','Accesorio profesional'),('F2452','Formato complementario')]
STORES=['Sodimac Cerrillos','Sodimac Maipú','Sodimac Ñuñoa','Sodimac Las Condes']

def rank(dimension='producto'):
    source=STORES if dimension=='tienda' else [f'{sku} · {name}' for sku,name in PRODUCTS]
    return [{'id':x.split(' · ')[0],'descripcion':x,'valor':12500000-i*2100000,'posicion':i+1,'participacion_pct':34-i*5,'participacion_acumulada_pct':34+i*20} for i,x in enumerate(source)]

class Handler(BaseHTTPRequestHandler):
    def _json(self,payload,status=200):
        data=json.dumps(payload,ensure_ascii=False,default=str).encode();self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def _body(self):
        size=int(self.headers.get('Content-Length','0'));return json.loads(self.rfile.read(size) or b'{}')
    def do_POST(self):
        path=urlparse(self.path).path;body=self._body()
        if path=='/api/auth/login':return self._json({'access_token':'fixture-token','token_type':'bearer','role':'admin','username':'fixture-user','permisos':{}})
        if path=='/api/analytics/views':return self._json({'id':'fixture-view','schema_version':1})
        if path.endswith('/ranking'):
            from urllib.parse import parse_qs
            dimension=parse_qs(urlparse(self.path).query).get('dimension',['producto'])[0];return self._json({'items':rank(dimension),'source':{'source':'fixture visual aislado'}})
        if path.endswith('/pareto'):return self._json({'items':rank(),'elementos_incluidos':3,'elementos_totales':4,'alcanzado_pct':78})
        if path.endswith('/series'):return self._json({'items':[{'id':f'2026-{m:02d}-01','descripcion':f'2026-{m:02d}','valor':7000000+m*550000} for m in range(1,11)]})
        if path.endswith('/comparison'):return self._json({'actual':12500000,'comparado':11000000,'diferencia':1500000,'variacion_pct':13.6})
        if path.endswith('/executive'):return self._json({'kpis':{k:{'available':False,'source':{'reason':'fixture: histórico pendiente'}} for k in ['sell_out_clp','sell_out_unidades','sell_in_clp','sell_in_unidades']},'inventory_financial':{'femaco_cost_clp':{'value':184650300,'partial':False,'pending_units':0},'femaco_sale_clp':{'value':286420000,'partial':False,'missing_price_skus':0},'stores_sale_clp':{'value':412780000,'partial':False,'missing_price_units':0,'period':'2026-11-01'}},'concentration':{'products':{'share_pct':None},'stores':{'share_pct':None}},'risks':{'count':3}})
        if path.endswith('/contribution'):return self._json({'periodo_actual':'2026-11-01','periodo_anterior':'2026-10-01','items':[{'id':sku,'actual':5000000-i*600000,'anterior':4200000-i*400000,'diferencia':800000-i*200000,'contribucion_pct':45-i*10} for i,(sku,_) in enumerate(PRODUCTS)]})
        if path.endswith('/abc-xyz'):return self._json({'summary':[{'cell':f'{a}{x}','skus':(ord(a)+ord(x))%9+1} for a in 'ABC' for x in 'XYZN'],'items':[]})
        if path.endswith('/heatmap'):
            rows=[x[0] for x in PRODUCTS];cols=STORES;return self._json({'rows':rows,'columns':cols,'cells':[{'row':r,'column':c,'valor':(i-j)*15,'status':'zero' if i==j else ('negative' if i<j else 'value')} for i,r in enumerate(rows) for j,c in enumerate(cols)]})
        if path.endswith('/alerts'):return self._json({'count':3,'items':[{'entity':'PQ1041','priority':'alta','indicator':'cobertura_semanas','value':1.3,'reason':'Riesgo de quiebre'},{'entity':'6309002','priority':'media','indicator':'inventario','value':4800,'reason':'Posible sobrestock'},{'entity':'F2452','priority':'media','indicator':'sell_out','value':0,'reason':'Sin movimiento reciente'}]})
        if path.endswith('/overview'):return self._json({'kpis':{'sell_out_unidades':8236,'sell_in_unidades':7640,'inventario_unidades':34560,'transito_unidades':5980,'sku_activos':242,'cobertura_semanas':18.2},'rows':242})
        if path.endswith('/export-xlsx'):return self._json({'detail':'No disponible en fixture'},501)
        return self._json({})
    def do_PUT(self):self._body();self._json({'ok':True})
    def do_DELETE(self):self._json({'ok':True})
    def do_GET(self):
        path=urlparse(self.path).path
        if path=='/api/auth/me':return self._json({'username':'fixture-user','role':'admin','permisos':{}})
        if path=='/api/analytics/metadata':return self._json({'fields':{'familia':'familia'},'metrics_available':{'sell_out':True,'inventario':True,'transito':True,'forecast':True},'sources':{k:{'available':False,'source':'fixture: histórico pendiente'} for k in ['sell_out_clp','sell_out_unidades','sell_in_clp','sell_in_unidades','inventario_unidades','inventario_clp']},'options':{'familia':['CR','PDQ'],'tienda':[]}})
        if path=='/api/analytics/views':return self._json({'items':[]})
        if path=='/api/analytics/quality':return self._json({'records':242,'duplicate_sku':0,'missing_sku':0,'warnings':[]})
        if path=='/api/analytics/forecast-versions':return self._json({'available':True,'items':[{'version_id':'v2','generated_at':'2026-12-14T12:00:00Z','base_date':'2026-12-14','rows':5808},{'version_id':'v1','generated_at':'2026-11-14T12:00:00Z','base_date':'2026-11-14','rows':5808}]})
        if path=='/api/analytics/forecast-comparison':return self._json({'available':True,'items':[{} for _ in range(44)]})
        if path=='/api/analytics/purchases':return self._json({'available':True,'source':'fixture visual aislado','summary':{'orders':12,'requested_units':5400,'dispatched_units':4900},'by_product':[{'id':sku,'producto':name,'pedida':1400-i*150,'despachada':1250-i*120,'diferencia':150-i*30} for i,(sku,name) in enumerate(PRODUCTS)]})
        if path=='/api/analytics/maquila':return self._json({'available':True,'source':'fixture visual aislado','summary':{'suggested_units':1250,'products':3,'blocked':1},'items':[{'sku':sku,'nombre_producto':name,'cantidad_pendiente':500-i*80,'cantidad_a_maquilar':420-i*70,'estado_analisis':'Sugerido'} for i,(sku,name) in enumerate(PRODUCTS)]})
        if path.startswith('/api/analytics/product/') or path.startswith('/api/analytics/store/'):return self._json({'sku':'PQ1041','store':'Sodimac Maipú','identification':{'nombre_producto':'Accesorio profesional'},'commercial':{'sell_out_unidades':[1,2,3]},'inventory':[{'stock':25}],'operational':{'cobertura':2.1}})
        relative=path.lstrip('/') or 'index.html';target=(DIST/relative).resolve()
        if not str(target).startswith(str(DIST.resolve())) or not target.is_file():target=DIST/'index.html'
        data=target.read_bytes();self.send_response(200);self.send_header('Content-Type',mimetypes.guess_type(target.name)[0] or 'application/octet-stream');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def log_message(self,fmt,*args):pass

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=5187);parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--dist-dir',type=Path,default=DIST);args=parser.parse_args()
    DIST=args.dist_dir.resolve()
    if not DIST.exists():raise SystemExit('Ejecute npm run build antes de iniciar el fixture visual')
    print(f'Fixture visual: http://{args.host}:{args.port}',flush=True);ThreadingHTTPServer((args.host,args.port),Handler).serve_forever()
