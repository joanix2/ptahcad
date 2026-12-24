"""HTTP API of PtahCAD Studio.

Every route takes the program text and returns JSON; the server keeps no
document state, so the browser's text is the only source of truth.
"""

from __future__ import annotations

import base64
import binascii
import os
import sys
from functools import lru_cache, partial
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from studio_api import auth, electronics
from studio_api.agent import tools as agent_tools
from studio_api.services import blocks as blk
from studio_api.services import generative as gen
from studio_api.services import library as lib
from studio_api.services import printer as prn
from studio_api.services import program as prog
from studio_api.services import scan
from studio_api.services import sketch as sk


class Source(BaseModel):
    source: str


class FabricationRequest(BaseModel):
    source: str
    machine: str | None = None  # one machine of the Usinage tab, or every file
    path: str | None = None  # one file, as /api/fabrication lists it


class PrinterRef(BaseModel):
    url: str
    api_key: str | None = None

    def printer(self) -> prn.Printer:
        return prn.Printer(self.url, self.api_key or None)


class PrintPart(PrinterRef):
    source: str
    path: str  # a 3D printing file of /api/fabrication (STL or 3MF)
    start: bool = False  # start printing once sent; otherwise only send the G-code


class PrintGcode(PrinterRef):
    name: str
    gcode_base64: str
    start: bool = False


class PrinterAction(PrinterRef):
    action: str


class BoxImport(BaseModel):
    params: dict[str, Any]
    name: str = "coffret"


class SceneRequest(BaseModel):
    source: str
    pose: dict[str, str] = {}
    part: str | None = None


class PreviewRequest(BaseModel):
    source: str
    part: str
    start: int
    end: int


class GenerateRequest(BaseModel):
    source: str
    name: str
    verify: bool = False  # check the final design with CalculiX (ADR-023)


class ScanOptions(BaseModel):
    upload: str
    options: dict[str, Any] = {}


class ScanSave(BaseModel):
    upload: str
    options: dict[str, Any] = {}
    meta: dict[str, Any]


class LibraryInsert(BaseModel):
    source: str
    id: str


class SimRequest(BaseModel):
    source: str
    assembly: str | None = None


class CircuitRequest(BaseModel):
    source: str
    board: str | None = None


class PlaceRequest(BaseModel):
    source: str
    board: str | None = None
    clearance_mm: float = 0.25
    heat: float = Field(1.0, ge=0, le=1)  # 1 forgets the present positions, 0.1 improves them
    effort: float = Field(1.0, ge=0, le=4)  # times the usual search, 0 moves nothing


class SpanEdit(BaseModel):
    source: str
    start: int
    end: int
    text: str


class SpanDelete(BaseModel):
    source: str
    start: int
    end: int


class Insert(BaseModel):
    source: str
    snippet: str
    container_end: int | None = None


class SketchRef(BaseModel):
    source: str
    name: str


class SketchApply(BaseModel):
    source: str
    model: sk.SketchModel


class Login(BaseModel):
    name: str
    password: str


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    source: str
    messages: list[ChatMessage]


def _with_blocks(source: str) -> dict[str, Any]:
    return {"source": source, "blocks": blk.project(source), "check": prog.check(source)}


@lru_cache(maxsize=1)
def _graph() -> Any:
    from studio_api.agent.graph import build_graph

    return build_graph()


# Routes open without a token: the studio asks them before anyone has signed in.
PUBLIC_ROUTES = frozenset({"/api/health", "/api/auth/login"})
# Routes for the admin account only (none for now).
ADMIN_PREFIXES: tuple[str, ...] = ()


