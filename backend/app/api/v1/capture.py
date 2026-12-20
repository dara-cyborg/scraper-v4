"""Extension capture endpoints. All checks and writes share one writer transaction."""

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import UUID4

from ...core.streams import Streams
from ...db import Database
from ...schemas import Attach, Batch, Capture, CommentUpdate, Heartbeat, Session, SnapshotRequest

router = APIRouter(prefix="/api/v1")


async def write[T](request: Request, operation: Callable[[Streams], T]) -> T:
    state = request.app.state
    db: Database = state.db
    return await db.write(lambda conn: operation(Streams(conn, state.clock)))


@router.post("/streams:attach")
async def attach(request: Request, body: Attach):
    return await write(request, lambda service: service.attach(body))


@router.post("/streams/{stream_id}/heartbeat")
async def heartbeat(request: Request, stream_id: UUID4, body: Heartbeat):
    return await write(request, lambda service: service.heartbeat(stream_id, body))


@router.post("/streams/{stream_id}/end")
async def end(request: Request, stream_id: UUID4, body: Session):
    return await write(request, lambda service: service.end(stream_id, body.session_id))


@router.post("/events/comments")
async def ingest(request: Request, body: Capture):
    status, row = await write(request, lambda service: service.ingest(body))
    return JSONResponse(row, status_code=status)


@router.post("/events/comments:batch")
async def batch(request: Request, body: Batch):
    return await write(request, lambda service: service.batch(body.events))


@router.post("/streams/{stream_id}/snapshot")
async def snapshot(request: Request, stream_id: UUID4, body: SnapshotRequest):
    return await write(request, lambda service: service.snapshot(stream_id, body))


@router.post("/events/comments:update")
async def update(request: Request, body: CommentUpdate):
    return await write(request, lambda service: service.update(body))
