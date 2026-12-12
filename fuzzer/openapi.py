"""OpenAPI analysis: lists every operation, but only ever sends GET requests."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any, Callable

import httpx
import yaml

from .adapter import AdapterError, join_url

METHODS = ("get", "post", "put", "patch", "delete")
MAX_OPERATIONS = 500


class SpecError(ValueError):
    """The uploaded document is not a usable OpenAPI specification."""


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def parse_operations(document: str) -> list[dict[str, Any]]:
    try:
        spec = yaml.safe_load(document)
    except (yaml.YAMLError, RecursionError) as exc:
        raise SpecError(f"Invalid OpenAPI document: {exc}") from exc
    paths = spec.get("paths") if isinstance(spec, dict) else None
    if not isinstance(paths, dict):
        raise SpecError("The document must contain a paths object.")

    operations: list[dict[str, Any]] = []
    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if str(method).lower() not in METHODS or not isinstance(operation, dict):
                continue
            parameters = [*_as_list(path_item.get("parameters")), *_as_list(operation.get("parameters"))]
            needs_value = "{" in str(path) or any(
                isinstance(item, dict) and item.get("required") and item.get("in") in {"query", "header", "cookie"}
                for item in parameters
            )
            operations.append(
                {
                    "method": str(method).upper(),
                    "path": str(path),
                    "operationId": operation.get("operationId", ""),
                    "summary": operation.get("summary", ""),
                    "requires_auth": bool(operation.get("security", spec.get("security"))),
                    "_needs_values": needs_value,
                }
            )
    if len(operations) > MAX_OPERATIONS:
        raise SpecError(f"The specification has {len(operations)} operations; the limit is {MAX_OPERATIONS}.")
    return operations


async def analyze_spec(
    document: str,
    base_url: str,
    concurrency: int,
    client_factory: Callable[[], httpx.AsyncClient],
) -> dict[str, Any]:
    operations = parse_operations(document)
    semaphore = asyncio.Semaphore(concurrency)

    async with client_factory() as client:

        async def probe(operation: dict[str, Any]) -> dict[str, Any]:
            needs_values = operation.pop("_needs_values")
            try:
                url = join_url(base_url, operation["path"])
            except AdapterError as exc:
                return {**operation, "status": "INVALID_PATH", "detail": str(exc)}
            if operation["method"] != "GET":
                return {
                    **operation,
                    "url": url,
                    "status": "NOT_RUN",
                    "detail": "Listed only. No state-changing request was sent.",
                }
            if needs_values:
                return {
                    **operation,
                    "url": url,
                    "status": "NEEDS_PARAMETERS",
                    "detail": "This operation needs path, query, header or cookie values from OpenAPI.",
                }
            async with semaphore:
                try:
                    response = await client.get(url)
                except httpx.HTTPError as exc:
                    return {**operation, "url": url, "status": "REQUEST_ERROR", "detail": str(exc)}
            result = {**operation, "url": url, "status": "RESPONDED", "http_status": response.status_code}
            if operation["requires_auth"] and response.status_code in {401, 403}:
                result["detail"] = "Requires authentication, which the analyzer does not send."
            return result

        results = await asyncio.gather(*(probe(operation) for operation in operations))

    return {
        "test_id": "openapi-analysis",
        "base_url": base_url,
        "operation_count": len(operations),
        "executed_methods": ["GET"],
        "summary": dict(Counter(item["status"] for item in results)),
        "results": results,
    }
