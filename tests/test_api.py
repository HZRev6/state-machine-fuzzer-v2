from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport

import demo_target
from fuzzer import api, config


@pytest.fixture
def client():
    return TestClient(api.app, base_url="http://localhost")


@pytest.fixture
def use_target(monkeypatch):
    """Point the API's outgoing requests at an in-process demo API."""

    def install(*bugs):
        target = demo_target.create_app(set(bugs))
        monkeypatch.setattr(
            api,
            "make_client",
            lambda timeout: httpx.AsyncClient(transport=ASGITransport(app=target), timeout=timeout),
        )
        return target

    return install


# --- guards ---------------------------------------------------------------------------------------


def test_health(client):
    assert client.get("/api/health").json()["status"] == "ok"


def test_requests_for_other_host_names_are_refused(client):
    response = client.get("/api/health", headers={"host": "evil.example"})
    assert response.status_code == 403


def test_cross_site_posts_cannot_start_a_run(client):
    response = client.post("/api/run/happy-path", headers={"origin": "http://evil.example"})
    assert response.status_code == 403
    assert not config.REPORT_DIR.exists()


def test_same_origin_posts_are_accepted(client):
    response = client.post("/api/plan/invalid-transitions", headers={"origin": "http://localhost"})
    assert response.status_code == 200


def test_the_page_is_served_with_security_headers(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_graph_library_is_served_locally(client):
    assert "cytoscape" in client.get("/").text
    assert client.get("/static/vendor/cytoscape.min.js").status_code == 200


# --- model -----------------------------------------------------------------------------------------


def test_model_round_trip_keeps_happy_path(client):
    model = client.get("/api/model").json()
    model["happy_path"] = ["start", "complete"]
    saved = client.put("/api/model", json=model)
    assert saved.status_code == 200 and saved.json()["warnings"] == []
    assert json.loads(config.MODEL_FILE.read_text(encoding="utf-8"))["happy_path"] == ["start", "complete"]


def test_saving_an_invalid_model_explains_why(client):
    model = client.get("/api/model").json()
    model["initial_state"] = "MISSING"
    response = client.put("/api/model", json=model)
    assert response.status_code == 422
    assert "initial_state" in response.json()["detail"]


def test_unknown_model_fields_are_rejected(client):
    model = {**client.get("/api/model").json(), "typo_field": 1}
    assert client.put("/api/model", json=model).status_code == 422


def test_unreachable_states_come_back_as_warnings(client):
    model = client.get("/api/model").json()
    model["states"].append("ARCHIVED")
    assert "ARCHIVED" in client.put("/api/model", json=model).json()["warnings"][0]


def test_a_broken_model_file_is_a_clear_422_not_a_crash(client):
    config.MODEL_FILE.write_text('{"initial_state": "NEW"}', encoding="utf-8")
    response = client.get("/api/graph")
    assert response.status_code == 422
    assert "states" in response.json()["detail"]


def test_graph_lists_reachability(client):
    graph = client.get("/api/graph").json()
    assert graph["invalid_transitions"] == 4
    assert all(node["data"]["reachable"] for node in graph["nodes"])


# --- adapter ------------------------------------------------------------------------------------------


def test_saving_the_adapter_keeps_cleanup_and_the_other_settings(client):
    """Regression: the old payload model silently dropped `cleanup` on every save."""
    original = client.get("/api/http-adapter").json()
    assert "cleanup" in original
    saved = client.put("/api/http-adapter", json=original).json()
    for key in ("cleanup", "rejected_statuses", "timeout", "actions", "id_pointer", "state_pointer"):
        assert saved[key] == original[key]
    assert client.get("/api/http-adapter").json()["cleanup"] == original["cleanup"]


def test_unknown_adapter_fields_are_rejected_instead_of_dropped(client):
    adapter = {**client.get("/api/http-adapter").json(), "clenaup": {}}
    assert client.put("/api/http-adapter", json=adapter).status_code == 422


def test_an_adapter_for_a_host_that_is_not_allowed_cannot_be_saved(client):
    adapter = {**client.get("/api/http-adapter").json(), "base_url": "https://example.org"}
    response = client.put("/api/http-adapter", json=adapter)
    assert response.status_code == 403
    assert "FUZZER_ALLOWED_HOSTS" in response.json()["detail"]


# --- runs -----------------------------------------------------------------------------------------------


def test_happy_path_run_saves_a_report(client, use_target):
    use_target()
    report = client.post("/api/run/happy-path").json()
    assert report["status"] == "PASS"
    assert (config.REPORT_DIR / report["report_file"]).exists()
    assert json.loads((config.REPORT_DIR / "report.json").read_text(encoding="utf-8"))["run_id"] == report["run_id"]


def test_happy_path_run_shows_the_first_difference(client, use_target):
    use_target("start_noop")
    report = client.post("/api/run/happy-path").json()
    assert report["status"] == "FAIL"
    assert report["first_mismatch"]["step"] == 1


def test_invalid_transition_run(client, use_target):
    use_target("complete_from_new")
    report = client.post("/api/run/invalid-transitions").json()
    assert report["status"] == "FAIL"
    assert report["first_failure"]["state"] == "NEW"


def test_random_sequence_run_and_validation(client, use_target):
    use_target()
    report = client.post("/api/run/random-sequences", json={"sequence_count": 5, "sequence_length": 4, "seed": 1}).json()
    assert report["status"] == "PASS" and len(report["sequences"]) == 5
    assert client.post("/api/run/random-sequences", json={"sequence_count": 0}).status_code == 422


def test_a_missing_action_mapping_is_explained_before_anything_is_sent(client, use_target):
    use_target()
    adapter = json.loads(config.ADAPTER_FILE.read_text(encoding="utf-8"))
    del adapter["actions"]["complete"]
    config.ADAPTER_FILE.write_text(json.dumps(adapter), encoding="utf-8")
    response = client.post("/api/run/happy-path")
    assert response.status_code == 422
    assert "complete" in response.json()["detail"]


def test_an_ambiguous_model_asks_for_a_happy_path(client, use_target):
    use_target()
    model = json.loads(config.MODEL_FILE.read_text(encoding="utf-8"))
    model["states"].append("CANCELLED")
    model["actions"].append("cancel")
    model["valid_transitions"].append({"from": "NEW", "action": "cancel", "to": "CANCELLED"})
    config.MODEL_FILE.write_text(json.dumps(model), encoding="utf-8")
    adapter = json.loads(config.ADAPTER_FILE.read_text(encoding="utf-8"))
    adapter["actions"]["cancel"] = {"method": "POST", "path": "/tasks/{id}/cancel"}
    config.ADAPTER_FILE.write_text(json.dumps(adapter), encoding="utf-8")
    response = client.post("/api/run/happy-path")
    assert response.status_code == 422
    assert "happy_path" in response.json()["detail"]


# --- OpenAPI -----------------------------------------------------------------------------------------------


SPEC = {
    "openapi": "3.1.0",
    "paths": {
        "/health": {"get": {"operationId": "health"}},
        "/tasks": {"get": {"operationId": "list"}, "post": {"operationId": "create"}},
        "/tasks/{id}": {"get": {"operationId": "read"}, "delete": {"operationId": "remove"}},
        "/search": {"get": {"operationId": "search", "parameters": [{"name": "q", "in": "query", "required": True}]}},
        "http://evil.example/steal": {"get": {"operationId": "evil"}},
    },
}


@pytest.fixture
def recorded_requests(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.host, request.url.path))
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        api, "make_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout)
    )
    return seen


