from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from ...core import admin
from ...schemas import Payload, SettingsUpdate

router = APIRouter(prefix="/api/v1")


@router.get("/settings")
async def preferences(request: Request):
    return await request.app.state.db.read(admin.preferences)


@router.put("/settings")
async def configure(request: Request, body: SettingsUpdate):
    state = request.app.state
    return await state.db.write(lambda c: admin.configure(c, state.clock.now(), body.settings))


@router.get("/alerts")
async def alerts(
    request: Request, limit: Annotated[int, Query(ge=1, le=200)] = 50, cursor: str | None = None
):
    return await request.app.state.db.read(lambda c: admin.alerts(c, limit, cursor))


@router.post("/alerts/{alert_id}/ack")
async def acknowledge(request: Request, alert_id: int, body: Payload):
    return await request.app.state.db.write(lambda c: admin.acknowledge(c, alert_id))


@router.post("/admin/purge")
async def purge(request: Request, body: Payload):
    state = request.app.state
    return await state.db.write(lambda c: admin.purge(c, state.clock.now()))


@router.get("/admin/diagnostics")
async def diagnostics(request: Request):
    return await request.app.state.db.read(admin.diagnostics)


@router.get("/admin/export")
async def export(request: Request):
    data = await request.app.state.db.read(admin.export)
    return Response(
        content="\ufeff" + data,
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="comments.csv"',
            "Cache-Control": "no-store",
        },
    )
