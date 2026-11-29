from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import config, models  # noqa: F401
from app.auth import LoginRequired, ensure_admin
from app.db import Base, SessionLocal, engine, upgrade_schema
from app.default_materials import ensure_default_materials
from app.routes import core, masters, materials, monitor as monitor_page, packing, upload
from app.services import live, monitor


@asynccontextmanager
async def lifespan(_: FastAPI):
    monitor.install()
    Base.metadata.create_all(engine)
    upgrade_schema()
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with SessionLocal() as db:
        ensure_admin(db)
        if config.DEFAULT_MATERIALS:
            ensure_default_materials(db)
    yield


app = FastAPI(title="包裝庫存系統", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, max_age=14 * 24 * 3600, same_site="lax")
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, _exc):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "請先登入"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/live")
def live_version(request: Request):
    """頁面每幾秒問一次；只看登入狀態、不查資料庫，也不算使用者「有在操作」。"""
    if not request.session.get("uid"):
        return JSONResponse({"detail": "請先登入"}, status_code=401)
    return {"v": live.version()}


for r in (core, materials, masters, packing, upload, monitor_page):
    app.include_router(r.router)
