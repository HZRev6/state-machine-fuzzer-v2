"""The four checks. Each takes an httpx client, so tests can run them in-process."""

from __future__ import annotations

import random
from collections import Counter
from typing import Any

import httpx

from . import adapter as ad
from .adapter import AdapterError
from .model import happy_path_steps, invalid_pairs, setup_route, transition_table

TRANSPORT_ERRORS = (httpx.HTTPError, AdapterError)


class SetupError(RuntimeError):
    """A step needed to prepare or drive a record did not work."""


def overall_status(counts: Counter[str]) -> str:
    if counts["FAIL"]:
        return "FAIL"
    if counts["ERROR"]:
        return "ERROR"
    if counts["PASS"]:
        return "PASS"
    return "NO_CASES"


def classify_invalid_attempt(
    http_status: int, state_before: Any, state_after: Any, rejected: set[int]
) -> tuple[str, str, str]:
    """Judge an action the model forbids. Returns (status, result, detail).

    Only a configured rejection code (409/422/400 by default) with an unchanged
    state is a PASS. A 404 or 401 usually means the test is mis-configured, so it
    is an ERROR, not a pass.
    """
    if 200 <= http_status < 300:
        moved = "and the state changed" if state_after != state_before else "but the state did not change"
        return "FAIL", "accepted", f"Server accepted a forbidden action with HTTP {http_status} {moved}."
    if http_status >= 500:
        return "FAIL", "server_error", f"HTTP {http_status}: the server failed instead of rejecting the action."
    if http_status in rejected:
        if state_after != state_before:
            return (
                "FAIL",
                "rejected_but_state_changed",
                f"HTTP {http_status} but the state moved from {state_before} to {state_after}.",
            )
        return "PASS", "rejected", ""
    return (
        "ERROR",
        "unexpected_status",
        f"HTTP {http_status} is not one of {sorted(rejected)}. Check the endpoint path, "
        "authentication, or add the code to rejected_statuses if it is the intended rejection.",
    )


async def _perform(
    client: httpx.AsyncClient, adapter: dict[str, Any], context: dict[str, Any], action: str, label: str
) -> httpx.Response:
    response = await ad.send(client, adapter, adapter["actions"][action], context)
    if not response.is_success:
        raise SetupError(f"{label} '{action}' returned HTTP {response.status_code}.")
    return response


# --- 1. happy path ---------------------------------------------------------------


async def run_happy_path(
    client: httpx.AsyncClient, model: dict[str, Any], adapter: dict[str, Any]
) -> dict[str, Any]:
    plan = happy_path_steps(model)
    results: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "test_id": "api-happy-path",
        "status": "PASS",
        "first_mismatch": None,
        "steps": results,
    }
    context: dict[str, Any] = {}
    step_number = 0
    try:
        await ad.create_record(client, adapter, context)
        actual = await ad.read_state(client, adapter, context)
        if actual != model["initial_state"]:
            report["status"] = "FAIL"
            report["first_mismatch"] = {
                "step": 0,
                "action": None,
                "expected": model["initial_state"],
                "actual": actual,
            }
        else:
            for step_number, (action, expected) in enumerate(plan, start=1):
                await _perform(client, adapter, context, action, "Action")
                actual = await ad.read_state(client, adapter, context)
                ok = actual == expected
                results.append(
                    {
                        "step": step_number,
                        "action": action,
                        "expected": expected,
                        "actual": actual,
                        "status": "PASS" if ok else "FAIL",
                    }
                )
                if not ok:
                    report["status"] = "FAIL"
                    report["first_mismatch"] = {
                        "step": step_number,
                        "action": action,
                        "expected": expected,
                        "actual": actual,
                    }
                    break
    except (SetupError, *TRANSPORT_ERRORS) as exc:
        report["status"] = "EXECUTION_ERROR"
        report["error"] = str(exc)
        report["error_step"] = step_number
    finally:
        cleanup_error = await ad.cleanup_record(client, adapter, context)
        if cleanup_error:
            report["cleanup_error"] = cleanup_error
    return report


# --- 2. invalid transitions ----------------------------------------------------------


