from __future__ import annotations

import copy

import httpx
import pytest

from fuzzer import runners
from fuzzer.runners import classify_invalid_attempt

pytestmark = pytest.mark.anyio

REJECTED = {400, 409, 422}


# --- how a response to a forbidden action is judged -------------------------------------------


@pytest.mark.parametrize(
    ("http_status", "before", "after", "expected_status", "expected_result"),
    [
        (409, "NEW", "NEW", "PASS", "rejected"),
        (422, "NEW", "NEW", "PASS", "rejected"),
        (409, "NEW", "DONE", "FAIL", "rejected_but_state_changed"),
        (200, "NEW", "NEW", "FAIL", "accepted"),
        (201, "NEW", "DONE", "FAIL", "accepted"),
        (500, "NEW", "NEW", "FAIL", "server_error"),
        (404, "NEW", "NEW", "ERROR", "unexpected_status"),
        (401, "NEW", "NEW", "ERROR", "unexpected_status"),
        (302, "NEW", "NEW", "ERROR", "unexpected_status"),
    ],
)
def test_classification(http_status, before, after, expected_status, expected_result):
    status, result, _ = classify_invalid_attempt(http_status, before, after, REJECTED)
    assert (status, result) == (expected_status, expected_result)


def test_a_configured_status_counts_as_a_rejection():
    assert classify_invalid_attempt(404, "NEW", "NEW", {404})[0] == "PASS"


# --- happy path --------------------------------------------------------------------------------------


async def test_happy_path_passes_and_cleans_up(make_target, model, adapter):
    target, client = make_target()
    async with client:
        report = await runners.run_happy_path(client, model, adapter)
    assert report["status"] == "PASS"
    assert report["first_mismatch"] is None
    assert [step["actual"] for step in report["steps"]] == ["IN_PROGRESS", "DONE"]
    assert target.state.tasks == {}


async def test_happy_path_reports_the_first_difference(make_target, model, adapter):
    target, client = make_target("start_noop")
    async with client:
        report = await runners.run_happy_path(client, model, adapter)
    assert report["status"] == "FAIL"
    assert report["first_mismatch"] == {
        "step": 1,
        "action": "start",
        "expected": "IN_PROGRESS",
        "actual": "NEW",
    }
    assert len(report["steps"]) == 1  # it stops at the first difference
    assert target.state.tasks == {}


async def test_happy_path_reports_connection_errors(model, adapter):
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        report = await runners.run_happy_path(client, model, adapter)
    assert report["status"] == "EXECUTION_ERROR"
    assert report["error_step"] == 0
    assert "connection refused" in report["error"]


async def test_happy_path_reports_a_non_json_state(model, adapter):
    handler = lambda request: httpx.Response(201, text="created")  # noqa: E731
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        report = await runners.run_happy_path(client, model, adapter)
    assert report["status"] == "EXECUTION_ERROR"
    assert "not JSON" in report["error"]


# --- invalid transitions -------------------------------------------------------------------------------


async def test_invalid_sweep_passes_on_a_correct_api(make_target, model, adapter):
    target, client = make_target()
    async with client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    assert report["status"] == "PASS"
    assert report["summary"] == {"PASS": 4}
    assert all(case["http_status"] == 409 for case in report["cases"])
    assert target.state.tasks == {}


@pytest.mark.parametrize(
    ("bug", "failing_pair", "result"),
    [
        ("complete_from_new", ("NEW", "complete"), "accepted"),
        ("restart_done", ("DONE", "start"), "accepted"),
        ("error_500", ("NEW", "complete"), "server_error"),
        ("silent_ignore", ("NEW", "complete"), "accepted"),
    ],
)
async def test_invalid_sweep_catches_each_bug(make_target, model, adapter, bug, failing_pair, result):
    target, client = make_target(bug)
    async with client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    assert report["status"] == "FAIL"
    failing = {(c["state"], c["action"]): c for c in report["cases"] if c["status"] == "FAIL"}
    assert failing[failing_pair]["result"] == result
    assert report["first_failure"]["status"] == "FAIL"
    assert target.state.tasks == {}


async def test_a_404_is_an_error_not_a_pass(make_target, model, adapter):
    target, client = make_target("not_found_on_invalid")
    async with client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    assert report["status"] == "ERROR"
    assert report["summary"] == {"ERROR": 4}
    assert "rejected_statuses" in report["cases"][0]["detail"]


