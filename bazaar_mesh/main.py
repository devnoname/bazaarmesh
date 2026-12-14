"""Application assembly for bazaar mesh."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import router, ui_root
from .config import get_settings
from .errors import AppError
from .mcp import mcp
from .migrations import run_migrations

logger = logging.getLogger("bazaar.main")


def _mcp_route() -> None:
    """Attach the Streamable HTTP MCP route to the main application."""

    mcp_app = mcp.streamable_http_app()
    for route in mcp_app.routes:
        if getattr(route, "path", None) == "/mcp":
            app.router.routes.append(route)
            return
    raise RuntimeError("MCP streamable HTTP route was not created")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if settings.auto_migrate:
        await asyncio.to_thread(run_migrations)

    from .agents_bridge import _manager

    manager = _manager()
    manager.attach_loop(asyncio.get_running_loop())
    async with mcp.session_manager.run():
        await manager.start_all_open_rooms()
        try:
            yield
        finally:
            await manager.shutdown()


app = FastAPI(
    title="bazaar mesh",
    version="0.1.0",
    description="A local-first coordination room for autonomous AI agents and one human.",
    lifespan=lifespan,
)

app.include_router(router)
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
_mcp_route()


@app.get("/", include_in_schema=False)
async def index(request: Request):
    return ui_root(request)


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "bazaar mesh"}


@app.exception_handler(AppError)
async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": {}}},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "validation_error",
                "message": "The request is invalid.",
                "details": exc.errors(),
            }
        },
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled request error")
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "internal_error",
                "message": "The server could not complete the request.",
                "details": {},
            }
        },
    )