def create_app(
    agent_graph: Any | None = None, auth_settings: auth.Settings | None = None
) -> FastAPI:
    authn = auth.Authenticator(auth_settings or auth.Settings.from_env())
    authn.bootstrap_admin()
    # With sign-in on, the generated API pages are not served: they list every route.
    open_docs = not authn.enabled
    app = FastAPI(
        title="PtahCAD Studio API",
        version="0.1.0",
        docs_url="/docs" if open_docs else None,
        redoc_url="/redoc" if open_docs else None,
        openapi_url="/openapi.json" if open_docs else None,
    )
    app.state.auth = authn

    @app.middleware("http")
    async def require_token(request: Request, call_next: Any) -> Any:
        path = request.url.path
        if (
            not authn.enabled
            or request.method == "OPTIONS"
            or not path.startswith("/api/")
            or path in PUBLIC_ROUTES
        ):
            return await call_next(request)
        token = auth.bearer(request.headers.get("authorization"))
        try:
            if token is None:
                raise auth.AuthError("connexion requise")
            user = authn.verify(token)
        except auth.AuthError as exc:
            return JSONResponse(
                {"detail": str(exc)}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )
        if path.startswith(ADMIN_PREFIXES) and user.role != "admin":
            return JSONResponse({"detail": "réservé au compte admin"}, status_code=403)
        request.state.user = user
        return await call_next(request)

    # Added last so that it wraps the token check: a refused call still carries CORS headers.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.environ.get("PTAHCAD_CORS", "*").split(","),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "agent": bool(agent_graph) or "ANTHROPIC_API_KEY" in os.environ,
            # The commit the image was built from: the deploy checks it went live.
            "version": os.environ.get("PTAHCAD_VERSION", "dev"),
            "auth": authn.enabled,
        }

    # ---- sign-in (accounts are added by hand: ptahcad-studio-users) -------------------

    @app.post("/api/auth/login")
    async def login(req: Login, request: Request) -> dict[str, Any]:
        if not authn.enabled:
            raise HTTPException(404, "La connexion est désactivée sur ce serveur.")
        client = request.client.host if request.client else ""
        try:
            return await run_in_threadpool(authn.login, req.name, req.password, client)
        except PermissionError as exc:
            raise HTTPException(
                429,
                f"Trop d'essais : réessayez dans {exc.args[0]} s.",
                headers={"Retry-After": str(exc.args[0])},
            ) from None
        except auth.AuthError as exc:
            raise HTTPException(401, str(exc)) from None

    @app.get("/api/auth/me")
    def me(request: Request) -> dict[str, Any]:
        user = getattr(request.state, "user", None)
        return {"auth": authn.enabled, "user": user.public() if user else None}

    @app.get("/api/examples")
    def examples() -> list[dict[str, str]]:
        return [
            {"name": p.stem, "source": p.read_text(encoding="utf-8")}
            for p in sorted(agent_tools.EXAMPLES.glob("*.ptah"))
        ]

    @app.post("/api/laser/import-box")
    def import_box(req: BoxImport) -> dict[str, Any]:
        """The browser box generator's parametres.json, as a .ptah program."""
        from ptahcad.laser.importer import box_program

        return {"source": box_program(req.params, req.name)}

    @app.post("/api/check")
    def check(req: Source) -> dict[str, Any]:
        return prog.check(req.source)

    @app.post("/api/solve")
    def solve(req: Source) -> dict[str, Any]:
        return prog.solve(req.source)

    @app.post("/api/scene")
    async def scene(req: SceneRequest) -> dict[str, Any]:
        return await run_in_threadpool(prog.scene, req.source, req.pose, req.part)

    @app.post("/api/preview")
    async def preview(req: PreviewRequest) -> dict[str, Any]:
        try:
            return await run_in_threadpool(prog.preview, req.source, req.part, req.start, req.end)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/simulate")
    async def simulate(req: SimRequest) -> dict[str, Any]:
        return await run_in_threadpool(prog.simulate, req.source, req.assembly)

    @app.post("/api/circuit")
    async def circuit(req: CircuitRequest) -> dict[str, Any]:
        return await run_in_threadpool(prog.circuit, req.source, req.board)

    @app.post("/api/place")
    async def place(req: PlaceRequest) -> dict[str, Any]:
        how = partial(prog.place, clearance_mm=req.clearance_mm, heat=req.heat, effort=req.effort)
        return await run_in_threadpool(how, req.source, req.board)

    app.include_router(electronics.router)

    @app.get("/api/library")
    def library() -> list[dict[str, Any]]:
        return lib.items()

    @app.post("/api/library/insert")
    def library_insert(req: LibraryInsert) -> dict[str, Any]:
        try:
            return lib.insert(req.source, req.id)
        except KeyError:
            raise HTTPException(404, f"no library object '{req.id}'") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    # ---- 3D scans (ADR-030) ----------------------------------------------------------

    @app.post("/api/scan/upload")
    async def scan_upload(request: Request, name: str) -> dict[str, Any]:
        """Raw file bytes in the body, the file name in the query string."""
        data = await request.body()
        try:
            upload = scan.receive(name, data)
            return await run_in_threadpool(scan.preview, upload, scan.Options())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/scan/inbox")
    def scan_inbox() -> dict[str, Any]:
        return scan.inbox()

    @app.post("/api/scan/inbox/{name}")
    async def scan_from_inbox(name: str) -> dict[str, Any]:
        try:
            upload = scan.receive_from_inbox(name)
            return await run_in_threadpool(scan.preview, upload, scan.Options())
        except KeyError:
            raise HTTPException(404, f"« {name} » n'est pas dans le dossier du scanner") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/scan/prepare")
    async def scan_prepare(req: ScanOptions) -> dict[str, Any]:
        try:
            return await run_in_threadpool(
                scan.preview, req.upload, scan.Options.from_json(req.options)
            )
        except KeyError:
            raise HTTPException(404, "scan inconnu : importez-le à nouveau") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/scan/save")
    async def scan_save(req: ScanSave) -> dict[str, Any]:
        try:
            return await run_in_threadpool(
                scan.save, req.upload, scan.Options.from_json(req.options), req.meta
            )
        except KeyError:
            raise HTTPException(404, "scan inconnu : importez-le à nouveau") from None
        except FileExistsError as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/generate/regions")
    async def generate_regions(req: GenerateRequest) -> dict[str, Any]:
        return await run_in_threadpool(gen.regions, req.source, req.name)

    @app.get("/api/generate/capabilities")
    def generate_capabilities() -> dict[str, Any]:
        return gen.capabilities()

    @app.post("/api/generate/start")
    def generate_start(req: GenerateRequest) -> dict[str, str]:
        return {"job": gen.start(req.source, req.name, verify=req.verify)}

    @app.get("/api/generate/{job}")
    def generate_status(job: str) -> dict[str, Any]:
        try:
            return gen.status(job)
        except KeyError:
            raise HTTPException(404, f"no generative run '{job}'") from None

    @app.post("/api/generate/{job}/cancel")
    def generate_cancel(job: str) -> dict[str, bool]:
        try:
            gen.cancel(job)
        except KeyError:
            raise HTTPException(404, f"no generative run '{job}'") from None
        return {"ok": True}

    @app.get("/api/generate/{job}/stl")
    def generate_stl(job: str) -> Response:
        try:
            filename, data = gen.stl(job)
        except KeyError:
            raise HTTPException(404, f"no finished run '{job}'") from None
        return Response(
            data,
            media_type="model/stl",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/pose")
    def pose(req: SceneRequest) -> dict[str, Any]:
        return prog.pose(req.source, req.pose)

    @app.post("/api/export")
    async def export(req: FabricationRequest) -> Response:
        data, status = await run_in_threadpool(prog.fabrication_zip, req.source, req.machine)
        if data is None:
            raise HTTPException(422, detail=status)
        name = f"ptahcad-{req.machine}" if req.machine else "ptahcad-fabrication"
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}.zip"'},
        )

    @app.post("/api/fabrication")
    async def fabrication(req: Source) -> dict[str, Any]:
        return await run_in_threadpool(prog.fabrication, req.source)

    @app.post("/api/fabrication/file")
    async def fabrication_file(req: FabricationRequest) -> Response:
        data, status = await run_in_threadpool(prog.fabrication_file, req.source, req.path or "")
        if data is None:
            raise HTTPException(404 if "missing" in status else 422, detail=status)
        name = (req.path or "fichier").rsplit("/", 1)[-1]
        return Response(
            data,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    # ---- Klipper printers (Moonraker) -------------------------------------
    def _printer_call(fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except prn.PrinterError as e:
            raise HTTPException(502, detail=str(e)) from e

    @app.get("/api/printer/config")
    def printer_config() -> dict[str, Any]:
        return {"default_url": prn.default_url(), "slicer": prn.slicer_info()}

    @app.post("/api/printer/status")
    async def printer_status(req: PrinterRef) -> dict[str, Any]:
        return await run_in_threadpool(_printer_call, prn.status, req.printer())

    @app.post("/api/printer/files")
    async def printer_files(req: PrinterRef) -> list[dict[str, Any]]:
        return await run_in_threadpool(_printer_call, prn.files, req.printer())

    @app.post("/api/printer/print")
    async def printer_print(req: PrintPart) -> dict[str, Any]:
        """Slice one printed part of the program and send it to the printer."""
        if not req.path.startswith("impression-3d/") or not req.path.endswith((".stl", ".3mf")):
            raise HTTPException(422, detail="Seules les pièces à imprimer (STL, 3MF) s'envoient.")
        data, status = await run_in_threadpool(prog.fabrication_file, req.source, req.path)
        if data is None:
            raise HTTPException(404 if "missing" in status else 422, detail=status)
        name = req.path.rsplit("/", 1)[-1]
        gcode = await run_in_threadpool(_printer_call, prn.slice_model, data, name)
        return await run_in_threadpool(
            _printer_call, prn.upload, req.printer(), name, gcode, start=req.start
        )

    @app.post("/api/printer/gcode")
    async def printer_gcode(req: PrintGcode) -> dict[str, Any]:
        """Send a G-code file sliced elsewhere."""
        try:
            gcode = base64.b64decode(req.gcode_base64, validate=True)
        except binascii.Error as e:
            raise HTTPException(422, detail="G-code mal encodé.") from e
        return await run_in_threadpool(
            _printer_call, prn.upload, req.printer(), req.name, gcode, start=req.start
        )

    @app.post("/api/printer/control")
    async def printer_control(req: PrinterAction) -> dict[str, Any]:
        return await run_in_threadpool(_printer_call, prn.control, req.printer(), req.action)

    @app.post("/api/blocks")
    def blocks(req: Source) -> dict[str, Any]:
        return blk.project(req.source)

    @app.get("/api/blocks/templates")
    def templates() -> list[dict[str, str]]:
        return blk.TEMPLATES

    @app.post("/api/blocks/edit")
    def edit(req: SpanEdit) -> dict[str, Any]:
        try:
            return _with_blocks(blk.replace_span(req.source, req.start, req.end, req.text))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/blocks/delete")
    def delete(req: SpanDelete) -> dict[str, Any]:
        try:
            return _with_blocks(blk.delete_span(req.source, req.start, req.end))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/blocks/insert")
    def insert(req: Insert) -> dict[str, Any]:
        try:
            return _with_blocks(blk.insert_into(req.source, req.container_end, req.snippet))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/sketch/extract")
    def sketch_extract(req: SketchRef) -> dict[str, Any]:
        try:
            return sk.extract(req.source, req.name)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/api/sketch/apply")
    def sketch_apply(req: SketchApply) -> dict[str, Any]:
        try:
            return sk.apply(req.source, req.model)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/agent/chat")
    async def chat(req: ChatRequest) -> dict[str, Any]:
        from studio_api.agent.graph import run

        if agent_graph is None and "ANTHROPIC_API_KEY" not in os.environ:
            raise HTTPException(
                503, "Agent indisponible : définissez ANTHROPIC_API_KEY côté serveur."
            )
        graph = agent_graph or _graph()
        history = [m.model_dump() for m in req.messages]
        return await run_in_threadpool(run, graph, history, req.source)

    static = os.environ.get("PTAHCAD_STATIC_DIR")
    if static and Path(static).is_dir():
        app.mount("/", StaticFiles(directory=static, html=True), name="frontend")
    return app


app = create_app()


LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def run() -> None:
    import uvicorn

    host = os.environ.get("PTAHCAD_HOST", "127.0.0.1")
    settings = auth.Settings.from_env()
    if not settings.enabled and host not in LOOPBACK:
        raise SystemExit(
            f"Refusé : PTAHCAD_AUTH=off ne se combine pas avec PTAHCAD_HOST={host}. "
            "Sans connexion, le studio n'écoute que cet ordinateur."
        )
    if settings.enabled and not auth.UserStore(settings.users_file).all():
        print(
            f"Aucun compte dans {settings.users_file} : "
            "ajoutez-en un avec « ptahcad-studio-users add <nom> --role admin ».",
            file=sys.stderr,
        )
    uvicorn.run(
        "studio_api.main:app",
        host=host,
        port=int(os.environ.get("PTAHCAD_PORT", "8000")),
    )