def test_openapi_analysis_only_sends_safe_get_requests(client, recorded_requests):
    response = client.post("/api/openapi/analyze", json={"document": json.dumps(SPEC), "base_url": "http://testserver"})
    assert response.status_code == 200
    report = response.json()

    assert recorded_requests == [("GET", "testserver", "/health"), ("GET", "testserver", "/tasks")]
    by_id = {item["operationId"]: item["status"] for item in report["results"]}
    assert by_id == {
        "health": "RESPONDED",
        "list": "RESPONDED",
        "create": "NOT_RUN",
        "read": "NEEDS_PARAMETERS",
        "remove": "NOT_RUN",
        "search": "NEEDS_PARAMETERS",
        "evil": "INVALID_PATH",
    }
    assert report["executed_methods"] == ["GET"]
    assert (config.REPORT_DIR / "openapi_report.json").exists()


def test_openapi_accepts_yaml(client, recorded_requests):
    document = "openapi: 3.1.0\npaths:\n  /health:\n    get:\n      operationId: health\n"
    response = client.post("/api/openapi/analyze", json={"document": document, "base_url": "http://testserver"})
    assert response.json()["summary"] == {"RESPONDED": 1}


def test_openapi_refuses_hosts_that_are_not_allowed(client, recorded_requests):
    response = client.post("/api/openapi/analyze", json={"document": json.dumps(SPEC), "base_url": "https://example.org"})
    assert response.status_code == 403
    assert recorded_requests == []


def test_openapi_rejects_documents_without_paths(client, recorded_requests):
    response = client.post("/api/openapi/analyze", json={"document": "just: text", "base_url": "http://testserver"})
    assert response.status_code == 422
