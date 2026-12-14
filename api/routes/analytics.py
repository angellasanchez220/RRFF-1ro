from fastapi import APIRouter, Body, Query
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
