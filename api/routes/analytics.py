from fastapi import APIRouter, Body, Query, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from fastapi.responses import StreamingResponse
from api.db import engine
from api.routes.auth import require_authenticated
from api.services.analytics_service import AnalyticsService
from api.services.analytics_views import AnalyticsViewRepository, validate_view_id

router = APIRouter()
service = AnalyticsService(engine)
views = AnalyticsViewRepository(engine)

class ViewPayload(BaseModel):
    nombre: str = Field(min_length=1, max_length=100)
    descripcion: str = Field(default='', max_length=500)
    configuracion: dict
    es_predeterminada: bool = False

@router.get('/metadata')
def metadata(response: Response):
    result = service.metadata()
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    response.headers['X-Analytics-Data-Version'] = result['data_version']
    return result

@router.post('/overview')
def overview(filters: dict = Body(default={})): return service.overview(filters)

@router.post('/executive')
def executive(filters: dict = Body(default={})): return service.executive(filters)

@router.post('/ranking')
def get_ranking(filters: dict = Body(default={}), dimension: str = Query('producto'),
                metric: str = Query('sell_out'), limit: int = Query(20, ge=0, le=1000),
                bottom: bool = False):
    return service.ranked(dimension, metric, filters, limit, bottom)

@router.post('/pareto')
def get_pareto(filters: dict = Body(default={}), dimension: str = Query('producto'),
               metric: str = Query('sell_out'), target: float = Query(75, ge=0, le=100)):
    return service.pareto(dimension, metric, filters, target)

@router.get('/quality')
def quality(): return service.quality()

@router.post('/series')
def series(filters: dict = Body(default={}), metric: str = Query('sell_out_unidades'), dimension: str = Query('periodo')):
    return service.series(metric, filters, dimension)

@router.post('/comparison')
def comparison(filters: dict = Body(default={}), metric: str = Query('sell_out_unidades'), mode: str = Query('previous_period')):
    return service.comparison(metric, filters, mode)

@router.post('/export-xlsx')
def export_xlsx(filters: dict = Body(default={}), metric: str = Query('sell_out_unidades'),
                dimension: str = Query('producto'), mode: str = Query('ranking'),
                limit: int = Query(0, ge=0, le=100000), target: float = Query(75, ge=0, le=100)):
    stream=service.export_xlsx(metric,dimension,filters,mode,limit,target)
    return StreamingResponse(stream,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition':'attachment; filename=Analitica_RRFF.xlsx'})

@router.post('/abc')
def abc(filters: dict=Body(default={}),metric:str=Query('sell_out_clp'),threshold_a:float=80,threshold_b:float=95):
    return service.abc(metric,filters,threshold_a,threshold_b)

@router.post('/xyz')
def xyz(filters:dict=Body(default={}),metric:str=Query('sell_out_unidades'),threshold_x:float=.5,threshold_y:float=1,min_periods:int=6):
    return service.xyz(metric,filters,threshold_x,threshold_y,min_periods)

@router.post('/abc-xyz')
def abc_xyz(filters:dict=Body(default={}),metric:str=Query('sell_out_unidades'),threshold_a:float=80,threshold_b:float=95,threshold_x:float=.5,threshold_y:float=1,min_periods:int=6):
    return service.abc_xyz(metric,filters,threshold_a,threshold_b,threshold_x,threshold_y,min_periods)

@router.post('/contribution')
def contribution(filters:dict=Body(default={}),metric:str=Query('sell_out_clp'),dimension:str=Query('producto'),mode:str=Query('previous_period')):
    return service.contribution(metric,filters,dimension,mode)

@router.post('/heatmap')
def heatmap(filters:dict=Body(default={}),metric:str=Query('sell_out_unidades'),rows:str=Query('sku'),columns:str=Query('tienda'),limit:int=Query(30,ge=1,le=100)):
    return service.heatmap(metric,filters,rows,columns,limit)

@router.get('/product/{sku}')
def product_detail(sku:str): return service.product_detail(sku)

@router.get('/store/{store}')
def store_detail(store:str): return service.store_detail(store)

@router.post('/alerts')
def alerts(filters:dict=Body(default={})): return service.alerts(filters)

@router.get('/forecast-versions')
def forecast_versions(limit:int=Query(20,ge=1,le=200)): return service.forecast_versions(limit)

@router.get('/forecast-comparison')
def forecast_comparison(current_version:str|None=None,previous_version:str|None=None):
    return service.forecast_comparison(current_version,previous_version)

@router.get('/purchases')
def purchases(): return service.purchases_analytics()

@router.get('/maquila')
def maquila(): return service.maquila_analytics()

@router.get('/views')
def list_views(payload:dict=Depends(require_authenticated)):
    return {'items':views.list(str(payload.get('sub') or ''))}

@router.post('/views')
def create_view(body:ViewPayload,payload:dict=Depends(require_authenticated)):
    try:
        return views.create(str(payload.get('sub') or ''),body.nombre,body.descripcion,body.configuracion)
    except ValueError as error:
        raise HTTPException(422,str(error))

@router.put('/views/{view_id}')
def update_view(view_id:str,body:ViewPayload,payload:dict=Depends(require_authenticated)):
    try:
        view_id=validate_view_id(view_id)
        if not views.update(str(payload.get('sub') or ''),view_id,body.nombre,body.descripcion,
                            body.configuracion,body.es_predeterminada):
            raise HTTPException(404,'Vista no encontrada')
        return {'ok':True}
    except ValueError as error:
        raise HTTPException(422,str(error))

@router.delete('/views/{view_id}')
def delete_view(view_id:str,payload:dict=Depends(require_authenticated)):
    try:
        view_id=validate_view_id(view_id)
        if not views.delete(str(payload.get('sub') or ''),view_id):
            raise HTTPException(404,'Vista no encontrada')
    except ValueError as error:
        raise HTTPException(422,str(error))
    return {'ok':True}
