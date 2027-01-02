from contextlib import asynccontextmanager
import logging
from collections import Counter
from threading import Lock
import os
import cv2
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from . import access, admin, browser_enrollment, enrollment  # noqa: F401
from .liveness import Liveness
from .vision import MIN_FACE_SIZE, Vision
from .storage import ROOT, Store, data_directory, now_ms


class _DisconnectFilter(logging.Filter):
    """Routine client disconnects must not flood the log with tracebacks."""

    def filter(self, record):
        exc = record.exc_info[1] if record.exc_info else None
        return not isinstance(exc, (ConnectionResetError, BrokenPipeError))


def create_app(folder=None):
    @asynccontextmanager
    async def lifespan(app):
        for name in ("asyncio", "uvicorn.error"):
            logger = logging.getLogger(name)
            if not any(isinstance(f, _DisconnectFilter) for f in logger.filters):
                logger.addFilter(_DisconnectFilter())
        app.state.store = Store(folder or data_directory())
        app.state.started_at = now_ms()
        with app.state.store.transaction() as db:
            db.execute("UPDATE devices SET manual_until=NULL, empty_since=NULL")
            # Auto-calibration: restore stale calibrations that pass the
            # safety checks so recognition works immediately after restart,
            # with no button or terminal step in the normal flow.
            recovered = enrollment.auto_recover_calibration(db)
            if recovered:
                logging.warning("Smart Door auto-calibration recovered: %s", recovered)
        # The shared OpenCV networks already serialize inference. ACK/admin never take this lock.
        app.state.verify_lock = Lock()
        app.state.door_waiting = 0
        app.state.gallery = {}
        app.state.enrollment_epoch = {}
        app.state.feedback = {}
        app.state.continuity = {}
        app.state.visits = {}
        app.state.history_cache = {}
        app.state.history_cache_lock = Lock()
        app.state.login_failures = {}
        app.state.login_failures_lock = Lock()
        if os.getenv("SMARTDOOR_DEBUG") == "1":
            for name in ("smartdoor.vision", "smartdoor.access"):
                logging.getLogger(name).setLevel(logging.DEBUG)
            logging.basicConfig()
        app.state.transport = Counter()
        app.state.preview = {}
        app.state.liveness = Liveness(app.state.store.folder / "models")
        logging.warning("Smart Door liveness mode=%s threshold=%.2f (enforce = blocks spoof/uncertain/unavailable; observe = log only)",
                        app.state.liveness.mode, app.state.liveness.threshold)
        app.state.vision = Vision(app.state.store.folder / "models", liveness=app.state.liveness)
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

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # Pydantic can echo rejected inputs, including passwords.
        return JSONResponse({"detail": "Dữ liệu không hợp lệ. Kiểm tra lại các trường."}, status_code=422)

    app.add_middleware(access.RequestTiming)
    app.include_router(admin.router)
    app.include_router(access.router)
    assets = ROOT / "smartdoor" / "web"
    app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(assets / "index.html", headers={"Cache-Control": "no-store", "Permissions-Policy": "camera=(self)"})

    return app


app = create_app()
