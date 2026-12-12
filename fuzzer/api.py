"""FastAPI application: thin routes over the model, adapter, runners and reports."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx
import networkx as nx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from . import __version__, config, runners
from .adapter import (
    AdapterError,
    TargetNotAllowed,
    ensure_target_allowed,
    validate_adapter,
)
from .model import ModelError, build_graph, invalid_pairs, validate_model
from .openapi import SpecError, analyze_spec
from .reports import save_report, write_json

app =FastAPI(title="State Machine Logic Fuzzer", version=__version__)
app.mount("/static", StaticFiles(directory=config.PUBLIC), name="static")

_PAGE_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'"
)


# --- request guards ------------------------------------------------------------------------


@app.middleware("http")
async def guard_local_access(request: Request, call_next):
    """Only answer requests meant for this local tool.

    The tool sends write requests to a configured target, so a web page in the
    user's browser must not be able to drive it (cross-site requests, or DNS
    rebinding that points a hostile name at 127.0.0.1).
    """
    host_header = request.headers.get("host", "")
    hostname = urlsplit("//" + host_header).hostname
    if hostname is None or hostname.lower() not in config.allowed_ui_hosts():
        return JSONResponse(
            {"detail": "Host not allowed. Open the tool through localhost or set FUZZER_UI_HOSTS."},
            status_code=403,
        )
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc.lower() != host_header.lower():
            return JSONResponse({"detail": "Cross-origin request blocked."}, status_code=403)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Content-Security-Policy"] = _PAGE_CSP
        response.headers["X-Frame-Options"] = "DENY"
    return response


@app.exception_handler(ModelError)
async def _model_error(_: Request, exc: ModelError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(AdapterError)
async def _adapter_error(_: Request, exc: AdapterError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(SpecError)
async def _spec_error(_: Request, exc: SpecError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(TargetNotAllowed)
async def _target_not_allowed(_: Request, exc: TargetNotAllowed):
    return JSONResponse({"detail": str(exc)}, status_code=403)


# --- payloads ------------------------------------------------------------------------------------


class ModelPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initial_state: str
    states: list[str]
    actions: list[str]
    valid_transitions: list[dict[str, str]]
    happy_path: list[str] | None = None


class AdapterPayload(BaseModel):
    # Unknown keys are rejected: silently dropping one (as "cleanup" once was) loses settings.
    model_config = ConfigDict(extra="forbid")

    base_url: HttpUrl
    create: dict[str, Any]
    id_pointer: str
    state: dict[str, Any]
    state_pointer: str
    actions: dict[str, dict[str, Any]]
    cleanup: dict[str, Any] | None = None
    headers: dict[str, str] | None = None
    rejected_statuses: list[int] | None = None
    timeout: float | None = None


class OpenAPIRequest(BaseModel):
    document: str = Field(min_length=2, max_length=1_000_000)
    base_url: HttpUrl
    concurrency: int = Field(default=8, ge=1, le=32)


class RandomRunOptions(BaseModel):
    sequence_count: int = Field(default=20, ge=1, le=100)
    sequence_length: int = Field(default=8, ge=1, le=50)
    seed: int = 42


# --- helpers -----------------------------------------------------------------------------------


def make_client(timeout: float) -> httpx.AsyncClient:
    """The one place HTTP clients are created. Redirects are never followed."""
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False)


def _read_json(path, label: str) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(500, f"Could not read {label}: {exc}") from exc


def load_model() -> dict[str, Any]:
    return _read_json(config.MODEL_FILE, "model.json")


def validated_model() -> dict[str, Any]:
    model = load_model()
    validate_model(model)
    return model


def run_context() -> tuple[dict[str, Any], dict[str, Any]]:
    model = validated_model()
    adapter = _read_json(config.ADAPTER_FILE, "http_adapter.json")
    validate_adapter(adapter, model)
    return model, adapter


def _timeout(adapter: dict[str, Any]) -> float:
    return float(adapter.get("timeout", config.DEFAULT_TIMEOUT_SECONDS))


# --- routes: UI and model ----------------------------------------------------------------------


@app.get("/")
async def index():
    return FileResponse(config.PUBLIC / "index.html")


@app.get("/api/health")
async def health():
    return {"status": "ok", "version": __version__}


@app.get("/api/model")
async def get_model():
    return load_model()


@app.put("/api/model")
async def put_model(payload: ModelPayload):
    model = payload.model_dump(exclude_none=True)
    warnings = validate_model(model)
    write_json(config.MODEL_FILE, model)
    return {**model, "warnings": warnings}


@app.get("/api/graph")
async def get_graph():
    model = validated_model()
    graph = build_graph(model)
    return {
        "nodes": [
            {
                "data": {
                    "id": state,
                    "label": state,
                    "reachable": nx.has_path(graph, model["initial_state"], state),
                }
            }
            for state in graph.nodes
        ],
        "edges": [
            {"data": {"id": f"e{i}", "source": t["from"], "target": t["to"], "label": t["action"]}}
            for i, t in enumerate(model["valid_transitions"])
        ],
        "invalid_transitions": len(invalid_pairs(model)),
    }


# --- routes: adapter -------------------------------------------------------------------------------


@app.get("/api/http-adapter")
async def get_http_adapter():
    return _read_json(config.ADAPTER_FILE, "http_adapter.json")


@app.put("/api/http-adapter")
async def put_http_adapter(payload: AdapterPayload):
    data = payload.model_dump(mode="json", exclude_none=True)
    validate_adapter(data)
    write_json(config.ADAPTER_FILE, data)
    return data


# --- routes: runs ------------------------------------------------------------------------------------


@app.post("/api/run/happy-path")
async def post_happy_path():
    model, adapter = run_context()
    async with make_client(_timeout(adapter)) as client:
        report = await runners.run_happy_path(client, model, adapter)
    return save_report(report)


@app.post("/api/run/invalid-transitions")
async def post_invalid_transitions():
    model, adapter = run_context()
    async with make_client(_timeout(adapter)) as client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    return save_report(report)


@app.post("/api/run/random-sequences")
async def post_random_sequences(options: RandomRunOptions):
    model, adapter = run_context()
    async with make_client(_timeout(adapter)) as client:
        report = await runners.run_random_sequences(
            client,
            model,
            adapter,
            sequence_count=options.sequence_count,
            sequence_length=options.sequence_length,
            seed=options.seed,
        )
    return save_report(report)


@app.post("/api/plan/invalid-transitions")
async def post_invalid_transition_plan():
    """Model-only: no request is sent to any target."""
    return save_report(runners.plan_invalid_transitions(validated_model()))


@app.post("/api/openapi/analyze")
async def post_openapi_analyze(request: OpenAPIRequest):
    base_url = str(request.base_url)
    ensure_target_allowed(base_url)
    report = await analyze_spec(
        request.document, base_url, request.concurrency, lambda: make_client(config.DEFAULT_TIMEOUT_SECONDS)
    )
    return save_report(report, latest_name=config.LATEST_OPENAPI_REPORT_NAME)
