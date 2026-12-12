from __future__ import annotations

import json

from fuzzer import config
from fuzzer.reports import save_report


def test_report_is_archived_and_copied_to_latest():
    report = save_report({"test_id": "demo", "status": "PASS"})
    archive = config.REPORT_DIR / report["report_file"]
    latest = config.REPORT_DIR / "report.json"

    assert json.loads(archive.read_text(encoding="utf-8")) == report
    assert json.loads(latest.read_text(encoding="utf-8")) == report
    assert report["run_id"] in report["report_file"]
    assert report["finished_at"].endswith("+00:00")


def test_openapi_reports_use_their_own_latest_file():
    save_report({"test_id": "openapi-analysis"}, latest_name=config.LATEST_OPENAPI_REPORT_NAME)
    assert (config.REPORT_DIR / "openapi_report.json").exists()
    assert not (config.REPORT_DIR / "report.json").exists()


def test_runs_never_overwrite_each_other(monkeypatch):
    names = {save_report({"test_id": "demo"})["report_file"] for _ in range(5)}
    assert len(names) == 5


def test_old_archives_are_pruned_but_latest_copies_stay(monkeypatch):
    monkeypatch.setattr(config, "REPORT_RETENTION", 3)
    for _ in range(7):
        save_report({"test_id": "demo"})
    files = {path.name for path in config.REPORT_DIR.glob("*.json")}
    assert "report.json" in files
    assert len(files - {"report.json"}) == 3


def test_no_temporary_files_are_left_behind():
    save_report({"test_id": "demo"})
    assert not list(config.REPORT_DIR.glob("*.tmp"))
