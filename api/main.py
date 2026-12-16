"""
api/main.py — FastAPI Backend para RRFF Soft
============================================
Expone los datos de PostgreSQL al frontend React.
"""
import os
import sys
from pathlib import Path
from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware

# Añadir la raíz del proyecto al path para importar módulos src/
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api.routes import auth, sop, upload, maquila, maquila_ordenes, export, forecast, ordenes_compra, materiales_maquila, kardex, analytics, costeo
from api.routes.auth import require_authenticated

app = FastAPI(title="RRFF Soft API", version="2.1.0")

# CORS — permitir origenes locales y de produccion en Render
allowed_origins = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:5174",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
]
env_front = os.getenv("FRONTEND_URL")
if env_front:
    allowed_origins.append(env_front.strip())

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router,   prefix="/api/auth",   tags=["Auth"])
app.include_router(sop.router,    prefix="/api/sop",    tags=["S&OP"], dependencies=[Depends(require_authenticated)])
app.include_router(forecast.router, prefix="/api/sop", tags=["Forecast"], dependencies=[Depends(require_authenticated)])
app.include_router(upload.router, prefix="/api/upload", tags=["Upload"], dependencies=[Depends(require_authenticated)])
app.include_router(maquila.router, prefix="/api/maquila", tags=["Maquila"], dependencies=[Depends(require_authenticated)])
app.include_router(maquila_ordenes.router, prefix="/api/maquila/ordenes", tags=["Maquila Ordenes"], dependencies=[Depends(require_authenticated)])
app.include_router(materiales_maquila.router, prefix="/api/materiales-maquila", tags=["Materiales Maquila"], dependencies=[Depends(require_authenticated)])
app.include_router(ordenes_compra.router, prefix="/api/ordenes-compra", tags=["Ordenes de Compra"], dependencies=[Depends(require_authenticated)])
app.include_router(kardex.router, prefix="/api/kardex", tags=["Kardex"], dependencies=[Depends(require_authenticated)])
app.include_router(export.router, prefix="/api/export", tags=["Export"], dependencies=[Depends(require_authenticated)])
app.include_router(analytics.router, prefix="/api/analytics", tags=["Analytics"], dependencies=[Depends(require_authenticated)])
app.include_router(costeo.router, prefix="/api/costeo", tags=["Costeo"])




@app.on_event("startup")
def on_startup():
    """Ejecuta migraciones DDL en segundo plano para no bloquear el arranque ni causar 502 por timeout."""
    import threading
    from api.db import run_migrations
    threading.Thread(target=run_migrations, daemon=True, name="db-migrations").start()


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "2.1.0"}
