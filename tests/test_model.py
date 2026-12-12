from __future__ import annotations

import copy

import pytest

from fuzzer.model import (
    ModelError,
    build_graph,
    happy_path_steps,
    invalid_pairs,
    setup_route,
    validate_model,
)

BASE = {
    "initial_state": "NEW",
    "states": ["NEW", "IN_PROGRESS", "DONE"],
    "actions": ["start", "complete"],
    "valid_transitions": [
        {"from": "NEW", "action": "start", "to": "IN_PROGRESS"},
        {"from": "IN_PROGRESS", "action": "complete", "to": "DONE"},
    ],
}


def make(**changes):
    model = copy.deepcopy(BASE)
    model.update(changes)
    return model


def test_valid_model_has_no_warnings():
    assert validate_model(make()) == []


@pytest.mark.parametrize(
    "broken",
    [
        {"states": None},
        {"initial_state": "MISSING"},
        {"states": ["NEW", "NEW", "DONE"]},
        {"actions": []},
        {"states": ["NEW", ""]},
        {
            "valid_transitions": [
                {"from": "NEW", "action": "start", "to": "IN_PROGRESS"},
                {"from": "NEW", "action": "start", "to": "DONE"},
            ]
        },
        {"valid_transitions": [{"from": "NEW", "action": "explode", "to": "DONE"}]},
        {"valid_transitions": [{"from": "NEW", "action": "start", "to": "DONE", "extra": 1}]},
        {"happy_path": ["complete"]},
    ],
)
def test_invalid_models_are_rejected(broken):
    with pytest.raises(ModelError):
        validate_model(make(**broken))


def test_non_object_model_is_rejected():
    with pytest.raises(ModelError):
        validate_model([])


def test_unreachable_state_is_a_warning_not_an_error():
    warnings = validate_model(make(states=["NEW", "IN_PROGRESS", "DONE", "ARCHIVED"]))
    assert len(warnings) == 1 and "ARCHIVED" in warnings[0]


def test_invalid_pairs_are_every_forbidden_combination():
    assert invalid_pairs(BASE) == [
        ("NEW", "complete"),
        ("IN_PROGRESS", "start"),
        ("DONE", "start"),
        ("DONE", "complete"),
    ]


@pytest.mark.parametrize(
    ("target", "expected"),
    [("NEW", []), ("IN_PROGRESS", ["start"]), ("DONE", ["start", "complete"])],
)
def test_setup_route_reaches_each_state(target, expected):
    assert setup_route(BASE, target) == expected


def test_setup_route_returns_none_for_unreachable_state():
    assert setup_route(make(states=BASE["states"] + ["ARCHIVED"]), "ARCHIVED") is None


def test_linear_happy_path_is_derived():
    assert happy_path_steps(BASE) == [("start", "IN_PROGRESS"), ("complete", "DONE")]


def branching_model():
    return make(
        states=["NEW", "IN_PROGRESS", "DONE", "CANCELLED"],
        actions=["start", "complete", "cancel"],
        valid_transitions=BASE["valid_transitions"] + [{"from": "NEW", "action": "cancel", "to": "CANCELLED"}],
    )


def test_branching_model_refuses_to_guess_the_happy_path():
    with pytest.raises(ModelError, match="happy_path"):
        happy_path_steps(branching_model())


def test_explicit_happy_path_resolves_the_branch():
    model = branching_model()
    model["happy_path"] = ["cancel"]
    assert validate_model(model) == []
    assert happy_path_steps(model) == [("cancel", "CANCELLED")]


def test_happy_path_stops_when_the_model_loops_back():
    looping = make(
        actions=["start", "complete", "reopen"],
        valid_transitions=BASE["valid_transitions"] + [{"from": "DONE", "action": "reopen", "to": "NEW"}],
    )
    assert [action for action, _ in happy_path_steps(looping)] == ["start", "complete", "reopen"]


def test_graph_keeps_every_action_between_the_same_two_states():
    model = make(
        actions=["start", "resume"],
        valid_transitions=[
            {"from": "NEW", "action": "start", "to": "IN_PROGRESS"},
            {"from": "NEW", "action": "resume", "to": "IN_PROGRESS"},
        ],
    )
    assert build_graph(model).edges["NEW", "IN_PROGRESS"]["actions"] == ["start", "resume"]
