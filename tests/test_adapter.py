from __future__ import annotations

import copy

import pytest

from fuzzer.adapter import (
    AdapterError,
    TargetNotAllowed,
    ensure_target_allowed,
    format_request,
    join_url,
    pointer_value,
    resolve_headers,
    validate_adapter,
)

# --- placeholders ---------------------------------------------------------------------


def test_known_placeholders_are_replaced_and_everything_else_is_kept():
    value = {"a": "x {y} {id}", "b": ["{id}"], "n": 5, "json": '{"k": 1}'}
    assert format_request(value, {"id": 7}) == {
        "a": "x {y} 7",
        "b": ["7"],
        "n": 5,
        "json": '{"k": 1}',
    }


def test_path_values_are_url_quoted():
    assert format_request("/tasks/{id}", {"id": "a/b c"}, quote_values=True) == "/tasks/a%2Fb%20c"


# --- JSON pointers ------------------------------------------------------------------------


def test_pointer_reads_nested_values_and_list_items():
    data = {"data": {"items": [{"status": "NEW"}]}}
    assert pointer_value(data, "/data/items/0/status") == "NEW"
    assert pointer_value(data, "") == data


def test_pointer_unescapes_slashes_and_tildes():
    assert pointer_value({"a/b": {"c~d": 1}}, "/a~1b/c~0d") == 1


@pytest.mark.parametrize("pointer", ["/missing", "/data/5", "no-slash", "/data/x"])
def test_pointer_errors_are_adapter_errors(pointer):
    with pytest.raises(AdapterError):
        pointer_value({"data": [1]}, pointer)


# --- URL safety ------------------------------------------------------------------------------


def test_join_url_concatenates():
    assert join_url("http://testserver/", "/tasks/1") == "http://testserver/tasks/1"


@pytest.mark.parametrize("path", ["http://evil.example/x", "//evil.example/x", "tasks", "/a\\b", ""])
def test_join_url_refuses_paths_that_could_leave_the_target(path):
    with pytest.raises(AdapterError):
        join_url("http://testserver", path)


def test_allowed_host_passes_and_others_are_refused():
    ensure_target_allowed("http://testserver/x")
    with pytest.raises(TargetNotAllowed, match="FUZZER_ALLOWED_HOSTS"):
        ensure_target_allowed("https://example.org/x")


def test_wildcard_opts_in_to_any_host(monkeypatch):
    monkeypatch.setenv("FUZZER_ALLOWED_HOSTS", "*")
    ensure_target_allowed("https://example.org/x")


def test_localhost_is_allowed_by_default(monkeypatch):
    monkeypatch.delenv("FUZZER_ALLOWED_HOSTS")
    for url in ("http://127.0.0.1:8001", "http://localhost:8001", "http://[::1]:8001"):
        ensure_target_allowed(url)


def test_non_http_schemes_are_refused():
    with pytest.raises(AdapterError):
        ensure_target_allowed("ftp://testserver/x")


# --- headers ---------------------------------------------------------------------------------------


def test_headers_expand_environment_variables(monkeypatch):
    monkeypatch.setenv("FUZZER_TEST_TOKEN", "s3cret")
    adapter = {"headers": {"Authorization": "Bearer ${ENV:FUZZER_TEST_TOKEN}", "X-Plain": "1"}}
    assert resolve_headers(adapter) == {"Authorization": "Bearer s3cret", "X-Plain": "1"}


def test_missing_environment_variable_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("FUZZER_TEST_TOKEN", raising=False)
    with pytest.raises(AdapterError, match="FUZZER_TEST_TOKEN"):
        resolve_headers({"headers": {"Authorization": "${ENV:FUZZER_TEST_TOKEN}"}})


# --- validation --------------------------------------------------------------------------------------


def test_shipped_adapter_is_valid(adapter, model):
    assert validate_adapter(adapter, model) is adapter


@pytest.mark.parametrize("key", ["base_url", "create", "id_pointer", "state", "state_pointer", "actions"])
def test_missing_required_key(adapter, key):
    del adapter[key]
    with pytest.raises(AdapterError, match=key):
        validate_adapter(adapter)


def test_every_model_action_needs_a_request(adapter, model):
    del adapter["actions"]["complete"]
    with pytest.raises(AdapterError, match="complete"):
        validate_adapter(adapter, model)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("rejected_statuses", []),
        ("rejected_statuses", [500]),
        ("rejected_statuses", ["409"]),
        ("timeout", 0),
        ("timeout", 1000),
        ("timeout", True),
        ("headers", ["x"]),
    ],
)
def test_bad_optional_settings(adapter, key, value):
    adapter = copy.deepcopy(adapter)
    adapter[key] = value
    with pytest.raises(AdapterError):
        validate_adapter(adapter)


def test_unsupported_method_and_relative_path(adapter):
    adapter["actions"]["start"]["method"] = "TRACE"
    with pytest.raises(AdapterError, match="method"):
        validate_adapter(adapter)
    adapter["actions"]["start"] = {"method": "POST", "path": "tasks/start"}
    with pytest.raises(AdapterError, match="path"):
        validate_adapter(adapter)


def test_disallowed_target_host_is_refused(adapter):
    adapter["base_url"] = "https://example.org"
    with pytest.raises(TargetNotAllowed):
        validate_adapter(adapter)
