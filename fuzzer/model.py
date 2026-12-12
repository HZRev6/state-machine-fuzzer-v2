"""State model: validation, graph analysis and path planning."""

from __future__ import annotations

from typing import Any

import networkx as nx


class ModelError(ValueError):
    """The state model is invalid or cannot answer the question asked."""


def _require_list(model: dict[str, Any], key: str) -> list[Any]:
    value = model.get(key)
    if not isinstance(value, list):
        raise ModelError(f"The model must contain a list named '{key}'.")
    return value


def validate_model(model: dict[str, Any]) -> list[str]:
    """Raise ModelError when the model is unusable; return non-fatal warnings."""
    if not isinstance(model, dict):
        raise ModelError("The model must be a JSON object.")
    states = _require_list(model, "states")
    actions = _require_list(model, "actions")
    transitions = _require_list(model, "valid_transitions")
    initial = model.get("initial_state")

    if not states or not actions:
        raise ModelError("Add at least one state and one action.")
    if not all(isinstance(item, str) and item for item in states + actions):
        raise ModelError("State and action names must be non-empty strings.")
    if initial not in states:
        raise ModelError("initial_state must be included in states.")
    if len(set(states)) != len(states) or len(set(actions)) != len(actions):
        raise ModelError("State and action names must be unique.")

    seen: set[tuple[str, str]] = set()
    for transition in transitions:
        if not isinstance(transition, dict) or set(transition) != {"from", "action", "to"}:
            raise ModelError("Each transition must define exactly from, action, and to.")
        if (
            transition["from"] not in states
            or transition["to"] not in states
            or transition["action"] not in actions
        ):
            raise ModelError(f"Transition references an undefined state or action: {transition}.")
        key = (transition["from"], transition["action"])
        if key in seen:
            raise ModelError(
                f"More than one transition is defined for action {key[1]} from state {key[0]}."
            )
        seen.add(key)

    happy = model.get("happy_path")
    if happy is not None:
        if not isinstance(happy, list) or not all(isinstance(item, str) for item in happy):
            raise ModelError("happy_path must be a list of action names.")
        happy_path_steps(model)  # raises ModelError when the path does not follow the model

    warnings: list[str] = []
    graph = build_graph(model)
    unreachable = [state for state in states if not nx.has_path(graph, initial, state)]
    if unreachable:
        warnings.append(
            "Unreachable from initial_state (their invalid-transition cases are skipped): "
            + ", ".join(unreachable)
        )
    return warnings


def build_graph(model: dict[str, Any]) -> nx.DiGraph:
    graph = nx.DiGraph()
    graph.add_nodes_from(model["states"])
    for transition in model["valid_transitions"]:
        source, target, action = transition["from"], transition["to"], transition["action"]
        if graph.has_edge(source, target):
            graph.edges[source, target]["actions"].append(action)
        else:
            graph.add_edge(source, target, action=action, actions=[action])
    return graph


def transition_table(model: dict[str, Any]) -> dict[tuple[str, str], str]:
    return {(t["from"], t["action"]): t["to"] for t in model["valid_transitions"]}


def invalid_pairs(model: dict[str, Any]) -> list[tuple[str, str]]:
    """Every (state, action) pair the model does not allow, in a stable order."""
    allowed = transition_table(model)
    return [
        (state, action)
        for state in model["states"]
        for action in model["actions"]
        if (state, action) not in allowed
    ]


def setup_route(model: dict[str, Any], target: str) -> list[str] | None:
    """Actions that take a fresh record from initial_state to ``target`` (None if unreachable)."""
    graph = build_graph(model)
    try:
        states = nx.shortest_path(graph, model["initial_state"], target)
    except nx.NetworkXNoPath:
        return None
    return [graph.edges[source, nxt]["action"] for source, nxt in zip(states, states[1:])]


def happy_path_steps(model: dict[str, Any]) -> list[tuple[str, str]]:
    """The happy path as (action, expected_state) pairs.

    Uses ``happy_path`` when present. Otherwise follows the only outgoing
    transition of each state, and refuses to guess when a state branches.
    """
    table = transition_table(model)
    current = model["initial_state"]
    steps: list[tuple[str, str]] = []

    explicit = model.get("happy_path")
    if explicit is not None:
        for action in explicit:
            if (current, action) not in table:
                raise ModelError(
                    f"happy_path action '{action}' is not allowed from state '{current}'."
                )
            current = table[(current, action)]
            steps.append((action, current))
        return steps

    visited: set[str] = set()
    while current not in visited:
        visited.add(current)
        outgoing = [t for t in model["valid_transitions"] if t["from"] == current]
        if not outgoing:
            break
        if len(outgoing) > 1:
            names = ", ".join(t["action"] for t in outgoing)
            raise ModelError(
                f"State '{current}' has several outgoing actions ({names}). "
                "Set 'happy_path' in the model to choose the path."
            )
        steps.append((outgoing[0]["action"], outgoing[0]["to"]))
        current = outgoing[0]["to"]
    return steps
