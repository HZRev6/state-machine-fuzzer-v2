"""Report persistence: one archived file per run, plus a "latest" copy."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config


def atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file and rename, so readers never see a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def save_report(report: dict[str, Any], *, latest_name: str = config.LATEST_REPORT_NAME) -> dict[str, Any]:
    """Stamp the report with a run id, archive it, and refresh the latest copy."""
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    run_id, attempt = stamp, 0
    while (config.REPORT_DIR / f"{report.get('test_id', 'report')}-{run_id}.json").exists():
        attempt += 1  # two runs inside one clock tick must never overwrite each other
        run_id = f"{stamp}-{attempt}"
    archive_name = f"{report.get('test_id', 'report')}-{run_id}.json"
    report["run_id"] = run_id
    report["finished_at"] = now.isoformat()
    report["report_file"] = archive_name

    write_json(config.REPORT_DIR / archive_name, report)
    write_json(config.REPORT_DIR / latest_name, report)
    _prune_archive()
    return report


def _prune_archive() -> None:
    latest = {config.LATEST_REPORT_NAME, config.LATEST_OPENAPI_REPORT_NAME}
    archived = sorted(
        (path for path in config.REPORT_DIR.glob("*.json") if path.name not in latest),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
    )
    for stale in archived[: max(0, len(archived) - config.REPORT_RETENTION)]:
        try:
            stale.unlink()
        except OSError:
            pass
