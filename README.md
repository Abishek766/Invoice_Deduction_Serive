# Invoice Deduction Service (Service 2)

Independent FastAPI microservice that receives extracted invoice data plus a
`missing_fields` list from the Invoice Processing Service (Service 1), selects
detection tools with a Groq-driven LLM agent, executes them through a LangGraph
workflow, and streams progress plus the final result over Server-Sent Events.

Responsibilities in one line each:

- **Groq LLM agent** (`src/agent/tool_selector.py` + `src/clients/groq_client.py`)
  — decides which tools run and in what order.
- **LangGraph** (`src/agent/graph.py`) — executes the selected workflow, holds
  shared state, runs independent Stage 3 tools in parallel.
- **Detection tools** (`src/tools/`) — vendor identification, PO identification,
  tax deduction, total amount deduction, invoice validation.
- **Repositories** (`src/repository/`) — read-only JSON-file access to vendors /
  purchase orders / PO items; append-only logs. No database is used.
- **FastAPI** (`src/api/routes/deduction.py`) — `POST /Deduction` SSE endpoint;
  emits the single final SSE event after the graph run completes.

## Run

```bash
cp .env.example .env        # fill GROQ_API_KEY
pip install -r requirements.txt
uvicorn src.main:app --reload
```

Swagger UI: http://127.0.0.1:8000/docs

## Contract summary

- Request: `POST /Deduction` with `{request_id, missing_fields, extracted_document, available_context}`.
- The endpoint returns HTTP 200 once the SSE stream opens; HTTP 400 only for
  pre-stream validation failures.
- Progress events: `{"event": "tool_started"|"tool_completed", "tool": ...}`.
- Terminal event: `{"event": "final", "stream_status": "stream_completed"|"stream_failed", "decision": "completed"|"human_review"|"rejected"|null, "result": {...}}`.
- Business outcomes (`human_review`, `rejected`) travel inside the final SSE
  event — they are never HTTP error codes.

## Configuration

`config/thresholds.json` holds identification/variance thresholds, the reference
tax rate, eligible PO statuses, and the allowed-vendor list (consumed by Service 1).

`src/prompts/*.txt` hold the LLM prompt text (tool selection, PO ranking); they
are loaded by `src/prompts/loader.py`.

## Tests

```bash
pytest
```
