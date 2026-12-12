"""A tiny local task API to practise on.

It obeys the model in model.json. For demos, it can be started with deliberate
bugs so you can watch the fuzzer catch them:

    DEMO_BUGS=complete_from_new uvicorn demo_target:app --port 8001

Windows PowerShell:

    $env:DEMO_BUGS = "complete_from_new"
    python -m uvicorn demo_target:app --port 8001

Available bugs (comma-separated):

    start_noop          start answers 200 but the task stays NEW
    complete_from_new   complete works from NEW and jumps straight to DONE
    restart_done        start reopens a DONE task
    silent_ignore       forbidden actions answer 200 and change nothing
    error_500           forbidden actions crash with HTTP 500
    not_found_on_invalid  forbidden actions answer 404 instead of 409
"""

from __future__ import annotations

import os
from itertools import count

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

KNOWN_BUGS = {
    "start_noop",
    "complete_from_new",
    "restart_done",
    "silent_ignore",
    "error_500",
    "not_found_on_invalid",
}


class TaskInput(BaseModel):
    title: str


def create_app(bugs: frozenset[str] | set[str] = frozenset()) -> FastAPI:
    unknown = set(bugs) - KNOWN_BUGS
    if unknown:
        raise ValueError(f"Unknown demo bug(s): {', '.join(sorted(unknown))}")

    app = FastAPI(title="Practice Tasks API", version="1.0.0")
    tasks: dict[int, dict] = {}
    next_id = count(1)
    app.state.tasks = tasks
    app.state.bugs = set(bugs)

    def get_or_404(task_id: int) -> dict:
        task = tasks.get(task_id)
        if task is None:
            raise HTTPException(404, "Task not found")
        return task

    def refuse(message: str):
        """How the API answers a transition the model forbids."""
        if "error_500" in bugs:
            raise HTTPException(500, "Internal error")
        if "not_found_on_invalid" in bugs:
            raise HTTPException(404, message)
        raise HTTPException(409, message)

    @app.get("/health", tags=["System"])
    async def health():
        return {"status": "ok", "bugs": sorted(bugs)}

    @app.get("/tasks", tags=["Tasks"])
    async def list_tasks():
        return list(tasks.values())

    @app.post("/tasks", tags=["Tasks"], status_code=201)
    async def create_task(payload: TaskInput):
        task_id = next(next_id)
        task = {"id": task_id, "title": payload.title, "status": "NEW"}
        tasks[task_id] = task
        return task

    @app.get("/tasks/{task_id}", tags=["Tasks"])
    async def get_task(task_id: int):
        return get_or_404(task_id)

    @app.delete("/tasks/{task_id}", tags=["Tasks"])
    async def delete_task(task_id: int):
        get_or_404(task_id)
        del tasks[task_id]
        return {"deleted": task_id}

    @app.post("/tasks/{task_id}/start", tags=["Transitions"])
    async def start_task(task_id: int):
        task = get_or_404(task_id)
        if task["status"] == "NEW":
            if "start_noop" not in bugs:
                task["status"] = "IN_PROGRESS"
            return task
        if task["status"] == "DONE" and "restart_done" in bugs:
            task["status"] = "IN_PROGRESS"
            return task
        if "silent_ignore" in bugs:
            return task
        refuse("Task can only start from NEW")

    @app.post("/tasks/{task_id}/complete", tags=["Transitions"])
    async def complete_task(task_id: int):
        task = get_or_404(task_id)
        if task["status"] == "IN_PROGRESS":
            task["status"] = "DONE"
            return task
        if task["status"] == "NEW" and "complete_from_new" in bugs:
            task["status"] = "DONE"
            return task
        if "silent_ignore" in bugs:
            return task
        refuse("Task can only complete from IN_PROGRESS")

    return app


app = create_app({name.strip() for name in os.environ.get("DEMO_BUGS", "").split(",") if name.strip()})
