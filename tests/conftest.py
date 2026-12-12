"""Shared fixtures: every test gets its own model, adapter and report folder."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

import demo_target
from fuzzer import config

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    shutil.copy(ROOT / "model.json", tmp_path / "model.json")
    adapter = json.loads((ROOT / "http_adapter.json").read_text(encoding="utf-8"))
    adapter["base_url"] = "http://testserver"
    (tmp_path / "http_adapter.json").write_text(json.dumps(adapter), encoding="utf-8")

    monkeypatch.setattr(config, "MODEL_FILE", tmp_path / "model.json")
    monkeypatch.setattr(config, "ADAPTER_FILE", tmp_path / "http_adapter.json")
    monkeypatch.setattr(config, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setenv("FUZZER_ALLOWED_HOSTS", "testserver")
    monkeypatch.delenv("FUZZER_UI_HOSTS", raising=False)
    return tmp_path


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def model(workspace):
    return json.loads(config.MODEL_FILE.read_text(encoding="utf-8"))


@pytest.fixture
def adapter(workspace):
    return json.loads(config.ADAPTER_FILE.read_text(encoding="utf-8"))


@pytest.fixture
def make_target():
    """Build the demo API (optionally with bugs) and an in-process client for it."""

    def factory(*bugs: str):
        app = demo_target.create_app(set(bugs))
        client = httpx.AsyncClient(transport=ASGITransport(app=app), timeout=5)
        return app, client

    return factory
