from contextlib import asynccontextmanager
import logging
import os
import cv2
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from . import access, admin, enrollment  # noqa: F401
from .vision import MIN_FACE_SIZE, Vision
from .storage import ROOT, Store, data_directory, now_ms


def create_app(folder=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.store = Store(folder or data_directory())
        app.state.started_at = now_ms()
        with app.state.store.transaction() as db:
            db.execute("UPDATE devices SET manual_until=NULL, empty_since=NULL")
            db.execute("UPDATE served SET absent_since=NULL WHERE absent_since IS NOT NULL")
        app.state.feedback = {}
        app.state.continuity = {}
        if os.getenv("SMARTDOOR_DEBUG") == "1":
            for name in ("smartdoor.vision", "smartdoor.access"):
                logging.getLogger(name).setLevel(logging.DEBUG)
            logging.basicConfig()
        app.state.preview = {}
        app.state.vision = Vision(app.state.store.folder / "models")
        app.state.vision.activation_px = max(MIN_FACE_SIZE, int(os.getenv("SMARTDOOR_ZONE_PX", MIN_FACE_SIZE)))
        if (app.state.store.folder / "models").is_dir():
            try:
                app.state.vision.load()
            except (OSError, ValueError, cv2.error):
                logging.warning("Smart Door: models unavailable, retrying on capture")
        try:
            yield
        finally:
            app.state.store.engine.dispose()

    app = FastAPI(title="Smart Door IoT", lifespan=lifespan)
    app.include_router(admin.router)
    app.include_router(access.router)
    assets = ROOT / "smartdoor" / "web"
    app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(assets / "index.html", headers={"Cache-Control": "no-store"})

    return app


app = create_app()
