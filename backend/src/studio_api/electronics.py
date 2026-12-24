"""The routes of the electronics: make a board, and talk to one."""

from __future__ import annotations

import mimetypes
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from ptahcad.electronics import tools
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from studio_api.services import ordering, talking

router = APIRouter(prefix="/api/board")


class OrderRequest(BaseModel):
    source: str
    board: str | None = None


class TalkRequest(BaseModel):
    source: str = ""
    board: str | None = None
    port: str | None = None  # of the computer of the server: a real board


@router.get("/tools")
async def missing_tools() -> dict[str, Any]:
    """What this server lacks to make a board, and how to install it."""
    found = await run_in_threadpool(tools.missing_for_order)
    return {"missing": [t.to_json() for t in found]}


@router.post("/order")
def order_start(req: OrderRequest) -> dict[str, str]:
    return {"job": ordering.start(req.source, req.board)}


@router.get("/order/{job}")
def order_status(job: str) -> dict[str, Any]:
    try:
        return ordering.status(job)
    except KeyError:
        raise HTTPException(404, f"no order '{job}'") from None


@router.post("/order/{job}/stop")
def order_stop(job: str) -> dict[str, bool]:
    try:
        ordering.stop(job)
    except KeyError:
        raise HTTPException(404, f"no order '{job}'") from None
    return {"ok": True}


@router.get("/order/{job}/{board}/file/{kind}")
def order_file(job: str, board: str, kind: str) -> FileResponse:
    try:
        path = ordering.path(job, board, kind)
    except KeyError:
        raise HTTPException(404, f"no file '{kind}' for '{board}'") from None
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media, filename=path.name)


@router.get("/order/{job}/{board}/zip")
async def order_zip(job: str, board: str) -> Response:
    try:
        data = await run_in_threadpool(ordering.archive, job, board)
    except KeyError:
        raise HTTPException(404, f"no board '{board}'") from None
    named = {"Content-Disposition": f'attachment; filename="{board}.zip"'}
    return Response(data, media_type="application/zip", headers=named)


@router.get("/ports")
async def talk_ports() -> dict[str, list[str]]:
    return {"ports": await run_in_threadpool(talking.ports)}


@router.post("/talk")
async def talk_start(req: TalkRequest) -> dict[str, Any]:
    try:
        return await run_in_threadpool(talking.start, req.source, req.board, req.port)
    except talking.TalkError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/talk/{talk}")
async def talk_now(talk: str) -> dict[str, Any]:
    try:
        return await run_in_threadpool(talking.now, talk)
    except KeyError:
        raise HTTPException(404, "the board was left") from None
    except talking.TalkError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/talk/{talk}")
async def talk_act(talk: str, what: dict[str, Any]) -> dict[str, Any]:
    try:
        return await run_in_threadpool(talking.act, talk, what)
    except KeyError:
        raise HTTPException(404, "the board was left") from None
    except talking.TalkError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/talk/{talk}/stop")
async def talk_stop(talk: str) -> dict[str, bool]:
    await run_in_threadpool(talking.stop, talk)
    return {"ok": True}
