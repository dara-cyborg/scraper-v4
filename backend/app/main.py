import asyncio
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from .api.v1.admin import router as admin_router
from .api.v1.capture import router
from .api.v1.dashboard import router as dashboard_router
from .api.v1.jobs import router as jobs_router
from .config import load_settings, resolve_token
from .core.clock import SystemClock
from .core.event_bus import EventBus
from .core.identity import IdentityError
from .core.intent import QueueError
from .core.scheduler import Scheduler, run
from .core.streams import CaptureError
from .db import Database
from .printing.worker import PrintWorker
from .security import Boundary, failure
from .security import router as security_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    app.state.settings = settings
    app.state.token = await run_in_threadpool(resolve_token, settings)
    app.state.clock = SystemClock()
    app.state.dashboard_session = secrets.token_urlsafe(32)
    app.state.bus = EventBus(app.state.clock)
    app.state.db = Database(settings.data_dir, app.state.bus)
    try:
        await app.state.db.open()
        await app.state.db.write(lambda conn: Scheduler(conn, app.state.clock).recover())
        async with asyncio.TaskGroup() as tasks:
            task = tasks.create_task(run(app.state.db, app.state.clock))
            worker = PrintWorker(app.state.db, app.state.clock)
            printing = tasks.create_task(worker.run())
            try:
                yield
            finally:
                task.cancel()
                printing.cancel()
    finally:
        await app.state.db.close()


app = FastAPI(
    title="Comment Hub", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
)


app.add_middleware(Boundary)
app.include_router(security_router)
app.include_router(admin_router)
app.include_router(router)
app.include_router(jobs_router)
app.include_router(dashboard_router)
app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[2] / "web", html=True))


@app.exception_handler(CaptureError)
@app.exception_handler(QueueError)
async def operation_error(request: Request, exc: CaptureError | QueueError):
    return failure(exc.status, exc.code, "Request rejected")


@app.exception_handler(IdentityError)
async def identity_error(request: Request, exc: IdentityError):
    return failure(409, str(exc), "Comment identity conflict")


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
    return failure(exc.status_code, code, "Request failed", exc.headers)


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, exc: RequestValidationError):
    return failure(422, "VALIDATION_ERROR", "Invalid request")


@app.exception_handler(Exception)
async def unexpected(request: Request, exc: Exception):
    return failure(500, "INTERNAL_ERROR", "Internal server error")


if __name__ == "__main__":
    config = load_settings()
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        workers=1,
        access_log=False,
        log_level=config.log_level.lower(),
    )
