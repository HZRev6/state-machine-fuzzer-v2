# State Machine Logic Fuzzer

Describe your system's states once in `model.json`. The fuzzer then checks, over HTTP, that the real system

1. follows the allowed path and reports the **first difference** between expected and actual state,
2. **rejects every forbidden action** (with a 4xx code) and keeps its state unchanged,
3. survives **seeded random action sequences**, and gives the shortest sequence that reproduces a failure.

It can also list the operations of an OpenAPI file, sending only safe `GET` requests.

Built with FastAPI, NetworkX, async HTTPX and Cytoscape.js (bundled, no CDN). Python 3.10 or newer.

## Quick start

Windows (PowerShell), from the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

macOS / Linux:

```bash
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
```

Start the tool in one terminal and the practice API in another:

```bash
python -m uvicorn main:app --port 8000          # the fuzzer      -> http://127.0.0.1:8000
python -m uvicorn demo_target:app --port 8001   # practice target -> http://127.0.0.1:8001/docs
```

Open `http://127.0.0.1:8000`, press **Run happy path**, then **Test invalid API actions** and **Run random sequences**.
The practice tasks live in memory and reset when the practice API restarts.

## Watch it catch a bug

Start the practice API with a deliberate bug, then run the checks again:

```powershell
$env:DEMO_BUGS = "complete_from_new"
python -m uvicorn demo_target:app --port 8001
```

```bash
DEMO_BUGS=complete_from_new python -m uvicorn demo_target:app --port 8001
```

| `DEMO_BUGS` value      | What the bug does                                   | Caught by                                           |
| ---------------------- | --------------------------------------------------- | --------------------------------------------------- |
| `start_noop`           | `start` answers 200 but the task stays `NEW`        | Happy path: first mismatch at step 1                |
| `complete_from_new`    | `complete` works from `NEW` and jumps to `DONE`     | Invalid transitions, random sequences               |
| `restart_done`         | `start` reopens a `DONE` task                       | Invalid transitions, random sequences               |
| `silent_ignore`        | forbidden actions answer 200 and change nothing    | Invalid transitions, random sequences               |
| `error_500`            | forbidden actions crash with HTTP 500               | Invalid transitions, random sequences               |
| `not_found_on_invalid` | forbidden actions answer 404 instead of 409         | Reported as `ERROR`, not `PASS`                     |

Sample reports are in `examples/`.

## Using it on your own API

1. Edit `model.json` with your states, actions and allowed transitions.
2. Edit `http_adapter.json` (or use the **Application connection** panel) to map each action onto a request.
3. Add your host to `FUZZER_ALLOWED_HOSTS` if it is not local.

### `model.json`

```json
{
  "initial_state": "NEW",
  "states": ["NEW", "IN_PROGRESS", "DONE"],
  "actions": ["start", "complete"],
  "valid_transitions": [
    {"from": "NEW", "action": "start", "to": "IN_PROGRESS"},
    {"from": "IN_PROGRESS", "action": "complete", "to": "DONE"}
  ],
  "happy_path": ["start", "complete"]
}
```

`happy_path` is optional. Without it the happy path follows the only outgoing action of each state, and the tool asks
you to set `happy_path` if a state branches, instead of guessing. States that cannot be reached from `initial_state`
are reported as warnings and their invalid-transition cases are skipped.

### `http_adapter.json`

| Field               | Required | Meaning                                                                                      |
| ------------------- | -------- | -------------------------------------------------------------------------------------------- |
| `base_url`          | yes      | Where the target runs. The host must be allowed (see Safety).                                |
| `create`            | yes      | Request that creates a test record.                                                          |
| `id_pointer`        | yes      | JSON pointer to the new record's id in the `create` response.                                |
| `state`             | yes      | Request that reads the record. `{id}` is replaced by the id.                                 |
| `state_pointer`     | yes      | JSON pointer to the state in that response.                                                  |
| `actions`           | yes      | One request per action in the model.                                                         |
| `cleanup`           | no       | Request that deletes the test record after every check. Strongly recommended.                |
| `rejected_statuses` | no       | Status codes that count as a proper rejection. Default `[400, 409, 422]`.                    |
| `headers`           | no       | Extra headers. Write secrets as `${ENV:NAME}` so they stay in your environment, not the file. |
| `timeout`           | no       | Seconds per request, up to 120. Default 10.                                                  |

A request is `{"method": "POST", "path": "/tasks/{id}/start", "body": null}`. Paths must start with `/`.
Only `{name}` placeholders that exist are replaced; any other braces are sent as written.

How a forbidden action is judged:

| Server answer                           | Result  |
| --------------------------------------- | ------- |
| a `rejected_statuses` code, state kept  | `PASS`  |
| 2xx (accepted)                          | `FAIL`  |
| a rejection code but the state changed  | `FAIL`  |
| 5xx                                     | `FAIL`  |
| any other code (404, 401, 3xx ...)      | `ERROR` — usually a wrong path, missing login or wrong setup, not a real rejection |

## Reports

Every run writes `reports/<test_id>-<run_id>.json` (the newest 100 are kept) and refreshes `reports/report.json`
(`reports/openapi_report.json` for OpenAPI). Statuses: `PASS`, `FAIL`, `ERROR`, `EXECUTION_ERROR`, `SKIPPED`,
`NO_CASES`. A failing happy path contains `first_mismatch`; a failing random run contains `first_failing_sequence`
and, per sequence, `minimal_reproducer`.

## Safety

The tool sends write requests (`POST`, `DELETE`) to your target, so it is guarded:

- **Allowed targets only.** Requests go to `127.0.0.1`, `localhost` and `::1` unless you set
  `FUZZER_ALLOWED_HOSTS` (comma-separated; `*` allows any host, so use it only for hosts you own).
- **Request paths cannot leave the target.** `http://other.host/x` or `//other.host/x` as a path is refused, redirects are
  never followed, and ids are URL-quoted.
- **Other web pages cannot drive the tool.** The API answers only to the host names in `FUZZER_UI_HOSTS`
  (default localhost) and refuses cross-site `POST`/`PUT`, so a page open in your browser cannot start runs.
- **OpenAPI analysis sends `GET` only**, skips operations that need parameters, and lists the rest without running them.
- The page ships with a Content-Security-Policy, escapes everything it displays, and bundles its one script.

Run the tool on your own machine. If you expose it on a network, set `FUZZER_UI_HOSTS` deliberately and add your own
authentication in front of it.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

The suite runs the checks in-process against the practice API, with and without each deliberate bug, so a regression
in the fuzzer itself shows up as a failing test.

## Layout

```
main.py              entry point (uvicorn main:app)
fuzzer/model.py      validation, graph analysis, happy path, setup routes
fuzzer/adapter.py    HTTP mapping, URL safety, placeholders, headers
fuzzer/runners.py    happy path, invalid transitions, random sequences, plan
fuzzer/openapi.py    OpenAPI analysis
fuzzer/reports.py    atomic report writing and pruning
fuzzer/api.py        FastAPI routes and request guards
demo_target.py       practice API with optional deliberate bugs
public/              web page (bundled Cytoscape in public/vendor)
tests/               pytest suite
```

## Current limits

- The OpenAPI analyzer does not authenticate. For `GET` it does not fill in parameters.
- The adapter does not log in by itself. Use `headers` with `${ENV:NAME}` for a token, or point it at a test account.
