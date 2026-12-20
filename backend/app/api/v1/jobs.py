from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import UUID4

from ...core import dm
from ...core.intent import QueueError
from ...core.job_state import JobState
from ...db import Database
from ...schemas import Ack, Checkpoint, DMClaim, Lease, Payload, Resolve, Trigger

router = APIRouter(prefix="/api/v1")


async def write[T](request: Request, operation: Callable[[JobState], T]) -> T:
    state = request.app.state
    db: Database = state.db
    return await db.write(lambda conn: operation(JobState(conn, state.clock)))


async def fake_enabled() -> bool:
    # TODO(B6): only overridden in the in-process test application.
    return False


@router.post("/comments/{comment_id}/trigger")
async def trigger(
    request: Request,
    comment_id: int,
    body: Trigger,
    enabled: Annotated[bool, Depends(fake_enabled)],
):
    return await write(request, lambda jobs: jobs.trigger(comment_id, body, fake_dm=enabled))


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(request: Request, job_id: UUID4, body: Payload):
    return await write(request, lambda jobs: jobs.cancel(job=str(job_id)))


@router.post("/actions/{action_id}/cancel")
async def cancel_action(request: Request, action_id: int, body: Payload):
    return await write(request, lambda jobs: jobs.cancel(action=action_id))


@router.post("/pause")
async def pause(request: Request, body: Payload):
    await write(request, JobState.pause)
    return {"schema_version": 1, "global_pause": True}


@router.post("/resume")
async def resume(request: Request, body: Payload):
    await write(request, JobState.resume)
    return {"schema_version": 1, "global_pause": False}


@router.post("/dm/claim")
async def claim(request: Request, body: DMClaim, enabled: Annotated[bool, Depends(fake_enabled)]):
    if not enabled:
        return Response(status_code=204)
    result = await write(request, lambda jobs: dm.claim(jobs, body))
    return result if result else Response(status_code=204)


@router.post("/actions/{action_id}/renew")
async def renew(request: Request, action_id: int, body: Lease):
    expiry = await write(request, lambda jobs: jobs.renew(action_id, str(body.lease_token)))
    return {"schema_version": 1, "lease_expires_at": expiry}


@router.post("/actions/{action_id}/release")
async def release(request: Request, action_id: int, body: Lease):
    await write(request, lambda jobs: dm.release(jobs, action_id, str(body.lease_token)))
    return {"schema_version": 1, "status": "PENDING"}


@router.post("/actions/{action_id}/checkpoint")
async def checkpoint(
    request: Request,
    action_id: int,
    body: Checkpoint,
    enabled: Annotated[bool, Depends(fake_enabled)],
):
    if not enabled:
        raise QueueError("SELECTOR_PROFILE_NOT_APPROVED")
    await write(request, lambda jobs: dm.checkpoint(jobs, action_id, body))
    return {"schema_version": 1, "stage": "about_to_send"}


@router.post("/actions/{action_id}/ack")
async def ack(request: Request, action_id: int, body: Ack):
    return await write(request, lambda jobs: dm.acknowledge(jobs, action_id, body))


@router.post("/actions/{action_id}/resolve")
async def resolve(request: Request, action_id: int, body: Resolve):
    sent = body.decision == "mark_sent"
    await write(
        request,
        lambda jobs: jobs.reconcile(
            action_id, "operator", sent=sent, code=None if sent else "OPERATOR_CONFIRMED_NOT_SENT"
        ),
    )
    return {"schema_version": 1, "status": "DONE" if sent else "FAILED"}


@router.post("/comments/{comment_id}/preflight")
async def preflight(request: Request, comment_id: int, body: Payload):
    from ...core.event_bus import preflight as request_check

    request_id = await write(request, lambda jobs: request_check(jobs.conn, comment_id))
    return {"schema_version": 1, "request_id": request_id}
