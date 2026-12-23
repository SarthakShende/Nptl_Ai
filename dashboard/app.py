from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .routes import router
from .services import DashboardService
from engine.safety import PathSafetyError


def create_app(config_path: str | None = None) -> FastAPI:
    base_dir = Path(__file__).resolve().parent.parent
    app = FastAPI(title="NPTEL AI Phase 1 Dashboard", version="1.0.0")

    @app.exception_handler(PathSafetyError)
    def _safety_error_handler(request: Request, exc: PathSafetyError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.state.service = DashboardService(config_path=config_path)

    # No CORS for external origins by default; local browser same-origin is enough.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:8000", "http://localhost:8000"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    static_dir = base_dir / "static"
    templates_dir = base_dir / "templates"

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    templates = Jinja2Templates(directory=str(templates_dir))
    app.state.templates = templates

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(request, "index.html")

    @app.get("/api/health")
    def health(request: Request):
        return {"ok": True, "service": "nptel-ai-dashboard"}

    app.include_router(router)
    return app
