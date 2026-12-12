"""Paths and environment settings.

Modules read these values at call time (``config.X``), so tests can point them
at a temporary directory.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUBLIC = ROOT / "public"

MODEL_FILE = Path(os.environ.get("FUZZER_MODEL_FILE", ROOT / "model.json"))
ADAPTER_FILE = Path(os.environ.get("FUZZER_ADAPTER_FILE", ROOT / "http_adapter.json"))
REPORT_DIR = Path(os.environ.get("FUZZER_REPORT_DIR", ROOT / "reports"))

# Latest reports are also written to these names, next to the archive.
LATEST_REPORT_NAME = "report.json"
LATEST_OPENAPI_REPORT_NAME = "openapi_report.json"
REPORT_RETENTION = 100

DEFAULT_REJECTED_STATUSES = (400, 409, 422)
DEFAULT_TIMEOUT_SECONDS = 10.0

# Hosts the tool may send test traffic to. "*" allows any host (explicit opt-in).
DEFAULT_TARGET_HOSTS = "127.0.0.1,localhost,::1"
# Host names the UI/API itself may be reached by (DNS-rebinding protection).
DEFAULT_UI_HOSTS = "127.0.0.1,localhost,::1"


def _split(value: str) -> set[str]:
    return {item.strip().lower() for item in value.split(",") if item.strip()}


def allowed_target_hosts() -> set[str]:
    return _split(os.environ.get("FUZZER_ALLOWED_HOSTS", DEFAULT_TARGET_HOSTS))


def allowed_ui_hosts() -> set[str]:
    return _split(os.environ.get("FUZZER_UI_HOSTS", DEFAULT_UI_HOSTS))
