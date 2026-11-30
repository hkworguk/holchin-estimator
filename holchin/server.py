"""Web server: a FastAPI app exposing the estimation model, and serving the web UI.

Run with ``python -m holchin [project.yaml]`` (uvicorn). The JSON API is under ``/api``; the
single-page UI and user guide are static files from ``holchin/static``. FastAPI's API docs pages and
OpenAPI schema are switched off, so nothing is ever loaded from the internet.

Errors are returned as ``{"error": "<Type>: <message>"}`` with status 400 (bad input: invalid YAML,
missing file, bad values) or 500 (unexpected), which is what the browser code expects.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, helpcontent, model, yamlio

STATIC = Path(__file__).parent / "static"
log = logging.getLogger("holchin")

YAML_HEADER = ("Holchin software estimation model\n"
               "tree: groups (type: group, children) and components (type: component, attributes).\n"
               "Three-point values are {low, likely, high}. 'settings' overrides model defaults.")


# --------------------------------------------------------------------------- YAML <-> project

def to_yaml(project: dict) -> str:
    project = model.normalise_project(json.loads(json.dumps(project)))
    ordered = {"project": project.get("project", {}), "settings": project.get("settings", {}),
               "tree": project.get("tree", [])}
    for k, v in project.items():
        if k not in ordered:
            ordered[k] = v
    return yamlio.dump(ordered, header=YAML_HEADER)


def from_yaml(text: str) -> dict:
    return model.normalise_project(yamlio.load(text) or {})


# --------------------------------------------------------------------------- app state

class ProjectState:
    """The project file the server was started with (or last opened / saved)."""

    def __init__(self, path: str | None):
        self.path = Path(path).resolve() if path else None
        self.lock = threading.Lock()
        if self.path and self.path.exists():
            self.project = from_yaml(self.path.read_text(encoding="utf-8"))
        else:
            self.project = model.new_project(self.path.stem if self.path else "New estimate")


class JSON(JSONResponse):
    """JSON without FastAPI's per-value encoding pass (results can be large) and with str() for
    anything unusual, matching the previous server. NaN/inf are rejected, as before."""

    def render(self, content) -> bytes:
        return json.dumps(content, allow_nan=False, default=str, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")


class NoCacheStatic(StaticFiles):
    """Static files that the browser always re-fetches, so edits to the UI show on reload."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response


def _error(status: int, exc: Exception) -> JSON:
    return JSON({"error": f"{type(exc).__name__}: {exc}"}, status_code=status,
                headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------- the app

def create_app(path: str | None = None) -> FastAPI:
    """Build the FastAPI app for a project file (created on first save if it doesn't exist)."""
    state = ProjectState(path)
    app = FastAPI(title="Holchin Estimator API", version=__version__, default_response_class=JSON,
                  docs_url=None, redoc_url=None, openapi_url=None)  # no API docs pages or schema
    app.state.project = state

    @app.middleware("http")
    async def no_store(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    # bad input -> 400, anything else -> 500 (logged); always {"error": ...}
    for exc_type in (yamlio.YAMLError, ValueError, KeyError, OSError):
        app.add_exception_handler(exc_type, lambda _request, exc: _error(400, exc))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException):  # e.g. 404 for a missing static file
        return JSON({"error": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def bad_request_body(_request: Request, exc: RequestValidationError):
        problems = "; ".join(f"{'.'.join(str(p) for p in e.get('loc', []))}: {e.get('msg')}" for e in exc.errors())
        return JSON({"error": f"Invalid request: {problems}"}, status_code=400)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        log.exception("unexpected error on %s %s", request.method, request.url.path)
        return _error(500, exc)

    # -- project file
    @app.get("/api/project", summary="The open project and its file path")
    def get_project():
        with state.lock:
            return {"project": state.project, "file": str(state.path) if state.path else None}

    @app.get("/api/new", summary="A new, empty project")
    def new_project():
        return {"project": model.new_project()}

    @app.post("/api/open", summary="Open a project file on the server machine")
    def open_project(req: dict = Body(..., examples=[{"path": "examples/sample.yaml"}])):
        target = Path(os.path.expanduser(req["path"])).resolve()
        proj = from_yaml(target.read_text(encoding="utf-8"))
        with state.lock:
            state.project, state.path = proj, target
        return {"project": proj, "file": str(target)}

    @app.post("/api/save", summary="Save the project as YAML (to 'path', or the current file)")
    def save_project(req: dict = Body(...)):
        proj = req["project"]
        target = req.get("path") or (str(state.path) if state.path else None)
        if not target:
            return JSON({"error": "No file path. Enter a path in 'Save as'."}, status_code=400)
        target = Path(os.path.expanduser(target)).resolve()
        if target.suffix.lower() not in (".yaml", ".yml"):
            target = target.with_suffix(".yaml")
        text = to_yaml(proj)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(target)  # atomic: a crash mid-save never leaves a half-written file
        with state.lock:
            state.project, state.path = from_yaml(text), target
        return {"ok": True, "file": str(target)}

    @app.post("/api/parse", summary="Parse YAML text (request body) into a project")
    async def parse_yaml(request: Request):
        text = (await request.body()).decode("utf-8")
        return {"project": from_yaml(text)}

    @app.post("/api/dump", summary="Serialise a project to YAML text", response_class=PlainTextResponse)
    def dump_yaml(project: dict = Body(...)):
        return Response(to_yaml(project), media_type="text/yaml; charset=utf-8")

    # -- model
    @app.get("/api/defaults", summary="Built-in default settings")
    def defaults():
        return {"settings": model.DEFAULT_SETTINGS, "size_bases": model.SIZE_BASES}

    @app.post("/api/schema", summary="Parameter schema, merged settings, defaults and UI tooltips")
    def schema(project: dict = Body(...)):
        s = model.merged_settings(project.get("settings"))
        return {"parameters": model.parameter_schema(s), "settings": s,
                "defaults": model.default_attributes(s),
                "help": helpcontent.help_payload(s, ("ui",))["ui"]}

    @app.post("/api/estimate", summary="Estimate every node in the project tree (Monte Carlo)")
    def estimate(project: dict = Body(...)):
        return model.estimate(project)

    # -- help
    @app.get("/api/help", summary="User guide and tooltips for the open project's saved settings")
    def help_for_open_project():
        with state.lock:
            s = model.merged_settings(state.project.get("settings"))
        return helpcontent.help_payload(s)

    @app.post("/api/help", summary="User guide and tooltips for the given settings")
    def help_for_settings(project: dict = Body(...)):
        return helpcontent.help_payload(model.merged_settings(project.get("settings")))

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
    def unknown(rest: str):  # noqa: ARG001 - the path is only matched, not used
        return JSON({"error": "unknown endpoint"}, status_code=404)

    # the UI and the user guide (index.html at /); mounted last so /api routes win
    app.mount("/", NoCacheStatic(directory=STATIC, html=True), name="static")
    return app


# --------------------------------------------------------------------------- running

def serve(path=None, host="127.0.0.1", port=8765, open_browser=True):
    import uvicorn

    app = create_app(path)
    url = f"http://{host}:{port}/"
    print(f"Holchin estimator running at {url}")
    print(f"Project file: {app.state.project.path or '(unsaved - use Save as)'}")
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    level = "info" if os.environ.get("HOLCHIN_DEBUG") else "warning"
    uvicorn.run(app, host=host, port=port, log_level=level)
