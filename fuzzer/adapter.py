"""HTTP adapter: maps model actions onto real HTTP requests, safely."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from . import config

ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_ENV_REFERENCE = re.compile(r"\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}")


class AdapterError(ValueError):
    """The adapter settings or a response from the target are unusable."""


class TargetNotAllowed(PermissionError):
    """The target host is not on the allow-list."""


# --- target safety ---------------------------------------------------------


def ensure_target_allowed(url: str) -> None:
    parts = urlsplit(str(url))
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise AdapterError(f"Target must be an http(s) URL with a host: {url}")
    allowed = config.allowed_target_hosts()
    if "*" in allowed:
        return
    if parts.hostname.lower() not in allowed:
        raise TargetNotAllowed(
            f"Host '{parts.hostname}' is not allowed. Add it to FUZZER_ALLOWED_HOSTS "
            f"(currently: {', '.join(sorted(allowed))}) if you own the target and want to test it."
        )


def join_url(base_url: str, path: str) -> str:
    """Join by concatenation, so a path can never redirect the request to another host."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise AdapterError(f"Request path must start with '/': {path!r}")
    if path.startswith("//") or "\\" in path:
        raise AdapterError(f"Request path is not allowed: {path!r}")
    url = base_url.rstrip("/") + path
    base, joined = urlsplit(base_url), urlsplit(url)
    if (base.scheme, base.netloc) != (joined.scheme, joined.netloc):
        raise AdapterError(f"Request path leaves the target host: {path!r}")
    return url


# --- placeholders, headers, JSON pointers -----------------------------------


def format_request(value: Any, context: dict[str, Any], *, quote_values: bool = False) -> Any:
    """Replace ``{name}`` placeholders that exist in ``context``.

    Unknown placeholders and any other braces are left untouched, so JSON
    bodies that contain braces never crash the run.
    """
    if isinstance(value, str):

        def substitute(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in context:
                return match.group(0)
            text = str(context[name])
            return quote(text, safe="") if quote_values else text

        return _PLACEHOLDER.sub(substitute, value)
    if isinstance(value, list):
        return [format_request(item, context, quote_values=quote_values) for item in value]
    if isinstance(value, dict):
        return {key: format_request(item, context, quote_values=quote_values) for key, item in value.items()}
    return value


def resolve_headers(adapter: dict[str, Any]) -> dict[str, str]:
    """Expand ``${ENV:NAME}`` so secrets live in the environment, never in the JSON file."""
    headers: dict[str, str] = {}
    for key, value in (adapter.get("headers") or {}).items():

        def substitute(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in os.environ:
                raise AdapterError(f"Environment variable {name} (used in header '{key}') is not set.")
            return os.environ[name]

        headers[str(key)] = _ENV_REFERENCE.sub(substitute, str(value))
    return headers


def pointer_value(value: Any, pointer: str) -> Any:
    """Resolve an RFC 6901 JSON pointer."""
    if pointer == "":
        return value
    if not pointer.startswith("/"):
        raise AdapterError(f"JSON pointer must start with '/': {pointer!r}")
    current = value
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        try:
            current = current[int(part)] if isinstance(current, list) else current[part]
        except (KeyError, IndexError, ValueError, TypeError):
            raise AdapterError(f"JSON pointer {pointer!r} was not found in the response.") from None
    return current


# --- validation ----------------------------------------------------------------


def _check_request(name: str, request: Any) -> None:
    if not isinstance(request, dict):
        raise AdapterError(f"'{name}' must be an object with method and path.")
    method = str(request.get("method", "")).upper()
    if method not in ALLOWED_METHODS:
        raise AdapterError(f"'{name}' has an unsupported method: {request.get('method')!r}.")
    path = request.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        raise AdapterError(f"'{name}' path must start with '/'.")


def validate_adapter(adapter: dict[str, Any], model: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(adapter, dict):
        raise AdapterError("The adapter must be a JSON object.")
    for key in ("base_url", "create", "id_pointer", "state", "state_pointer", "actions"):
        if key not in adapter:
            raise AdapterError(f"The adapter is missing '{key}'.")
    ensure_target_allowed(adapter["base_url"])
    _check_request("create", adapter["create"])
    _check_request("state", adapter["state"])
    if adapter.get("cleanup") is not None:
        _check_request("cleanup", adapter["cleanup"])
    if not isinstance(adapter["actions"], dict):
        raise AdapterError("'actions' must map each action name to a request.")
    for name, request in adapter["actions"].items():
        _check_request(f"actions.{name}", request)
    if model is not None:
        missing = [action for action in model["actions"] if action not in adapter["actions"]]
        if missing:
            raise AdapterError("No HTTP request is configured for action(s): " + ", ".join(missing))

    statuses = adapter.get("rejected_statuses", list(config.DEFAULT_REJECTED_STATUSES))
    if (
        not isinstance(statuses, list)
        or not statuses
        or not all(isinstance(code, int) and 400 <= code < 500 for code in statuses)
    ):
        raise AdapterError("rejected_statuses must be a non-empty list of 4xx status codes.")
    timeout = adapter.get("timeout", config.DEFAULT_TIMEOUT_SECONDS)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 120:
        raise AdapterError("timeout must be a number of seconds between 0 and 120.")
    if adapter.get("headers") is not None and not isinstance(adapter["headers"], dict):
        raise AdapterError("headers must be an object.")
    return adapter


def rejected_statuses(adapter: dict[str, Any]) -> set[int]:
    return set(adapter.get("rejected_statuses", config.DEFAULT_REJECTED_STATUSES))


# --- requests ---------------------------------------------------------------------


async def send(
    client: httpx.AsyncClient,
    adapter: dict[str, Any],
    request: dict[str, Any],
    context: dict[str, Any],
) -> httpx.Response:
    path = format_request(request["path"], context, quote_values=True)
    url = join_url(str(adapter["base_url"]), path)
    ensure_target_allowed(url)
    body = format_request(request.get("body"), context)
    return await client.request(
        request["method"].upper(), url, json=body, headers=resolve_headers(adapter)
    )


async def create_record(client: httpx.AsyncClient, adapter: dict[str, Any], context: dict[str, Any]) -> None:
    response = await send(client, adapter, adapter["create"], context)
    response.raise_for_status()
    context["id"] = pointer_value(_json(response), adapter["id_pointer"])


async def read_state(client: httpx.AsyncClient, adapter: dict[str, Any], context: dict[str, Any]) -> Any:
    response = await send(client, adapter, adapter["state"], context)
    response.raise_for_status()
    return pointer_value(_json(response), adapter["state_pointer"])


async def cleanup_record(
    client: httpx.AsyncClient, adapter: dict[str, Any], context: dict[str, Any]
) -> str | None:
    """Remove the test record. Returns an error message, or None when it is gone."""
    cleanup = adapter.get("cleanup")
    if not cleanup or "id" not in context:
        return None
    try:
        response = await send(client, adapter, cleanup, context)
    except (httpx.HTTPError, AdapterError) as exc:
        return str(exc)
    if response.status_code >= 400 and response.status_code != 404:
        return f"HTTP {response.status_code}"
    return None


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise AdapterError(f"Response from {response.request.url.path} was not JSON.") from None