async def test_a_404_passes_when_it_is_the_configured_rejection(make_target, model, adapter):
    adapter = {**adapter, "rejected_statuses": [404]}
    target, client = make_target("not_found_on_invalid")
    async with client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    assert report["status"] == "PASS"


async def test_a_broken_setup_is_an_error_with_a_clear_message(make_target, model, adapter):
    target, client = make_target("start_noop")  # start never leaves NEW, so IN_PROGRESS is unreachable
    async with client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    errors = [case for case in report["cases"] if case["status"] == "ERROR"]
    assert len(errors) == 3
    assert all(case["error"].startswith("Setup") for case in errors)
    assert "Setup reached 'NEW'; expected 'IN_PROGRESS'." in {case["error"] for case in errors}


async def test_unreachable_states_are_skipped_without_failing_the_run(make_target, model, adapter):
    model = copy.deepcopy(model)
    model["states"].append("ARCHIVED")
    target, client = make_target()
    async with client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    assert report["summary"] == {"PASS": 4, "SKIPPED": 2}
    assert report["status"] == "PASS"


async def test_cleanup_failures_are_reported(make_target, model, adapter):
    adapter = {**adapter, "cleanup": {"method": "PUT", "path": "/tasks/{id}"}}  # the API has no such route
    target, client = make_target()
    async with client:
        report = await runners.run_invalid_transitions(client, model, adapter)
    assert all(case["cleanup_error"] == "HTTP 405" for case in report["cases"])


async def test_a_record_that_is_already_gone_is_not_a_cleanup_error(make_target, model, adapter):
    adapter = {**adapter, "cleanup": {"method": "DELETE", "path": "/gone/{id}"}}
    target, client = make_target()
    async with client:
        report = await runners.run_happy_path(client, model, adapter)
    assert "cleanup_error" not in report


# --- random sequences -------------------------------------------------------------------------------------


async def run_sequences(client, model, adapter, **overrides):
    options = {"sequence_count": 20, "sequence_length": 8, "seed": 42, **overrides}
    return await runners.run_random_sequences(client, model, adapter, **options)


async def test_random_sequences_pass_on_a_correct_api(make_target, model, adapter):
    target, client = make_target()
    async with client:
        report = await run_sequences(client, model, adapter)
    assert report["status"] == "PASS"
    assert report["summary"] == {"PASS": 20}
    assert report["first_failing_sequence"] is None
    assert all(len(item["actions"]) == 8 for item in report["sequences"])
    assert target.state.tasks == {}


async def test_the_same_seed_gives_the_same_sequences(make_target, model, adapter):
    async def actions_for(seed):
        _, client = make_target()
        async with client:
            report = await run_sequences(client, model, adapter, seed=seed)
        return [item["actions"] for item in report["sequences"]]

    assert await actions_for(7) == await actions_for(7)
    assert await actions_for(7) != await actions_for(8)


async def test_a_failing_sequence_comes_with_a_minimal_reproducer(make_target, model, adapter):
    target, client = make_target("complete_from_new")
    async with client:
        report = await run_sequences(client, model, adapter)
        assert report["status"] == "FAIL"
        failing = report["sequences"][report["first_failing_sequence"] - 1]
        reproducer = failing["minimal_reproducer"]
        assert reproducer == failing["actions"][: failing["first_failure"]["step"]]

        table = runners.transition_table(model)
        statuses = {}
        for name, actions in {"full": reproducer, "without_last_step": reproducer[:-1]}.items():
            outcome = await runners._run_sequence(
                client, model, adapter, actions, table, runners.ad.rejected_statuses(adapter)
            )
            statuses[name] = outcome["status"]
    assert statuses == {"full": "FAIL", "without_last_step": "PASS"}


# --- model-only plan ---------------------------------------------------------------------------------------


def test_the_plan_sends_nothing_and_lists_setup_actions(model):
    report = runners.plan_invalid_transitions(model)
    assert report["status"] == "PLAN_ONLY"
    assert report["checked_invalid_transitions"] == 4
    by_pair = {(c["state"], c["action"]): c for c in report["cases"]}
    assert by_pair[("DONE", "start")]["setup_actions"] == ["start", "complete"]


def test_the_plan_marks_unreachable_states(model):
    model = copy.deepcopy(model)
    model["states"].append("ARCHIVED")
    report = runners.plan_invalid_transitions(model)
    assert report["unreachable"] == 2