async def run_invalid_transitions(
    client: httpx.AsyncClient, model: dict[str, Any], adapter: dict[str, Any]
) -> dict[str, Any]:
    rejected = ad.rejected_statuses(adapter)
    cases: list[dict[str, Any]] = []
    for state, action in invalid_pairs(model):
        case: dict[str, Any] = {"state": state, "action": action, "status": "ERROR"}
        context: dict[str, Any] = {}
        try:
            route = setup_route(model, state)
            if route is None:
                case.update(status="SKIPPED", error="State is unreachable from initial_state.")
            else:
                await ad.create_record(client, adapter, context)
                for setup_action in route:
                    await _perform(client, adapter, context, setup_action, "Setup action")
                before = await ad.read_state(client, adapter, context)
                if before != state:
                    raise SetupError(f"Setup reached {before!r}; expected {state!r}.")
                attempted = await ad.send(client, adapter, adapter["actions"][action], context)
                after = await ad.read_state(client, adapter, context)
                status, result, detail = classify_invalid_attempt(
                    attempted.status_code, before, after, rejected
                )
                case.update(
                    http_status=attempted.status_code,
                    state_before=before,
                    actual_after=after,
                    status=status,
                    result=result,
                )
                if detail:
                    case["detail"] = detail
        except (SetupError, *TRANSPORT_ERRORS) as exc:
            case.update(status="ERROR", error=str(exc))
        finally:
            cleanup_error = await ad.cleanup_record(client, adapter, context)
            if cleanup_error:
                case["cleanup_error"] = cleanup_error
        cases.append(case)

    counts = Counter(case["status"] for case in cases)
    return {
        "test_id": "api-invalid-transition-sweep",
        "status": overall_status(counts),
        "checked_invalid_transitions": len(cases),
        "summary": dict(counts),
        "first_failure": next((c for c in cases if c["status"] in {"FAIL", "ERROR"}), None),
        "cases": cases,
    }


# --- 3. random sequences ----------------------------------------------------------------


async def _run_sequence(
    client: httpx.AsyncClient,
    model: dict[str, Any],
    adapter: dict[str, Any],
    actions: list[str],
    table: dict[tuple[str, str], str],
    rejected: set[int],
) -> dict[str, Any]:
    context: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    status = "PASS"
    current = model["initial_state"]
    cleanup_error: str | None = None
    try:
        await ad.create_record(client, adapter, context)
        for number, action in enumerate(actions, start=1):
            target = table.get((current, action))
            response = await ad.send(client, adapter, adapter["actions"][action], context)
            actual = await ad.read_state(client, adapter, context)
            step: dict[str, Any] = {
                "step": number,
                "action": action,
                "from": current,
                "http_status": response.status_code,
            }
            if target is not None:
                ok = response.is_success and actual == target
                step.update(
                    expected=target,
                    actual=actual,
                    result="transitioned" if response.is_success else "request_failed",
                    status="PASS" if ok else "FAIL",
                )
            else:
                verdict, result, detail = classify_invalid_attempt(
                    response.status_code, current, actual, rejected
                )
                step.update(expected=current, actual=actual, result=result, status=verdict)
                if detail:
                    step["detail"] = detail
            steps.append(step)
            if step["status"] != "PASS":
                status = step["status"]
                break
            if target is not None:
                current = target
    except TRANSPORT_ERRORS as exc:
        status = "ERROR"
        steps.append({"step": len(steps) + 1, "status": "ERROR", "error": str(exc)})
    finally:
        cleanup_error = await ad.cleanup_record(client, adapter, context)
        if cleanup_error and status == "PASS":
            status = "ERROR"

    first_failure = next((step for step in steps if step["status"] != "PASS"), None)
    outcome: dict[str, Any] = {
        "status": status,
        "actions": actions,
        "first_failure": first_failure,
        # The actions after the first failure do not matter: this prefix replays the bug.
        "minimal_reproducer": actions[: first_failure["step"]] if first_failure else None,
        "steps": steps,
    }
    if cleanup_error:
        outcome["cleanup_error"] = cleanup_error
    return outcome


async def run_random_sequences(
    client: httpx.AsyncClient,
    model: dict[str, Any],
    adapter: dict[str, Any],
    *,
    sequence_count: int,
    sequence_length: int,
    seed: int,
) -> dict[str, Any]:
    rng = random.Random(seed)
    sequences = [
        [rng.choice(model["actions"]) for _ in range(sequence_length)] for _ in range(sequence_count)
    ]
    table = transition_table(model)
    rejected = ad.rejected_statuses(adapter)

    reports: list[dict[str, Any]] = []
    for index, actions in enumerate(sequences, start=1):
        outcome = await _run_sequence(client, model, adapter, actions, table, rejected)
        reports.append({"sequence": index, **outcome})

    counts = Counter(item["status"] for item in reports)
    failing = next((item for item in reports if item["status"] != "PASS"), None)
    return {
        "test_id": "random-api-sequences",
        "status": overall_status(counts),
        "seed": seed,
        "sequence_count": sequence_count,
        "sequence_length": sequence_length,
        "summary": dict(counts),
        "first_failing_sequence": failing["sequence"] if failing else None,
        "sequences": reports,
    }


# --- 4. model-only plan ------------------------------------------------------------------


def plan_invalid_transitions(model: dict[str, Any]) -> dict[str, Any]:
    """Nothing is sent: lists every forbidden pair and how a test would reach its state."""
    cases = []
    for state, action in invalid_pairs(model):
        route = setup_route(model, state)
        cases.append(
            {
                "state": state,
                "action": action,
                "setup_actions": route,
                "status": "PLANNED" if route is not None else "UNREACHABLE_STATE",
            }
        )
    return {
        "test_id": "invalid-transition-plan",
        "status": "PLAN_ONLY",
        "checked_invalid_transitions": len(cases),
        "unreachable": sum(case["status"] == "UNREACHABLE_STATE" for case in cases),
        "cases": cases,
    }
