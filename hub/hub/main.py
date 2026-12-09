"""dustycam-hub application factory.

Phase 0: local disk only, no object store, no background threads. The device contract is the whole
surface. Phase 1 adds the Spaces uploader and Litestream; Phase 3 adds the tailnet-only owner UI.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from . import db, fwstore, store
from .routes import camera as camera_routes


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    data = Path(data_dir or os.environ.get("HUB_DATA", "./data"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init(data / "hub.db")
        app.state.data_dir = data
        app.state.spool = store.Spool(data / "spool")
        app.state.firmware_store = fwstore.LocalFirmwareStore(data / "firmware")
        yield
        db.close()

    app = FastAPI(
        title="dustycam-hub",
        lifespan=lifespan,
        docs_url=None,       # nothing decorative on a public, device-facing host
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(camera_routes.router)

    @app.get("/healthz")
    def healthz() -> PlainTextResponse:
        try:
            db.connect().execute("SELECT 1").fetchone()
        except Exception:
            return PlainTextResponse("db", status_code=503)
        return PlainTextResponse("ok")

    return app


app = create_app()
