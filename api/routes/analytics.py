from fastapi import APIRouter, Body, Query
from fastapi.responses import StreamingResponse
from api.db import engine
from api.services.analytics_service import AnalyticsService

router = APIRouter()
service = AnalyticsService(engine)

@router.get('/metadata')
def metadata(): return service.metadata()

@router.post('/overview')
def overview(filters: dict = Body(default={})): return service.overview(filters)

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
