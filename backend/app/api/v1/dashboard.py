import json
from io import BytesIO
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import UUID4
from starlette.concurrency import run_in_threadpool

from ...core.dashboard import comment_page, overview
from ...core.intent import QueueError, render
from ...printing.adapters.html_preview import HtmlPreview
from ...printing.renderers.pillow_raqm import TicketRenderer
from ...printing.ticket import sample_sheet
from ...printing.worker import render_snapshot
from ...schemas import Payload, StreamLabel, TemplatePreview
from .jobs import fake_enabled

router = APIRouter(prefix="/api/v1")


@router.get("/comments")
async def comments(
    request: Request,
    stream_id: UUID4 | None = None,
    q: Annotated[str, Query(max_length=200)] = "",
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    return await request.app.state.db.write(
        lambda c: comment_page(
            c, stream=str(stream_id) if stream_id else None, q=q, cursor=cursor, limit=limit
        )
    )


@router.get("/comments/{comment_id}")
async def detail(request: Request, comment_id: int):
    return await request.app.state.db.write(lambda c: comment_page(c, comment=comment_id))


@router.get("/dashboard")
async def dashboard(request: Request, enabled: Annotated[bool, Depends(fake_enabled)]):
    state = request.app.state
    return await state.db.write(lambda c: overview(c, state.clock.now(), enabled))


@router.put("/streams/{stream_id}/label")
async def label(request: Request, stream_id: UUID4, body: StreamLabel):
    changed = await request.app.state.db.write(
        lambda c: (
            c.exec_driver_sql(
                "UPDATE streams SET label=? WHERE id=?", (body.label.strip(), str(stream_id))
            ).rowcount
        )
    )
    if not changed:
        raise QueueError("STREAM_NOT_FOUND", 404)
    return {"schema_version": 1}


@router.post("/settings/preview")
async def preview(body: TemplatePreview):
    return {"schema_version": 1, "preview": render(body.template, "Alex Chen", "Blue shirt", 42)}


@router.get("/actions/{action_id}/preview")
async def receipt_preview(request: Request, action_id: int):
    snapshot = await request.app.state.db.read(
        lambda c: c.exec_driver_sql(
            """
        SELECT payload_json FROM job_actions WHERE id=? AND action_type='print'
        AND status='DONE' AND json_extract(payload_json,'$.kind')='html'
    """,
            (action_id,),
        ).scalar_one_or_none()
    )
    if snapshot is None:
        raise QueueError("PREVIEW_NOT_FOUND", 404)

    def png():
        buffer = BytesIO()
        render_snapshot(json.loads(snapshot)).save(buffer, format="PNG")
        return buffer.getvalue()

    return Response(await run_in_threadpool(png), media_type="image/png")


@router.get("/printers")
async def printers():
    return {
        "schema_version": 1,
        "printers": [{"id": "html_preview", "name": "58 mm preview", "width_px": 384}],
    }


@router.post("/printers/html_preview/test")
def test_sheet(body: Payload, request: Request):
    raster = TicketRenderer().render(sample_sheet())
    if request.headers.get("accept") == "text/html":
        adapter = HtmlPreview()
        result = adapter.print_raster(raster)
        if not result.ok:
            raise QueueError("ADAPTER_ERROR", 500)
        return Response(adapter.html, media_type="text/html")
    buffer = BytesIO()
    raster.save(buffer, format="PNG")
    return Response(buffer.getvalue(), media_type="image/png")
