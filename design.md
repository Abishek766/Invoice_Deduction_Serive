# Design Document — Invoice Deduction Service

## Overview

The Invoice Deduction Service is an independent FastAPI microservice (Service 2) in a two-service invoice-processing architecture. Its sole responsibility is to receive extracted invoice data and a list of missing fields from Service 1 (the Invoice Processing Service), determine which tools to run, execute them in the correct dependency order, stream progress via Server-Sent Events (SSE), and return structured detection results with confidence scores.

Orchestration is handled by **[LangGraph](https://langchain-ai.github.io/langgraph/)**, which manages the conditional, state-driven tool execution graph. The LLM (Groq) selects which tools are needed; LangGraph routes execution through the graph based on that selection and enforces dependency rules via conditional edges. All business data is stored in and read from a local `data/` directory using JSON flat files. Configuration is loaded from `config/thresholds.json`. No traditional database is used. All LLM calls go exclusively through the [Groq API](https://console.groq.com).

### Design Goals

- **Independence**: the service starts, runs, and is tested without Service 1.
- **Correctness**: every field decision is driven by configurable thresholds, not hardcoded values.
- **Observability**: every Groq call and every handled error produces a structured log entry.
- **Resilience**: a single tool failure does not abort the entire request.
- **Layered separation**: API → Agent/Orchestration → Tools → Data Access → Config, with no layer skipping another.

---

## Architecture

### Component Overview

```mermaid
graph TD
    Client["Invoice Processing Service (Service 1)"]

    subgraph DeductionService["Deduction Service"]
        API["API Layer\n(FastAPI Router + SSE)"]
        LG["LangGraph\n(StateGraph — orchestration)"]
        AgentNode["Agent Node\n(Groq tool-selection)"]
        DepNode["Dependency Validation Node\n(field coverage + ordering)"]
        VT["Stage 1: Vendor Tool Node\n(sequential)"]
        PT["Stage 2: PO Tool Node\n(sequential)"]
        TaxT["Stage 3: Tax Tool Node\n(parallel)"]
        TotalT["Stage 3: Total Amount Tool Node\n(parallel)"]
        InvValNode["Stage 3: Invoice Validation Node\n(parallel)"]
        FinalNode["Final Node\n(aggregate + threshold decision)"]
        DAL["Data Access Layer\n(JSON file helpers)"]
        Config["Config Layer\n(thresholds.json loader)"]
        Logging["Logging Helpers\n(llm_logs, error_logs)"]
    end

    Groq["Groq API\n(LLM inference)"]

    DataFiles["data/\n  vendors.json\n  purchase_orders.json\n  purchase_order_items.json\n  llm_logs.json\n  error_logs.json"]

    ConfigFile["config/thresholds.json"]

    Client -->|POST /Deduction + SSE stream| API
    API --> LG
    LG --> AgentNode
    AgentNode -->|Groq tool-calling| Groq
    AgentNode --> DepNode
    DepNode -->|always sequential| VT
    VT -->|always sequential| PT
    PT -->|Send API — parallel| TaxT
    PT -->|Send API — parallel| TotalT
    PT -->|Send API — parallel| InvValNode
    TaxT --> FinalNode
    TotalT --> FinalNode
    InvValNode --> FinalNode
    VT --> DAL
    PT --> DAL
    TaxT --> DAL
    TotalT --> DAL
    InvValNode --> DAL
    LG --> Logging
    DAL --> DataFiles
    Logging --> DataFiles
    Config --> ConfigFile
    API --> Config
    LG --> Config
```

### Request Flow (happy path)

The endpoint always returns **HTTP 200** when the SSE stream is successfully opened. The business decision (`completed`, `human_review`, or `rejected`) is carried inside the final SSE event, not in the HTTP status code. HTTP error codes (400, 500) are only used for failures that occur **before** the stream starts.

```mermaid
sequenceDiagram
    participant S1 as Service 1
    participant API as API Layer
    participant LG as LangGraph
    participant Groq as Groq API
    participant Tools as Tool Layer
    participant DAL as Data Access Layer
    participant SSE as SSE Stream

    S1->>API: POST /Deduction {request_id, missing_fields, extracted_document}
    API->>API: Pydantic v2 validation
    note over API: Validation failure → HTTP 400 (before stream opens)
    API->>Config: load thresholds
    note over API: Config error → HTTP 500 (before stream opens)
    API->>SSE: open stream → HTTP 200 (stream established)
    API->>LG: compile_and_run_graph(request, thresholds)

    LG->>Groq: tool-selection call (extracted_document + missing_fields + available_context)
    note over LG: Invoice content treated as untrusted data, not instructions
    Groq-->>LG: selected tools + proposed execution order
    LG->>LG: dependency validation node — enforce vendor-before-PO rule

    loop For each tool node dispatched by LangGraph
        LG->>SSE: emit {event: "tool_started", tool: "..."}
        LG->>Tools: execute tool node (reads LangGraph state)
        Tools->>DAL: read relevant JSON files
        DAL-->>Tools: records
        Tools-->>LG: ToolResult written to graph state
        LG->>SSE: emit {event: "tool_completed", tool: "..."}
        LG->>Groq: (if needed) LLM reasoning call with tool output
        Groq-->>LG: refined result / next-tool context
        LG->>Logging: write llm_log entry
    end

    LG->>LG: final node — aggregate results, apply thresholds
    LG-->>API: DeductionResult
    API->>Logging: write error_log if any tool failed
    API->>SSE: emit final event {event: "final", stream_status: "stream_completed", decision: "completed"|"human_review"|"rejected", result: {...}}
    API->>SSE: close stream
```

### Dependency Ordering Rule

The graph enforces execution in three strict stages. Each stage must complete before the next begins:

- **Stage 1 — Vendor Tool**: resolves the vendor and produces the **complete verified vendor record**. Skipped (no-op) only when a complete verified vendor record is already present in `available_context.vendor`.
- **Stage 2 — PO Tool**: requires the vendor record from Stage 1 (or `available_context.vendor`). Identifies the PO by cosine similarity and Groq selection, applies the status gate, and writes the verified `po_number` and its `status` to state. Skipped (no-op) when **verified PO context** is already present in `available_context.po_context` — the skip includes the status gate, since pre-supplied context is trusted.
- **Stage 3 — Tax, Total Amount, Invoice Validation (parallel)**: Tax and Total need PO context (`remaining_balance` as ceiling, PO line items as comparison target) from Stage 2. Invoice Validation needs only the vendor's authorised representative list from Stage 1 — it does not require PO context. All three nodes are dispatched in parallel via LangGraph's Send API once their respective dependencies are satisfied. Because Stage 2 always follows Stage 1, dispatching all three after Stage 2 is the simplest correct topology; Invoice Validation will simply find its vendor data already in state.

A raw `vendor_name` string in `extracted_document` is not sufficient to skip Stage 1. Only a complete verified vendor record supplied in `available_context.vendor` permits Stage 1 to be skipped.

---

## Folder / Project Structure

The structure below is the canonical implementation layout — a single structure, so module paths, the config file location, and the agent package name are unambiguous. It maps directly to the architecture responsibility boundaries: `api/` handles HTTP, `agent/` handles LLM selection plus LangGraph orchestration, `tools/` contains business logic, `data_access/` handles all data retrieval, `config/` holds thresholds, and `schemas/` defines all Pydantic models.

**Canonical layout**:

```
invoice-deduction-service/
├── src/
│   ├── __init__.py
│   ├── main.py                    # FastAPI app factory, lifespan events
│   ├── api/
│   │   ├── __init__.py
│   │   └── routes/
│   │       ├── __init__.py
│   │       └── deduction.py       # POST /Deduction router + SSE handler
│   ├── agent/
│   │   ├── __init__.py
│   │   ├── graph.py               # LangGraph StateGraph definition — nodes + edges
│   │   ├── state.py               # DeductionState (TypedDict) — shared graph state
│   │   ├── nodes/
│   │   │   ├── __init__.py
│   │   │   ├── agent_node.py      # Groq tool-selection node
│   │   │   ├── dependency_node.py # Validates tool names; classifies unsupported fields; stages plan
│   │   │   └── final_node.py      # Aggregates results, applies thresholds, builds DeductionResult
│   │   └── tool_selector.py       # LLM selection logic: prompt assembly from registry, response parsing, name validation
│   ├── prompts/
│   │   ├── __init__.py
│   │   ├── loader.py             # Loads templates once; render() substitutes placeholders
│   │   ├── tool_selection.txt    # System prompt for tool selection (delimited data-block instructions)
│   │   └── po_ranking.txt        # System prompt for final PO candidate selection
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── base.py                # BaseTool abstract class
│   │   ├── vendor_tool.py         # Vendor Identification
│   │   ├── po_tool.py             # PO Identification
│   │   ├── tax_tool.py            # Tax Deduction
│   │   ├── total_tool.py          # Total Amount Deduction
│   │   └── invoice_validation_tool.py  # Invoice date / number / signature checks
│   ├── repository/
│   │   ├── __init__.py
│   │   ├── vendor_repository.py         # Read vendors.json
│   │   ├── po_repository.py             # Read purchase_orders.json + purchase_order_items.json
│   │   └── log_repository.py            # Append to llm_logs.json and error_logs.json
│   ├── clients/
│   │   ├── __init__.py
│   │   └── groq_client.py         # External Groq API integration: SDK client, API key, timeout, invocation, token-usage extraction
│   ├── config/
│   │   ├── __init__.py
│   │   └── settings.py            # ThresholdConfig loader (Pydantic v2 BaseSettings)
│   ├── schemas/
│   │   ├── __init__.py
│   │   ├── request.py             # DeductionRequest
│   │   ├── response.py            # DeductionSuccess, DeductionBusinessOutcome, ErrorResponse
│   │   ├── tool_result.py         # ToolResult, DetectedFieldResult
│   │   └── log_entry.py           # LLMLogEntry, ErrorLogEntry
│   └── utils/
│       ├── __init__.py
│       ├── similarity.py          # Semantic similarity helpers (cosine / embedding)
│       └── sse.py                 # SSE event formatting helpers
├── config/
│   └── thresholds.json            # All configurable thresholds + allowed vendors
├── data/
│   ├── vendors.json
│   ├── purchase_orders.json
│   ├── purchase_order_items.json
│   ├── llm_logs.json              # Created on first write if absent
│   └── error_logs.json            # Created on first write if absent
├── tests/
│   ├── __init__.py
│   ├── conftest.py                # Shared fixtures, mock data, app client
│   ├── unit/
│   │   ├── test_vendor_tool.py
│   │   ├── test_po_tool.py
│   │   ├── test_tax_tool.py
│   │   ├── test_total_tool.py
│   │   ├── test_tool_selector.py
│   │   ├── test_groq_client.py
│   │   ├── test_prompts_loader.py
│   │   ├── test_threshold_decisions.py
│   │   └── test_log_repository.py
│   └── integration/
│       ├── test_deduction_endpoint.py
│       └── test_sse_stream.py
├── .env.example
├── .gitignore
├── pyproject.toml                 # Dependencies + tool config
├── README.md
└── requirements.txt               # Pinned versions
```

---

## Components and Interfaces

### Business Logic Separation

Each detection workflow is implemented as an independent, reusable Python module inside `src/tools/`. Business rules, database operations, calculations, semantic matching, and threshold evaluations reside within their respective tool modules — not inside the LLM agent or LangGraph nodes.

**Responsibility boundaries:**

| Component | Responsibility |
|---|---|
| **Groq LLM Agent** (`src/agent/tool_selector.py` + `src/clients/groq_client.py`) | Analyses extracted invoice data, `missing_fields`, `available_context`, and each tool's declared prerequisites. Decides which tools are needed and in what order, including whether PO Identification must precede Tax/Total when no verified PO exists. Returns the ordered execution sequence to LangGraph. Selection logic and LLM-output parsing live in `tool_selector.py`; the actual external invocation belongs to `src/clients/groq_client.py`. |
| **LangGraph** (`src/agent/graph.py`) | Executes the LLM-selected workflow. Maintains `DeductionState` throughout execution; passes tool outputs to subsequent tools through shared state; handles tool execution failures; runs independent Stage 3 tools in parallel; aggregates results in `final_node`. Does not independently select or add tools. |
| **Detection Tools** (`src/tools/`) | Perform their specific identification or validation task. Each tool reads the inputs it needs from shared graph state, calls the data access layer, applies configured thresholds, and writes its result back to state. |
| **Repositories** (`src/repository/`) | Read-only access to vendor, PO, and PO item records; append-only access to the log files. Business-record mutation never happens in this service — post-approval PO updates belong to Service 1. |
| **FastAPI** (`src/api/`) | Handle API request validation and response serialization; expose the SSE stream to Service 1. |

LangGraph nodes invoke the tool modules and manage state transitions. The LLM selects which tools to run; it does not make threshold decisions, compute variances, or perform direct data lookups.

---

### API Layer (`src/api/routes/deduction.py`)

The router exposes a single endpoint. The response is a streaming SSE response — the caller reads the stream of events and, at the end, the last event carries the structured JSON result.

```python
# Conceptual interface — not production code
router = APIRouter()

@router.post("/Deduction")
async def deduction_endpoint(
    request: DeductionRequest,
    settings: ThresholdConfig = Depends(get_settings),
) -> StreamingResponse:
    """
    Accepts a DeductionRequest, runs the LangGraph graph, and streams SSE events.
    Always returns HTTP 200 once the stream is established. The business decision
    (completed / human_review / rejected) is carried in the final SSE event's
    'decision' field. HTTP 400 and 500 are only returned for failures that occur
    before the stream opens (validation errors, config errors).
    """
```

**SSE streaming approach:**

FastAPI's `StreamingResponse` with `media_type="text/event-stream"` is used. The endpoint always responds with **HTTP 200** once the stream is opened. HTTP 400 and 500 are only returned for failures that occur before the stream starts (validation failure, config error). The endpoint passes an async generator to `StreamingResponse`. The agent calls a callback function for each stage event; the callback puts formatted SSE strings into an `asyncio.Queue`. The generator reads from the queue and yields to the client.

```
data: {"event": "tool_started", "tool": "vendor_identification", "message": "Vendor Identification started"}\n\n
data: {"event": "tool_completed", "tool": "vendor_identification", "message": "Vendor identified successfully"}\n\n
data: {"event": "final", "stream_status": "stream_completed", "decision": "completed", "result": {...}}\n\n
data: {"event": "final", "stream_status": "stream_completed", "decision": "human_review", "result": {...}}\n\n
data: {"event": "final", "stream_status": "stream_failed", "decision": null, "error": "..."}\n\n
```

The final SSE event carries two distinct fields:
- `stream_status`: always `"stream_completed"` or `"stream_failed"` — indicates whether the SSE stream itself finished cleanly.
- `decision`: the business outcome — `"completed"` (all fields resolved above acceptance threshold), `"human_review"` (one or more fields in human-review band or unresolved), or `"rejected"` (one or more fields below rejection threshold). `null` only when `stream_status` is `"stream_failed"`.

Each SSE message is a JSON object on the `data:` field, terminated with two newlines per the SSE spec.

### Agent / Orchestration Layer (`src/agent/`)

The service uses an LLM-based dynamic tool-selection approach with **LangGraph** as the orchestration framework. The architecture separates three distinct responsibilities:

**LLM Agent — Decision Making** (`src/agent/tool_selector.py`, `src/agent/nodes/agent_node.py`, `src/clients/groq_client.py`, `src/prompts/`)
- Analyse extracted invoice data, `missing_fields`, `available_context`, and each tool's declared input prerequisites.
- Determine which tools are needed and in what order. This includes reasoning about intermediate dependencies: for example, if `tax_amount` is missing but no verified PO exists, the LLM selects PO Identification first because Tax Validation declares PO context as a prerequisite.
- Return the ordered execution sequence to LangGraph.

The LLM must not execute business logic, make threshold decisions, or query the database.

**LangGraph — Workflow Orchestration** (`src/agent/graph.py`, `src/agent/nodes/`)
- Maintain shared workflow state (`DeductionState`) throughout execution.
- Manage conditional routing based on the selected tools.
- Enforce tool dependencies and execution order (Vendor → PO → Stage 3).
- Execute independent Stage 3 tools in parallel when their dependencies are satisfied (via Send API).
- Pass outputs from completed tool nodes to subsequent nodes through shared state.
- Handle workflow errors and tool execution failures.
- Aggregate results in `final_node` before returning the response.

**Detection Tools — Business Logic** (`src/tools/`)
- Implement the actual vendor identification, PO identification, tax calculation, and total amount validation logic.
- Retrieve required business records from the data access layer.
- Apply configured thresholds.
- Return structured `ToolResult` objects to the orchestration layer.

Orchestration is handled by a **LangGraph `StateGraph`**. Groq remains the LLM provider for tool selection and PO candidate ranking. LangGraph replaces the hand-written execution loop with a declarative graph of nodes and conditional edges, giving dynamic routing without manual branching code.

#### LangGraph graph design

The graph is structured in sequential **stages**. Within each stage, nodes that have no dependency on each other are dispatched in parallel using LangGraph's **Send API**. Stages execute in strict order so that every downstream node always has the context it needs.

```
START
  │
  ▼
agent_node                    ← Groq selects required tools; application validates names
  │
  ▼
dependency_node               ← validates tool names, classifies unsupported fields, stages plan
  │
  ▼
[STAGE 1 — sequential]
vendor_tool_node              ← skipped when a complete verified vendor record is in available_context.vendor
  │
  ▼
[STAGE 2 — sequential]
po_tool_node                  ← skipped when trusted verified PO context is in available_context.po_context
  │
  ▼
[STAGE 3 — parallel via Send API]
  ├── tax_tool_node           ← needs PO remaining_balance from Stage 2
  ├── total_tool_node         ← needs PO remaining_balance from Stage 2
  └── invoice_validation_node ← needs vendor record (authorised reps) from Stage 1; does NOT require PO context
  │
  ▼
final_node                    ← aggregates all resolved_fields, applies thresholds, sets decision
  │
  ▼
END
```

**Why sequential stages, not a flat fan-out from `dependency_node`:**

- The PO Tool requires a verified `vendor_id` from the Vendor Tool. Dispatching both in parallel would race.
- Tax, Total, and Invoice Validation all need PO context (`remaining_balance`, PO line items) or vendor data (authorised representative list). Tax and Total need Stage 2; Invoice Validation needs Stage 1. Dispatching any of them before Stage 1 completes would leave vendor data undefined.
- Stages 1 and 2 are individually cheap (data-access lookups + one Groq call each). The parallelism benefit of Stage 3 is real: Tax, Total, and Invoice Validation are independent once PO context exists.

**Skip logic:** If a stage's tool is not in `execution_plan`, its node is a no-op — it passes state through unchanged and the graph moves to the next stage. This keeps the graph topology fixed regardless of which tools are selected.

#### LangGraph Workflow Architecture

The LangGraph workflow contains the following logical stages:

1. **Agent Node** — Uses the Groq LLM to analyse invoice data, `missing_fields`, `available_context`, and each tool's declared prerequisites, then select the required detection tools and their execution order.
2. **Dependency Validation Node** — Validates tool-name availability against the registry, classifies unsupported missing fields as unresolved, and stages the validated plan. It does not select or add tools; ordering derives from the graph's stage topology.
3. **Vendor Identification Node** (Stage 1) — Executes when vendor identification is required and no complete verified vendor record exists in `available_context.vendor`. Skipped (no-op) only when that verified vendor record is present.
4. **PO Identification Node** (Stage 2) — Executes when PO identification is required, using the verified vendor record from Stage 1 (or from `available_context.vendor`). Identifies the PO via cosine similarity and Groq selection, applies the status gate, and returns `{po_number, status}`. Skipped (no-op) when **verified PO context** is present in `available_context.po_context` (keyed by `po_number`, carrying status, line items, and `remaining_balance`) — the skip includes the status gate because pre-supplied context is trusted. A raw `po_number` in `extracted_document` does not satisfy this condition.
5. **Conditional Parallel Execution** (Stage 3) — Tax Deduction and Total Amount Deduction execute in parallel once Stage 2 completes, as both need PO line items and `remaining_balance`. Invoice Validation depends only on Stage 1 (verified vendor record for signatory checking) and does not require PO context; it is dispatched alongside Tax and Total once Stage 2 is done (vendor data is already in state at that point).
6. **Final Result Node** — Aggregates tool results, confidence scores, validation outcomes, and unresolved fields; applies threshold decisions; builds the API response.

**Execution dependencies enforced by the graph:**

| Workflow | Required context |
|---|---|
| Vendor Identification | Available invoice information or PO reference |
| PO Identification | Verified vendor record from Vendor Identification or `available_context.vendor` |
| Tax Deduction | Invoice tax details; verified PO context (`available_context.po_context` or PO loaded by verified `po_number`); reference tax rate from config or the PO record |
| Total Amount Deduction | Invoice amount details; verified PO context (line items, `remaining_balance`) from `available_context.po_context` or PO loaded by verified `po_number` |
| Invoice Validation | Verified vendor record (authorised representative list) from Stage 1 — does not require PO context |

The graph enforces these dependencies through its edge structure and the dependency validation node. An LLM-generated execution order alone is not sufficient — the graph's conditional edges are the authoritative enforcement mechanism.

#### `state.py` — `DeductionState`

The shared state passed through the graph. All nodes read from and write to this object.

```python
# state.py — reducers make parallel Stage 3 writes safe; without them LangGraph
# raises InvalidUpdateError when multiple Send-dispatched nodes update the same key.
def merge_resolved_fields(existing: dict, incoming: dict) -> dict:
    return {**existing, **incoming}

def merge_unresolved_fields(existing: list, incoming: list) -> list:
    return existing + incoming

class DeductionState(TypedDict):
    # Input (set once at start) — available_context is trusted pre-verified input from Service 1
    request_id: str
    missing_fields: list[str]
    extracted_document: dict
    available_context: AvailableContext | None
    settings: ThresholdConfig

    # Set by agent_node
    selected_tools: list[str]        # validated tool names from Groq

    # Set by dependency_node
    execution_plan: list[str]        # validated LLM selection, ordered by stage topology

    # Written by tool nodes as they complete (reduced — parallel-safe)
    resolved_fields: Annotated[dict[str, DetectedFieldResult], merge_resolved_fields]
    unresolved_fields: Annotated[list[UnresolvedField], merge_unresolved_fields]

    # Written by final_node
    result: DeductionResult | None
    error: str | None
```

#### `graph.py` — `StateGraph` definition

Builds and compiles the LangGraph graph. Called once at app startup; the compiled graph is stored as a module-level singleton and injected into the API layer.

```python
# Conceptual structure — not production code
from langgraph.graph import StateGraph, END

def build_graph() -> CompiledGraph:
    graph = StateGraph(DeductionState)

    graph.add_node("agent_node", agent_node)
    graph.add_node("dependency_node", dependency_node)
    graph.add_node("vendor_tool_node", vendor_tool_node)   # Stage 1
    graph.add_node("po_tool_node", po_tool_node)           # Stage 2
    graph.add_node("tax_tool_node", tax_tool_node)         # Stage 3 (parallel)
    graph.add_node("total_tool_node", total_tool_node)     # Stage 3 (parallel)
    graph.add_node("invoice_validation_node", invoice_validation_node)  # Stage 3 (parallel)
    graph.add_node("final_node", final_node)

    graph.set_entry_point("agent_node")
    graph.add_edge("agent_node", "dependency_node")

    # Stage 1 → Stage 2: always sequential; vendor_tool_node is a no-op if not selected
    graph.add_edge("dependency_node", "vendor_tool_node")
    graph.add_edge("vendor_tool_node", "po_tool_node")

    # Stage 2 → Stage 3: Send API dispatches Tax, Total, InvoiceValidation in parallel
    # po_tool_node's router emits Send objects for each Stage 3 node in execution_plan;
    # when no Stage 3 tool is planned it returns ["final_node"] so vendor-only and
    # PO-only requests still terminate through final_node (Scenarios 1 and 2).
    graph.add_conditional_edges("po_tool_node", route_stage3)

    # All Stage 3 nodes converge on final_node
    for node in ["tax_tool_node", "total_tool_node", "invoice_validation_node"]:
        graph.add_edge(node, "final_node")

    graph.add_edge("final_node", END)
    return graph.compile()
```

#### `nodes/agent_node.py`

Calls Groq with the invoice context and tool definitions; validates returned tool names against the registry; writes `selected_tools` to state.

**LLM input sanitisation (prompt injection defence):** `extracted_document` is passed to Groq only inside a clearly delimited data block — never interpolated into the system-level instruction text. Any tool name returned by the LLM that is not in the registry is discarded with a logged warning; it does not trigger arbitrary code execution or graph routing.

Tool definitions passed to Groq follow the OpenAI-compatible tools spec. Every registered tool exposes its **input requirements and dependencies** in its description so the LLM can reason about ordering (e.g. Tax Validation declares verified PO context as a prerequisite, so the LLM selects PO Identification first when no verified PO exists):

```json
[
  {
    "type": "function",
    "function": {
      "name": "vendor_identification",
      "description": "Identify the invoice vendor and return the complete verified vendor record. Required when available_context contains no verified vendor record. Requires: extracted vendor identifiers (vendor_name, email, GST number, contact details). Produces: the complete vendor record written to shared state.",
      "parameters": { ... }
    }
  },
  {
    "type": "function",
    "function": {
      "name": "po_identification",
      "description": "Identify the purchase order matching the invoice. Required when no verified PO record exists in available_context (a raw po_number alone is not verified context). Requires: the verified vendor record (from available_context or vendor_identification). Performs cosine-similarity ranking over the vendor's POs, LLM final selection, and a PO status eligibility gate. Produces: {po_number, status} written to shared state.",
      "parameters": { ... }
    }
  },
  {
    "type": "function",
    "function": {
      "name": "tax_deduction",
      "description": "Calculate and validate invoice tax against an independent reference rate. Required when tax_amount or tax_rate is missing or must be validated. Requires: invoice tax details plus verified PO context (PO record and line items) from the po_identification tool or available_context. Without verified PO context, po_identification must run first.",
      "parameters": { ... }
    }
  },
  {
    "type": "function",
    "function": {
      "name": "total_amount_deduction",
      "description": "Calculate and validate the invoice total against the matched PO line items. Required when total_amount is missing or must be validated. Requires: invoice amount details plus verified PO context (PO record, line items, remaining_balance) from the po_identification tool or available_context. Without verified PO context, po_identification must run first.",
      "parameters": { ... }
    }
  },
  {
    "type": "function",
    "function": {
      "name": "invoice_validation",
      "description": "Validate the presence and correctness of invoice_number, invoice_date, and signature (against the vendor's authorised representatives). Requires: a verified vendor record for signature verification. Does not recover missing values; flags failures for human review.",
      "parameters": { ... }
    }
  }
]
```

The tool registry (`src/tools/base.py`) holds this metadata (`required_fields`, `depends_on`, description) as the single source of truth; the definitions serialised to Groq are generated from it, and the same registry is used to validate LLM-returned tool names.

#### `nodes/dependency_node.py`

A lightweight validation node. It does **not** independently select or add tools — the LLM's selection is authoritative. Its responsibilities are:

1. Checks every tool name in `selected_tools` against the registered tool set; discards unknowns with a logged warning.
2. **Unsupported-field classification** — deterministically maps each field in `missing_fields` to its registered tool using the table below. Fields with no registered tool are added to `unresolved_fields` immediately as `UnresolvedField(field_name=..., reason="no_tool_available")`. If a field's required tool was not selected by the LLM, the field is left to fail as unresolved at the end of the run (the node does not silently add the tool) — the LLM selection is expected to cover it, and Property 5 holds the agent to that expectation.

   | `missing_fields` value | Required tool | Note |
   |---|---|---|
   | `vendor_name`, `vendor_id` | `vendor_identification` | Identifies the vendor |
   | `po_number`, `po_id` | `po_identification` | Identifies the PO |
   | `tax_amount`, `tax_rate` | `tax_deduction` | Calculates and validates tax |
   | `total_amount` | `total_amount_deduction` | Calculates and validates total |
   | `invoice_number`, `invoice_date`, `signature` | `invoice_validation` | **Validates presence and correctness of these fields — does not recover missing values.** If the field is absent, the tool flags it as a validation failure and routes to `human_review`; it does not attempt to supply the missing value from other sources. |

3. Builds `execution_plan` from the validated `selected_tools`, ordered by the graph's fixed stage topology (Vendor → PO → Stage 3), and writes it to state. Ordering derives from graph topology, not from LLM- or node-level reordering logic.

The dependency node is the single authoritative place for tool-name validation and unsupported-field classification. Tool nodes do not recheck these rules. Ordering enforcement lives in the graph's edge structure; tool selection lives in the LLM agent.

#### `nodes/final_node.py`

Reads all `resolved_fields` from state, applies configured thresholds to determine the overall `decision` (`completed`, `human_review`, or `rejected`), and writes the final `DeductionResult` to state. It also runs the **coverage safety net**: every `missing_fields` entry with neither a resolved entry nor an unresolved entry is appended to `unresolved_fields` with reason `"tool_not_selected"`, so an LLM-skipped prerequisite surfaces explicitly in the response.

#### `tool_selector.py` — `GroqToolSelector`

The selection component — **not** the HTTP integration. It is a plain Python class called from within `agent_node` (and by `po_tool` for candidate ranking), split from transport by responsibility:

- **`src/agent/tool_selector.py` — logic.** Builds the request payload from the tool registry, loads and renders prompt templates from `src/prompts/` (placeholder substitution — invoice data is never interpolated into system-level instruction text), invokes the client, then parses and validates the LLM output (tool names against the registry; ranked PO candidate with confidence).
- **`src/clients/groq_client.py` — external API integration.** Owns the Groq SDK client construction (`GROQ_API_KEY`, `GROQ_TIMEOUT_SECONDS`, model ID), performs the chat/tools invocation, and extracts token-usage metadata for logging. It contains no deduction-domain logic and returns raw responses plus usage; interpretation stays in `tool_selector.py`.
- **`src/prompts/` — prompt assets.** `tool_selection.txt` and `po_ranking.txt` hold the system prompts as plain-text files (kept out of code so prompt edits don't touch logic); `loader.py` reads them once and exposes `render()` for placeholder substitution.

This follows the standard client-folder convention: every external integration lives under `src/clients/` exactly as every local-file integration lives under `src/repository/` — symmetric adapters around the domain code.

```python
class GroqToolSelector:
    def select_tools(
        self,
        extracted_document: dict,
        missing_fields: list[str],
        available_context: dict | None,
    ) -> list[str]:
        """
        Calls Groq with tool definitions (including each tool's declared prerequisites)
        and the invoice context (extracted_document, missing_fields, available_context).
        Returns the ordered list of tool names proposed by the LLM.
        Tool-name validation and unsupported-field classification happen in dependency_node.
        Logs the LLM call to llm_logs.json.
        Raises GroqAPIError on failure.
        """
```

#### SSE integration with LangGraph

LangGraph emits graph execution events that are consumed by the API layer to populate the SSE stream. The API passes an `asyncio.Queue` into the graph via the `configurable` key; each tool node puts a `tool_started` / `tool_completed` SSE event onto the queue as it begins and finishes. The FastAPI async generator reads from the queue and yields SSE strings to the client.

**Single owner of the final SSE event — the API layer.** The graph's `final_node` builds and writes `DeductionResult` to `DeductionState`, then returns. It does **not** put any SSE event onto the queue. Once the graph run completes and returns `DeductionResult` to the API layer, the API layer emits the single final SSE event and closes the stream. This avoids the duplicate-event risk that would arise if both `final_node` and the API layer emitted a final event.

```
graph run completes → API reads DeductionResult from state
                     → API emits final SSE event
                     → API closes stream
```

This wires LangGraph's execution events directly to the existing SSE contract without changing any SSE event shapes.

### Tool Layer (`src/tools/`)

All tools extend `BaseTool`. Each tool is wrapped in a LangGraph node function that reads from and writes to `DeductionState`.

```python
class BaseTool(ABC):
    name: str
    required_fields: list[str]   # fields this tool resolves
    depends_on: list[str]        # tool names that must run first
    description: str             # input requirements + dependencies, serialised into the Groq tool definitions

    @abstractmethod
    def execute(self, state: DeductionState) -> dict: ...
    # Returns a partial DeductionState dict; LangGraph merges it into shared state
```

The registry metadata above (`required_fields`, `depends_on`, `description`) is the single source of truth for the tool definitions serialised to Groq: the LLM reasons about prerequisites from these descriptions, and the same registry validates returned tool names. Tools read their inputs from shared graph state (including the complete vendor record and verified PO context written by earlier stages) rather than re-querying repositories on raw extracted values.

Each tool node function follows the same pattern:

```python
# Example — vendor_tool_node
async def vendor_tool_node(state: DeductionState) -> dict:
    tool = VendorTool()
    result = tool.execute(state)          # may raise ToolExecutionError
    return {"resolved_fields": {**state["resolved_fields"], "vendor_identification": result}}
    # On exception: log to error_logs, return field added to unresolved_fields instead
```

Tool failures are non-fatal: on exception the node logs to `error_logs.json` and returns the field name appended to `unresolved_fields` rather than re-raising. LangGraph continues to the next node.

#### Vendor Tool (`vendor_tool.py`)

| Step | Logic |
|------|-------|
| 1 | Node is skipped (no-op) when `available_context.vendor` holds the complete verified vendor record supplied by Service 1 — the record is copied into shared state for downstream tools and no lookup runs |
| 2 | Else → match the extracted identifiers (`vendor_name`, `vendor_email`, `gst_number`, `vendor_contact`) against records in `vendors.json` via `vendor_repository`. An exact email or GST match scores highest; name/contact matches score by similarity |
| 3 | No matching record → `decision: rejected`, confidence = 0.0; field added to `unresolved_fields` with reason `"vendor_not_found"`. Allowed-vendor screening is Service 1's preprocessing responsibility and is **not** re-checked here — `vendors.json` already contains only the authorised vendors |
| 4 | Apply threshold decision to identification confidence: ≥ `vendor_identification_acceptance_threshold` → `accepted`; < `vendor_identification_rejection_threshold` → `rejected` (reason `"below_rejection_threshold"`); between → `human_review` |
| 5 | Return `DetectedFieldResult(value={complete vendor record: vendor_id, vendor_name, gst_number, contact_details, approval_status, authorized_representatives}, confidence, decision)` |
| 6 | The full vendor record is written to shared graph state under `resolved_fields["vendor_identification"]`; downstream tools read it from shared state or from `available_context.vendor` — never from the raw extracted vendor name |

#### PO Tool (`po_tool.py`)

**Verified PO context (trusted input):** `available_context.po_context` holds a PO record Service 1 has already verified, including its status. When present, Stage 2 is skipped **including the status gate** — pre-supplied context is never re-verified inside this service. It is keyed by `po_number` and carries exactly what the Tax and Total Tools need: line items, `remaining_balance`, and the PO's optional `tax_rate`.

| Step | Logic |
|------|-------|
| 1 | Obtain the vendor record from `available_context.vendor` or Stage 1 shared state — no in-tool vendor verification, the vendor is verified upstream. If no vendor record is available, return unresolved with reason `"vendor_record_missing"` |
| 2 | Load all POs for the vendor from `purchase_orders.json` and their line items from `purchase_order_items.json` via `po_repository` |
| 3 | Rank PO candidates by **cosine similarity** between invoice item descriptions and PO item descriptions (`utils/similarity.py`) |
| 4 | Pass top-N (max 5) candidates to Groq for final selection with a confidence score |
| 5 | **Status gate**: if the selected PO's `status` is in `settings.po_eligible_statuses` (`processing`, `partially_completed`) → proceed; any other status (`completed`, `cancelled`, `rejected`, …) → `decision: rejected`, reason `"po_status_not_billable"` — regardless of similarity score |
| 6 | Apply threshold decision to selection confidence: ≥ `po_identification_acceptance_threshold` → `accepted`; < `po_identification_rejection_threshold` → `rejected` (reason `"below_rejection_threshold"`); between → `human_review`. No PO candidates for the vendor → unresolved, reason `"no_po_found"` |
| 7 | Return `DetectedFieldResult(value={po_number, status}, confidence, decision)` — the identified PO and its status, nothing else. The verified `po_number` is written to shared state; the Tax and Total Tools load full PO details (record, line items, `remaining_balance`, `tax_rate`) via `po_repository.get_po_by_number(verified_po_number)` |

**Identification classification (Vendor and PO, identical mapping):**

| Confidence | Decision |
|---|---|
| ≥ 0.85 (`*_acceptance_threshold`) | `accepted` |
| 0.65 ≤ score < 0.85 | `human_review` |
| < 0.65 (`*_rejection_threshold`) | `rejected` — field added to `unresolved_fields` with reason `"below_rejection_threshold"` |
| No candidates / cannot compute a score | Unresolved → routes the overall decision to `human_review` with a descriptive reason |

**Remaining PO balance and tax reference:** `purchase_orders.json` stores `remaining_balance` — the unallocated PO value, used by the Total Amount Tool only as an over-invoicing ceiling — plus an optional `tax_rate`, a secondary reference source for the Tax Tool. The authoritative tax rate lives in `thresholds.json` as `reference_tax_rate`.

#### Tax Tool (`tax_tool.py`)

| Step | Logic |
|------|-------|
| 1 | Input: read `tax_amount` (optional) from `extracted_document`; note the invoice's `tax_rate` as a candidate only — never the authoritative source |
| 2 | PO context: use `available_context.po_context` as-is when present; otherwise load the PO record and line items via `po_repository.get_po_by_number(verified po_number from shared state)`. If neither exists → unresolved with reason `"po_context_missing"` |
| 3 | Derive the **taxable base**: sum `items[].quantity × items[].unit_price` from `extracted_document` — the pre-tax invoice subtotal; `remaining_balance` is not used here |
| 4 | **Reference tax rate priority**: (a) `settings.reference_tax_rate` from `thresholds.json`; (b) the PO record's `tax_rate`; (c) neither available → unresolved with reason `"tax_rate_unverifiable"` — never validate the invoice's rate against itself |
| 5 | Expected tax = taxable base × reference tax rate. Zero/underivable base → unresolved with reason `"expected_tax_undeterminable"` — do not divide |
| 6 | **Computed-value return**: if the invoice's `tax_amount` is absent, return the computed `expected_tax` as the detected field value with `validation_result: "computed"` — no variance check is possible |
| 7 | If `tax_amount` is present → variance = `abs(invoice_tax - expected_tax) / expected_tax`; apply the variance threshold decision |
| 8 | Return `{taxable_base, reference_tax_rate, expected_tax, invoice_tax, variance, validation_result}` |

**Tax rate independence:** Using the invoice-supplied `tax_rate` to calculate the expected tax and then comparing the result against the invoice's `tax_amount` does not independently validate either value — it only checks internal arithmetic. The reference rate must come from an external source (`thresholds.json`, PO tax configuration) to provide meaningful validation. If no external rate is available, the tax cannot be independently validated and must be returned as `human_review` or `unresolved`.

**Distinct unresolved reasons (both are intentional, not duplicates):**
- `tax_rate_unverifiable` — **no independent rate reference exists**. A rate value (possibly the invoice's own) is visible, but nothing external corroborates it, so validation cannot proceed.
- `expected_tax_undeterminable` — **a reference rate exists, but the expected tax cannot be computed** (e.g. taxable base is zero because the invoice has no usable line items, or the arithmetic result is zero and division would be invalid).

#### Total Amount Tool (`total_tool.py`)

| Step | Logic |
|------|-------|
| 1 | Calculate the **invoice item subtotal**: for each line item in `extracted_document`, compute `quantity × unit_price` and sum. If the invoice provides a pre-tax `subtotal` field, use that instead of recomputing from items. |
| 2 | PO context: use `available_context.po_context` (line items, `remaining_balance`) as-is when present; otherwise load the matched PO record and its line items via `po_repository.get_po_by_number(verified po_number from shared state)`. If neither exists → unresolved with reason `"po_context_missing"` |
| 3 | **Match invoice items to PO items**: for each invoice line item, find the corresponding PO line item by description match (exact or semantic). For matched pairs, compute `invoice_item.quantity × po_item.unit_price` to derive the **expected value for the invoiced quantity**. Sum these per-item expected values to produce `po_expected_amount`. This isolates the comparison to exactly what is being billed — not the full PO line total. |
| 4 | **Quantity ceiling check per line item**: for each matched invoice line item, verify that `invoice_item.quantity ≤ po_item.outstanding_quantity` (`po_item.quantity − po_item.invoiced_quantity`). Any line item exceeding its outstanding quantity → unresolved with reason `"invoice_quantity_exceeds_po_outstanding"` |
| 5 | **Balance ceiling check**: if `invoice_subtotal > remaining_balance` → unresolved with reason `"invoice_exceeds_po_balance"` |
| 6 | **Zero/missing guard**: if `po_expected_amount` = 0 or cannot be derived (no PO items match) → unresolved with reason `"po_expected_amount_undeterminable"` — do not divide |
| 7 | **Computed-value return**: if the invoice's `total_amount` is absent, return the computed quantity-matched `po_expected_amount` as the detected field value with `validation_result: "computed"` — no variance check is possible |
| 8 | If an invoice subtotal/total is present → variance = `abs(invoice_subtotal − po_expected_amount) / po_expected_amount`; apply the variance threshold decision |
| 9 | Return `{invoice_subtotal, po_expected_amount, remaining_balance, variance, validation_result}` |

**Quantity-matched comparison:** The expected amount is calculated for the quantities actually billed on the current invoice, not for the full PO line totals. For example: a PO has 2 laptops at ₹65,000 each. The first invoice bills 1 laptop. The tool computes `po_expected_amount = 1 × ₹65,000 = ₹65,000`. The invoice is compared against ₹65,000, not ₹1,30,000. `remaining_balance` (₹1,50,000) is checked only as an eligibility ceiling.

**PO outstanding quantity:** `purchase_order_items.json` stores an `invoiced_quantity` field alongside `quantity`; the outstanding quantity for a line item is `quantity − invoiced_quantity`. This field is read by the Total Amount Tool and maintained by Service 1 after each approved invoice (see Post-Approval PO Updates below).

#### Post-Approval PO Updates (Service 1 responsibility)

This service **never mutates PO business records**. `vendors.json`, `purchase_orders.json`, and `purchase_order_items.json` are strictly read-only within the Deduction Service — the only writes it performs are appends to `llm_logs.json` and `error_logs.json`. When an invoice is approved (`decision: "completed"`, or a `human_review` outcome passed by the AP team), the Invoice Processing Service updates `remaining_balance` and each affected PO item's `invoiced_quantity` in its own data layer, idempotently keyed by vendor and invoice number so a retried approval cannot deduct twice. This keeps every `/Deduction` request side-effect-free on business data: a rejected or human-review invoice never consumes PO balance.

`purchase_order_items.json` schema (read here; written post-approval by Service 1):

```json
[
  {
    "po_item_id": "POI001",
    "po_id": "PO001",
    "item_description": "Laptop, 16GB RAM, 512GB SSD",
    "quantity": 2,
    "unit_price": 65000.00,
    "amount": 130000.00,
    "invoiced_quantity": 0.0
  }
]
```

#### Invoice Validation Tool (`invoice_validation_tool.py`)

This tool validates the mandatory invoice header fields that do not require LLM-based deduction but are prerequisites for a clean approval.

| Step | Logic |
|------|-------|
| 1 | Check `invoice_number` in `extracted_document`; if absent or null → flag `missing_invoice_number` |
| 2 | Check `invoice_date` in `extracted_document`; if absent or null → flag `missing_invoice_date` |
| 3 | Check `signature` / `authorized_signatory` in `extracted_document`; if absent, unverifiable, or the signatory name is not in the vendor record's `authorized_representatives` (read from `available_context.vendor` or Stage 1 shared state) → flag `invalid_signature` |
| 4 | If any flags are set → result is `human_review` with a list of the specific unmet checks; do **not** abort other tools |
| 5 | If all checks pass → result is `accepted` |
| 6 | Return `{invoice_number_check, invoice_date_check, signature_check, overall_result}` |

**Behaviour rules:**
- A missing `invoice_number` or `invoice_date` does not automatically approve the invoice and must route to `human_review`.
- A missing or unauthorised signature must route to `human_review`.
- This tool runs in Stage 3, after the Vendor Tool completes. The authorised representative list for signature verification is read from the vendor record — `available_context.vendor` (trusted, pre-verified) or the Stage 1 result in shared state — never from `vendors.json` directly. If no vendor record is available, the signature check is skipped and flagged as `unverifiable_no_vendor`.
- Invoice Validation does not block Tax or Total tools from completing — all three Stage 3 nodes run in parallel.
- The Invoice Validation result is included in the final aggregated `DeductionResult` as a separate `invoice_validation` field.

### Repository Layer (`src/repository/`)

All file I/O is synchronous and wrapped in helpers that provide a simple list-of-dicts interface. Files are read fresh on each request (no in-process caching) to keep state simple.

```python
# vendor_repository.py
def get_all_vendors() -> list[VendorRecord]: ...
def get_vendor_by_id(vendor_id: str) -> VendorRecord | None: ...

# po_repository.py — read-only within this service (post-approval PO writes are Service 1's responsibility)
def get_pos_by_vendor(vendor_id: str) -> list[PORecord]: ...
def get_po_items_by_po(po_id: str) -> list[POItemRecord]: ...
def get_po_by_id(po_id: str) -> PORecord | None: ...
def get_po_by_number(po_number: str) -> PORecord | None: ...

# log_repository.py
def append_llm_log(entry: LLMLogEntry) -> None: ...
def append_error_log(entry: ErrorLogEntry) -> None: ...
```

**File-creation guard**: `append_llm_log` and `append_error_log` check for file existence and create an empty JSON array file if missing before appending.

**Atomic append strategy**: Read the existing JSON array, append the new entry, write the full array back. This is safe for the single-process single-instance deployment assumed by this service.

### Config Layer (`src/config/settings.py`)

Uses Pydantic v2's `BaseModel` backed by `config/thresholds.json`:

```python
class ThresholdConfig(BaseModel):
    # Vendor and PO identification confidence thresholds
    vendor_identification_acceptance_threshold: float    # default 0.85
    vendor_identification_rejection_threshold: float     # default 0.65
    po_identification_acceptance_threshold: float        # default 0.85
    po_identification_rejection_threshold: float         # default 0.65
    # Amount variance thresholds
    variance_acceptance_threshold: float                 # default 0.01
    variance_rejection_threshold: float                  # default 0.03
    reference_tax_rate: float                            # default 0.18 — authoritative tax rate for the Tax Tool
    po_eligible_statuses: list[str]                      # default ["processing", "partially_completed"] — PO status gate
    allowed_vendors: list[str]                           # consumed by Service 1 screening; not re-checked by the Vendor Tool

    @model_validator(mode="after")
    def acceptance_must_exceed_rejection(self) -> "ThresholdConfig":
        """Acceptance threshold must be strictly greater than rejection threshold."""
        if self.vendor_identification_acceptance_threshold <= self.vendor_identification_rejection_threshold:
            raise ValueError(
                "vendor_identification_acceptance_threshold must be greater than "
                "vendor_identification_rejection_threshold"
            )
        if self.po_identification_acceptance_threshold <= self.po_identification_rejection_threshold:
            raise ValueError(
                "po_identification_acceptance_threshold must be greater than "
                "po_identification_rejection_threshold"
            )
        if self.variance_rejection_threshold <= self.variance_acceptance_threshold:
            raise ValueError(
                "variance_rejection_threshold must be greater than variance_acceptance_threshold"
            )
        return self

def load_settings(config_path: str = "config/thresholds.json") -> ThresholdConfig:
    """
    Reads and parses config/thresholds.json.
    Raises ConfigurationError (with descriptive message) if file is absent,
    JSON is malformed, any required field is missing, or any threshold value
    fails semantic validation (e.g. acceptance not greater than rejection).
    Called once during app startup via lifespan event.
    """
```

The loaded config is stored as a module-level singleton and exposed via a FastAPI `Depends(get_settings)` dependency.

---

## Data Models

### JSON File Schemas

#### `data/vendors.json`

```json
[
  {
    "vendor_id": "V001",
    "vendor_name": "ABC Technologies Pvt Ltd",
    "gst_number": "27AABCT1234A1Z5",
    "contact_details": {
      "email": "accounts@abctech.com",
      "phone": "+91-9876543210",
      "address": "123 Tech Park, Mumbai"
    },
    "approval_status": "approved",
    "authorized_representatives": ["Rajesh Kumar", "Priya Sharma"]
  }
]
```

`authorized_representatives` is the list of signatory names the Invoice Validation Tool checks against when verifying `signature` / `authorized_signatory` on the invoice.

#### `data/purchase_orders.json`

```json
[
  {
    "po_id": "PO001",
    "vendor_id": "V001",
    "po_number": "PO-2026-0001",
    "po_date": "2026-01-15",
    "status": "processing",
    "total_amount": 150000.00,
    "remaining_balance": 150000.00,
    "tax_rate": 0.18
  }
]
```

`remaining_balance` tracks the unallocated portion of the PO — equal to `total_amount` for a fresh PO, decreasing as Service 1 records approved invoices against it. The Total Amount Tool uses it only as an over-invoicing ceiling; `tax_rate` is a secondary reference source for the Tax Tool behind `reference_tax_rate` in `thresholds.json`. `status` feeds the PO Tool's eligibility gate (`po_eligible_statuses`).

#### `data/purchase_order_items.json`

```json
[
  {
    "po_item_id": "POI001",
    "po_id": "PO001",
    "item_description": "Laptop, 16GB RAM, 512GB SSD",
    "quantity": 2,
    "unit_price": 65000.00,
    "amount": 130000.00,
    "invoiced_quantity": 0.0
  }
]
```

#### `data/llm_logs.json`

```json
[
  {
    "log_id": "LOG-001",
    "request_id": "REQ-2026-0001",
    "processing_stage": "tool_selection",
    "model_name": "llama3-8b-8192",
    "input_tokens": 512,
    "output_tokens": 128,
    "processing_time": 1.23,
    "created_at": "2026-01-15T10:30:00Z"
  },
  {
    "log_id": "LOG-002",
    "request_id": "REQ-2026-0002",
    "processing_stage": "tool_selection",
    "model_name": "llama3-8b-8192",
    "input_tokens": null,
    "output_tokens": null,
    "processing_time": 0.45,
    "created_at": "2026-01-15T11:00:00Z"
  }
]
```

#### `data/error_logs.json`

```json
[
  {
    "error_id": "ERR-001",
    "request_id": "REQ-2026-0001",
    "processing_stage": "po_identification",
    "error_type": "ToolExecutionError",
    "error_message": "No PO records found for vendor V001",
    "created_at": "2026-01-15T10:31:00Z"
  }
]
```

### Pydantic v2 Schemas

#### Request Schemas (`src/schemas/request.py`)

```python
class ExtractedItem(BaseModel):
    description: str
    quantity: float | None = None
    unit_price: float | None = None
    amount: float | None = None

class ExtractedDocument(BaseModel):
    model_config = ConfigDict(extra="allow")  # allow unknown invoice fields

    invoice_number: str | None = None
    invoice_date: str | None = None
    vendor_name: str | None = None
    vendor_email: str | None = None
    vendor_contact: str | None = None
    gst_number: str | None = None      # vendor GST identifier extracted from the invoice; strong exact-match key for the Vendor Tool
    po_number: str | None = None          # raw PO number from invoice; NOT sufficient to skip PO Identification
    signature: str | None = None          # signatory name as it appears on the invoice
    authorized_signatory: str | None = None  # alternative field name from some extractors
    tax_amount: float | None = None
    tax_rate: float | None = None
    total_amount: float | None = None
    items: list[ExtractedItem] = Field(default_factory=list)

class DeductionRequest(BaseModel):
    request_id: str = Field(..., min_length=1)
    missing_fields: list[str] = Field(..., min_length=1)
    extracted_document: ExtractedDocument
    available_context: AvailableContext | None = None  # pre-resolved vendor/PO context from Service 1
```

`AvailableContext` carries **trusted, pre-verified data** from Service 1 — schema-validated on arrival and consumed as-is, never re-verified inside this service. When present, it lets the graph skip Stage 1 and/or Stage 2 (including the skipped tool's internal checks):

```python
class VerifiedPOContext(BaseModel):
    """PO record verified upstream by Service 1. Presence skips PO Identification entirely."""
    po_number: str                    # identifying key — Tax/Total load PO details by this value
    status: str                       # already verified upstream; not re-gated here
    remaining_balance: float          # over-invoice ceiling for the Total Amount Tool
    tax_rate: float | None = None     # secondary reference rate for the Tax Tool
    items: list[POItemRecord]         # enables quantity-matched comparison

class AvailableContext(BaseModel):
    vendor: VendorRecord | None = None        # complete verified vendor record; if present, Stage 1 skipped
    po_context: VerifiedPOContext | None = None  # verified PO record; if present, Stage 2 skipped
```

#### Response Schemas (`src/schemas/response.py`)

`DeductionResult` is the internal aggregate produced by `final_node` and written to `DeductionState`. The API layer reads it after the graph run completes and serialises it into the final SSE event's `result` field. The public response classes (`DeductionSuccess`, `DeductionBusinessOutcome`) mirror its shape.

```python
# Internal aggregate — written to DeductionState by final_node
class DeductionResult(BaseModel):
    request_id: str
    decision: Literal["completed", "human_review", "rejected"]
    detected_fields: dict[str, DetectedField]   # keyed by tool name
    unresolved_fields: list[UnresolvedField]
    invoice_validation: InvoiceValidationResult | None = None
    remarks: str | None = None
```

**Internal → response mapping:** `final_node` maps `DetectedFieldResult` (internal, contains `field_name`, `value`, `confidence`, `decision`, `reason`) to `DetectedField` (response, contains `value` and `confidence` only). The `decision` and `reason` from each tool result inform the overall `DeductionResult.decision` but are not exposed individually in the public response.

```python
class DetectedField(BaseModel):
    value: Any
    confidence: float = Field(..., ge=0.0, le=1.0)

class UnresolvedField(BaseModel):
    field_name: str
    reason: str   # e.g. "no_tool_available", "tool_execution_error", "below_rejection_threshold"

class InvoiceValidationResult(BaseModel):
    invoice_number_check: Literal["passed", "failed"]
    invoice_date_check: Literal["passed", "failed"]
    signature_check: Literal["passed", "failed", "unverifiable_no_vendor"]
    overall_result: Literal["accepted", "human_review"]

# Public response shapes (carried in final SSE event result field)
class DeductionSuccess(BaseModel):
    request_id: str
    status: Literal["completed"]
    detected_fields: dict[str, DetectedField]
    unresolved_fields: list[UnresolvedField]
    invoice_validation: InvoiceValidationResult | None = None
    remarks: str | None = None

class DeductionBusinessOutcome(BaseModel):
    request_id: str
    status: Literal["human_review", "rejected"]
    detected_fields: dict[str, DetectedField]
    unresolved_fields: list[UnresolvedField]
    invoice_validation: InvoiceValidationResult | None = None
    remarks: str | None = None

class ErrorResponse(BaseModel):
    error: str
    message: str
```

#### Internal Schemas (`src/schemas/tool_result.py`)

```python
class ThresholdDecision(str, Enum):
    ACCEPTED = "accepted"
    HUMAN_REVIEW = "human_review"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"

class DetectedFieldResult(BaseModel):
    field_name: str
    value: Any
    confidence: float
    decision: ThresholdDecision
    reason: str | None = None  # for unresolved results

class ToolResult(BaseModel):
    tool_name: str
    success: bool
    detected_fields: list[DetectedFieldResult] = Field(default_factory=list)
    error_message: str | None = None
```

#### Log Entry Schemas (`src/schemas/log_entry.py`)

```python
class LLMLogEntry(BaseModel):
    log_id: str
    request_id: str
    processing_stage: str
    model_name: str
    input_tokens: int | None = None    # None when the call fails before a response is received
    output_tokens: int | None = None   # None when the call fails before a response is received
    processing_time: float
    created_at: datetime

class ErrorLogEntry(BaseModel):
    error_id: str
    request_id: str
    processing_stage: str
    error_type: str
    error_message: str
    created_at: datetime
```

#### Config Schema (`src/config/settings.py`)

```python
class ThresholdConfig(BaseModel):
    vendor_identification_acceptance_threshold: float = Field(..., gt=0, le=1)
    vendor_identification_rejection_threshold: float = Field(..., gt=0, le=1)
    po_identification_acceptance_threshold: float = Field(..., gt=0, le=1)
    po_identification_rejection_threshold: float = Field(..., gt=0, le=1)
    variance_acceptance_threshold: float = Field(..., ge=0)
    variance_rejection_threshold: float = Field(..., ge=0)
    reference_tax_rate: float = Field(0.18, ge=0, le=1)
    po_eligible_statuses: list[str] = Field(default_factory=lambda: ["processing", "partially_completed"])
    allowed_vendors: list[str] = Field(..., min_length=1)

    @model_validator(mode="after")
    def acceptance_must_exceed_rejection(self) -> "ThresholdConfig":
        if self.vendor_identification_acceptance_threshold <= self.vendor_identification_rejection_threshold:
            raise ValueError("vendor_identification_acceptance_threshold must be > rejection threshold")
        if self.po_identification_acceptance_threshold <= self.po_identification_rejection_threshold:
            raise ValueError("po_identification_acceptance_threshold must be > rejection threshold")
        if self.variance_rejection_threshold <= self.variance_acceptance_threshold:
            raise ValueError("variance_rejection_threshold must be > variance_acceptance_threshold")
        return self
```

---

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

This service has significant pure-logic surface area — threshold decisions, tool selection predicates, log entry completeness, data retrieval correctness — that is well-suited for property-based testing. The property-based testing library used is **[Hypothesis](https://hypothesis.readthedocs.io/)** for Python.

---

### Property 1: Request validation rejects all structurally invalid payloads

*For any* request payload where one or more of `request_id` (non-empty string), `missing_fields` (non-empty list), or `extracted_document` (object) is absent, null, or of the wrong type, the endpoint SHALL return HTTP 400.

**Validates: Requirements 1.2, 1.3, 11.1**

---

### Property 2: HTTP 200 on stream open; business decision carried in final SSE event

The endpoint SHALL always return HTTP 200 when the SSE stream is successfully established. The business decision (`completed`, `human_review`, or `rejected`) is NOT communicated via the HTTP status code — it is carried in the final SSE event's `decision` field. HTTP 400 and 500 are only returned for failures that occur before the stream opens.

**Validates: Requirements 1.4, 1.5, 11.6**

---

### Property 3: SSE stream emits exactly the events for the validated execution plan

*For any* deduction request, the SSE stream SHALL emit the "started" and "completed" events for every tool in the final `execution_plan` and SHALL NOT emit events for tools not in `execution_plan`. The `execution_plan` is the LLM's selection after tool-name validation by `dependency_node` — unknown tool names are discarded, but no tools are added. SSE events therefore reflect the validated LLM selection exactly.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8**

---

### Property 4: Final SSE event always carries both `stream_status` and `decision` fields

*For any* deduction request outcome — successful completion, partial tool failure, or full agent failure — the last event emitted on the SSE stream SHALL be a JSON object containing:
- `stream_status`: always `"stream_completed"` or `"stream_failed"` — indicating whether the SSE transport itself finished cleanly.
- `decision`: the business outcome — `"completed"`, `"human_review"`, or `"rejected"`. Set to `null` only when `stream_status` is `"stream_failed"`.

These two fields are distinct: `stream_status` signals SSE transport health; `decision` signals the business result.

**Validates: Requirements 2.9**

---

### Property 5: Tool selection covers all missing fields

*For any* non-empty `missing_fields` list submitted to the agent, the set of tools selected by the LLM SHALL collectively cover every field in that list (i.e., the union of `required_fields` across selected tools is a superset of `missing_fields`), subject to the following rules:

- `invoice_number`, `invoice_date`, and `signature` are covered by the **Invoice Validation Tool**, which is always included in the coverage set when any of those fields appears in `missing_fields`.
- Any field in `missing_fields` that is not covered by any registered tool (Vendor, PO, Tax, Total Amount, Invoice Validation) is classified as **unsupported**. Unsupported fields are added directly to `unresolved_fields` in the response with `reason: "no_tool_available"` and do not cause a selection failure or an error.
- If a field's required tool exists but was not selected by the LLM, `final_node` SHALL append that field to `unresolved_fields` with `reason: "tool_not_selected"` — the coverage gap surfaces explicitly in the response rather than vanishing. No node adds or reselects the tool.

**Validates: Requirements 3.2**

---

### Property 6: Vendor-before-PO dependency is always respected

*For any* deduction request where no verified vendor record is available (neither in `available_context.vendor` nor produced by the Vendor Tool) and `po_identification` is in the selected tool set, `vendor_identification` SHALL appear earlier in the execution sequence than `po_identification`. When both tools run, this ordering is guaranteed structurally by the graph's stage topology (Vendor before PO), independent of the LLM's proposed order; if the LLM selects `po_identification` without the Vendor Tool and no verified vendor record exists, the PO Tool returns an unresolved result rather than executing out of order.

**Validates: Requirements 3.3**

---

### Property 7: Vendor tool is skipped when a verified vendor record is already available

*For any* deduction request where a complete verified vendor record is already present in `available_context.vendor` (i.e., the vendor has been pre-resolved by Service 1 and no Vendor Tool lookup is needed), the `vendor_identification` tool SHALL NOT be invoked. When only `vendor_name` is present in `extracted_document` but no verified vendor record exists in `available_context`, the Vendor Tool SHALL run to resolve the name against `vendors.json` and produce the complete vendor record required by downstream tools.

**Validates: Requirements 3.4**

---

### Property 8: Vendor record resolution failure handling

*For any* vendor identification run where no record in `vendors.json` matches the extracted identifiers, the confidence score SHALL be 0.0, the decision SHALL be `rejected`, and the field SHALL appear in `unresolved_fields` with reason `"vendor_not_found"`. Allowed-vendor screening itself is Service 1's preprocessing responsibility and is out of scope for this service.

**Validates: Requirements 4.3, 4.4**

---

### Property 9: Threshold decision is correct for all confidence score values

*For any* confidence score `s` in [0.0, 1.0], using the tool-specific thresholds (`vendor_identification_*` for Vendor_Tool, `po_identification_*` for PO_Tool):
- If `s >= acceptance_threshold` → decision is `accepted`
- If `s < rejection_threshold` → decision is `rejected` (unresolved)
- If `rejection_threshold <= s < acceptance_threshold` → decision is `human_review`

**Validates: Requirements 4.5, 4.6, 4.7, 5.5, 5.6, 5.7**

---

### Property 10: Tool result completeness — vendor fields

*For any* accepted or human-review vendor identification result, the `value` object in `DetectedFieldResult` SHALL contain the **complete vendor record** — at minimum `vendor_id`, `vendor_name`, `gst_number`, `contact_details`, `approval_status`, and `authorized_representatives` — not just the `vendor_id`. Downstream tools (PO Identification, Invoice Validation) read the full vendor record from shared graph state.

**Validates: Requirements 4.8**

---

### Property 11: PO data retrieval completeness

*For any* vendor ID present in `purchase_orders.json`, loading POs for that vendor SHALL return all and only the PO records whose `vendor_id` matches, along with their corresponding items from `purchase_order_items.json`.

**Validates: Requirements 5.2**

---

### Property 12: Tool result completeness — PO fields

*For any* accepted or human-review PO identification result, the `value` object in `DetectedFieldResult` SHALL contain `po_number` and `status` — the identified PO and its status, nothing else. Full PO details (line items, `remaining_balance`, `tax_rate`) are loaded downstream via `po_repository.get_po_by_number(verified_po_number)`.

**Validates: Requirements 5.9**

---

### Property 13: Variance threshold decision is correct for all variance values

*For any* variance value `v` (decimal percentage ≥ 0):
- If `v <= variance_acceptance_threshold` → validation result is `"accepted"`
- If `v > variance_rejection_threshold` → validation result is `"rejected"`
- If `variance_acceptance_threshold < v <= variance_rejection_threshold` → validation result is `"human_review"`

This property applies identically to Tax_Tool and Total_Tool.

**Validates: Requirements 6.3, 6.4, 6.5, 6.6, 7.3, 7.4, 7.5, 7.6**

---

### Property 14: Tax and total tool result completeness

*For any* tax deduction result, the output SHALL contain `taxable_base`, `reference_tax_rate`, `expected_tax`, `invoice_tax`, `variance`, and `validation_result` — and when the invoice's `tax_amount` was missing, the detected field value SHALL be the computed `expected_tax` with `validation_result: "computed"`. *For any* total amount deduction result, the output SHALL contain `invoice_subtotal`, `po_expected_amount` (the quantity-matched expected value for the invoiced items), `remaining_balance` (the PO ceiling at the time of processing), `variance`, and `validation_result` — and when the invoice's `total_amount` was missing, the detected field value SHALL be the computed `po_expected_amount` with `validation_result: "computed"`.

**Validates: Requirements 6.7, 7.7**

---

### Property 15: Data access round-trip fidelity

*For any* JSON records written to `vendors.json`, `purchase_orders.json`, or `purchase_order_items.json`, the data access layer SHALL return records with field values identical to those written.

**Validates: Requirements 9.1, 9.2, 9.3**

---

### Property 16: LLM log entries are complete and correlated

*For any* completed Groq API call, the entry appended to `llm_logs.json` SHALL contain `request_id`, `processing_stage`, `model_name`, `input_tokens`, `output_tokens`, `processing_time`, and `created_at`, with `request_id` matching the originating request.

**Validates: Requirements 9.4, 10.1, 10.3**

---

### Property 17: Error log entries are complete and correlated

*For any* handled error during processing, the entry appended to `error_logs.json` SHALL contain `request_id`, `processing_stage`, `error_type`, `error_message`, and `created_at`, with `request_id` matching the originating request.

**Validates: Requirements 9.5, 10.2, 10.3**

---

### Property 18: Single tool failure does not abort the request

*For any* deduction request that selects multiple tools, when exactly one tool node raises an unhandled exception, the remaining tool nodes SHALL still execute, the failed tool's fields SHALL appear in `unresolved_fields`, and the SSE stream SHALL complete with `stream_status: "stream_completed"` (not `"stream_failed"`) unless all tools fail.

**Validates: Requirements 11.3**

---

## Error Handling

### Error Classification

| Error Condition | Action | HTTP Status |
|---|---|---|
| Pydantic validation failure | Return `ErrorResponse` with field details | 400 |
| `request_id` / `missing_fields` / `extracted_document` missing | Return `ErrorResponse` | 400 |
| Config file absent or malformed | Block startup; emit error message to stderr | Startup failure |
| Required data file absent (`vendors.json`, etc.) | Detected at startup alongside config validation; blocks startup | Startup failure |
| Groq API error during tool selection | Emit `stream_failed` final SSE event; stream closes | 200 |
| Groq API timeout during tool selection | Emit `stream_failed` final SSE event; stream closes | 200 |
| Groq API timeout during PO ranking | Treat as tool execution failure — log, mark fields unresolved, continue | 200 |
| Single tool execution failure | Log to `error_logs.json`; mark fields unresolved; continue | 200 |
| All selected tools fail | Emit `stream_failed` final SSE event; stream closes | 200 |
| Low confidence / variance out of bounds | Carry `decision: "human_review"` or `"rejected"` in final SSE event | 200 |
| No matching vendor record in `vendors.json` | `decision: rejected`, confidence = 0.0; added to `unresolved_fields` with reason `"vendor_not_found"`; carried in final SSE event | 200 |
| No matching PO found | Mark PO field as unresolved; carry in final SSE event | 200 |
| Ambiguous PO candidates, LLM confidence below rejection threshold | `decision: rejected`; PO field added to `unresolved_fields` with reason `"below_rejection_threshold"`; carried in final SSE event | 200 |
| PO candidates returned but none above acceptance threshold | `decision: human_review` with best candidate if above rejection threshold; carried in final SSE event | 200 |

### Error Response Shape

All 400 and 500 responses use `ErrorResponse`:

```json
{
  "error": "Bad Request" | "Internal Server Error",
  "message": "<descriptive human-readable message>"
}
```

### Business Outcomes vs. Errors

Business outcomes (low confidence, variance exceeded, vendor not found) are **not** errors. They are valid processing results carried in the final SSE event's `decision` field (`"human_review"` or `"rejected"`). The endpoint always returns HTTP 200 for a successfully opened SSE stream regardless of the business decision.

**Groq failure handling by phase:**
- **Before the SSE stream opens:** only request validation can fail — Pydantic rejection returns HTTP 400. Config and data-file problems are caught at startup and block the process. The graph, and therefore every Groq call, runs only after the stream has opened at HTTP 200, so no Groq failure can produce an HTTP error response.
- **After the SSE stream opens:** the HTTP status is committed at 200 and cannot change. A Groq failure or timeout during tool selection is communicated solely through the final SSE event with `stream_status: "stream_failed"` and `decision: null`; the stream then closes. The service never attempts to return HTTP 500 after opening the stream.
- **Groq timeout during PO ranking:** treated as a tool execution failure — logged, that tool's fields marked unresolved, remaining tools continue, stream completes normally.

### Groq Timeout Configuration

A `GROQ_TIMEOUT_SECONDS` constant is defined in `src/clients/groq_client.py` (loaded from an environment variable `GROQ_TIMEOUT_SECONDS`, default 30). The Groq client is initialized with this timeout. On `httpx.TimeoutException`, the error is logged and the affected tool's fields are marked unresolved.

---

## Logging Design

### LLM Logs (`data/llm_logs.json`)

Written after **every** Groq API call regardless of outcome. Fields:

| Field | Type | Description |
|-------|------|-------------|
| `log_id` | string | UUID prefixed with `LOG-` |
| `request_id` | string | Originating request ID |
| `processing_stage` | string | e.g., `tool_selection`, `po_identification` |
| `model_name` | string | Groq model identifier used |
| `input_tokens` | integer or null | Prompt token count from Groq response; `null` when the call fails before a response is returned |
| `output_tokens` | integer or null | Completion token count from Groq response; `null` when the call fails before a response is returned |
| `processing_time` | float | Wall-clock seconds for the Groq call |
| `created_at` | ISO 8601 datetime | UTC timestamp |

### Error Logs (`data/error_logs.json`)

Written for every handled error. Fields:

| Field | Type | Description |
|-------|------|-------------|
| `error_id` | string | UUID prefixed with `ERR-` |
| `request_id` | string | Originating request ID |
| `processing_stage` | string | Stage where error occurred |
| `error_type` | string | Python exception class name |
| `error_message` | string | Exception message (no sensitive invoice content) |
| `created_at` | ISO 8601 datetime | UTC timestamp |

### Startup Logging

On service startup, the loaded `ThresholdConfig` values (all fields except `allowed_vendors` content is logged as the count only, not the full list) are emitted at `INFO` level via Python's `logging` module. If this logging step fails, `main.py` catches the exception and raises a `RuntimeError` to block startup.

---

## Testing Strategy

### Framework

- **pytest** with `pytest-asyncio` for async tests
- **[Hypothesis](https://hypothesis.readthedocs.io/)** for property-based tests
- **pytest-httpx** or `httpx.AsyncClient` with `TestClient` for endpoint tests
- `unittest.mock` / `pytest-mock` for mocking Groq client and file I/O

### Mock Strategy

- Groq API: always mocked — no real API calls in tests. Fixtures provide canned Groq responses for tool selection and PO ranking scenarios.
- JSON data files: `tmp_path` pytest fixture writes temporary JSON files; data access layer is configured to read from `tmp_path` during tests.
- Config: test `conftest.py` loads a `ThresholdConfig` with known values (acceptance=0.85, rejection=0.65, variance_acceptance=0.01, variance_rejection=0.03) from a fixture rather than from disk.

### Test Structure

#### Unit Tests (`tests/unit/`)

| File | Covers |
|------|--------|
| `test_vendor_tool.py` | Vendor lookup via PO; fuzzy match via vendors.json; allowed-list enforcement; threshold decisions; return field completeness |
| `test_po_tool.py` | PO retrieval for vendor; cosine-similarity candidate ranking; status-gate rejection for non-billable PO statuses; threshold decisions; `{po_number, status}` output completeness; unresolved when no POs or no vendor record |
| `test_tax_tool.py` | Tax extraction; variance calculation; variance threshold decisions; unresolved when data absent |
| `test_total_tool.py` | Item total calculation; PO total retrieval; variance calculation; variance threshold decisions; unresolved when items absent |
| `test_tool_selector.py` | Mocked Groq returns: covers all tool subset combinations; prerequisite-driven ordering (PO selected before Tax/Total when no verified PO context; vendor selected before PO when no vendor record); skip vendor when a complete verified record is present in `available_context.vendor`; skip PO when `available_context.po_context` is present |
| `test_groq_client.py` | Mocked SDK: invocation shapes (tools payload, ranking payload); timeout raises; token-usage extraction; no domain logic leaks into the client |
| `test_prompts_loader.py` | Templates load from `src/prompts/`; `render()` substitutes placeholders; invoice data never enters system-level instruction text |
| `test_graph.py` | LangGraph graph routing: conditional edges for each tool combination; parallel Send dispatch; dependency enforcement; final_node threshold aggregation |
| `test_threshold_decisions.py` | Property-based: all confidence and variance boundary values using Hypothesis |
| `test_log_repository.py` | Append LLM log; append error log; file created when absent; round-trip field completeness |

#### Integration Tests (`tests/integration/`)

| File | Covers |
|------|--------|
| `test_deduction_endpoint.py` | HTTP 200 path (all fields resolved, `decision: "completed"`); HTTP 200 path (human_review, `decision: "human_review"` in final SSE event); HTTP 200 path with `stream_failed` final event (mocked Groq selection failure, mocked all-tools-fail); HTTP 400 (missing fields, bad payload) |
| `test_sse_stream.py` | SSE event sequence for each tool combination; final event status field; no events for unselected tools |

### Property-Based Test Configuration

Each Hypothesis test uses `@settings(max_examples=100)`. Each test is tagged with a comment:

```python
# Feature: invoice-deduction-service, Property 9: threshold decision correctness
@given(confidence=st.floats(min_value=0.0, max_value=1.0))
@settings(max_examples=100)
def test_threshold_decision_all_bands(confidence, threshold_config):
    ...
```

### Unit / Integration Balance

- Unit tests cover specific examples: known vendor matches, specific PO candidates, exact error messages.
- Property tests cover threshold boundary behaviour, field completeness, and log entry invariants — areas where exhaustive enumeration is impractical.
- Integration tests are limited to HTTP contract verification (status codes, response body shape) using mocked internals.

---

## Sequence Diagrams

### Scenario 1: Vendor and PO Both Missing

```mermaid
sequenceDiagram
    participant S1 as Service 1
    participant API
    participant Agent
    participant Groq
    participant VT as Vendor Tool
    participant PT as PO Tool
    participant DAL

    S1->>API: POST /Deduction {missing_fields: ["vendor_name","po_number"], ...}
    API-->>S1: HTTP 200 (stream established)
    API->>Agent: run_deduction(request)
    Agent->>Groq: select_tools(extracted_document, missing_fields, available_context)
    note over Agent: No vendor record and no PO context available → LLM selects both identification tools, vendor first
    Groq-->>Agent: [vendor_identification, po_identification]
    Agent->>S1: SSE: "Vendor Identification started"
    Agent->>VT: execute(context)
    VT->>DAL: get_all_vendors()
    DAL-->>VT: [vendors]
    VT-->>Agent: ToolResult{vendor_name, confidence=0.92}
    Agent->>S1: SSE: "Vendor identified successfully"
    Agent->>S1: SSE: "PO Identification started"
    Agent->>PT: execute(context with vendor)
    PT->>DAL: get_pos_by_vendor(vendor_id)
    DAL-->>PT: [PO records]
    PT->>Groq: rank_po_candidates([candidates])
    Groq-->>PT: selected PO, confidence=0.88
    PT-->>Agent: ToolResult{po_number, confidence=0.88}
    Agent->>S1: SSE: "PO identified successfully"
    Agent->>S1: SSE: final {event: "final", stream_status: "stream_completed", decision: "completed", result: {...}}
```

### Scenario 2: Vendor Present, Only PO Missing

```mermaid
sequenceDiagram
    participant S1 as Service 1
    participant API
    participant Agent
    participant Groq
    participant PT as PO Tool
    participant DAL

    S1->>API: POST /Deduction {missing_fields: ["po_number"], extracted_document: {vendor_name: "ABC Technologies Pvt Ltd",...}, available_context: {vendor: {vendor_id: "V001", vendor_name: "ABC Technologies Pvt Ltd", ...}}}
    API-->>S1: HTTP 200 (stream established)
    API->>Agent: run_deduction(request)
    Agent->>Groq: select_tools(extracted_document, missing_fields, available_context)
    Groq-->>Agent: [po_identification]
    Note over Agent: vendor_identification skipped — verified vendor record in available_context.vendor; downstream tools read it from shared state
    Agent->>S1: SSE: "PO Identification started"
    Agent->>PT: execute(context)
    PT->>DAL: get_pos_by_vendor(vendor_id)
    DAL-->>PT: [PO records]
    PT->>Groq: rank_po_candidates([candidates])
    Groq-->>PT: selected PO, confidence=0.72 (human_review band)
    PT-->>Agent: ToolResult{po_number, confidence=0.72, decision=human_review}
    Agent->>S1: SSE: "PO identified successfully"
    Agent->>S1: SSE: final {event: "final", stream_status: "stream_completed", decision: "human_review", result: {...}}
```

### Scenario 3: Vendor Verified, PO Missing, Tax and Total Missing

```mermaid
sequenceDiagram
    participant S1 as Service 1
    participant API
    participant Agent
    participant Groq
    participant PT as PO Tool
    participant TaxT as Tax Tool
    participant TotalT as Total Tool
    participant DAL

    S1->>API: POST /Deduction {missing_fields: ["tax_amount","total_amount"], extracted_document: {vendor_name: "...", ...}, available_context: {vendor: {...verified record...}}}
    API-->>S1: HTTP 200 (stream established)
    API->>Agent: run_deduction(request)
    Agent->>Groq: select_tools(extracted_document, missing_fields, available_context)
    note over Agent: No PO number on the invoice and no verified PO record in available_context.<br/>Tax/Total declare PO context as a prerequisite,<br/>so the LLM selects PO Identification first.
    Groq-->>Agent: [po_identification, tax_deduction, total_amount_deduction]
    Agent->>S1: SSE: "PO Identification started"
    Agent->>PT: execute(context with verified vendor record)
    PT->>DAL: get_pos_by_vendor(vendor_id) + PO items
    DAL-->>PT: PO records + items
    PT->>PT: cosine-similarity ranking → Groq selection → status gate passes
    PT-->>Agent: ToolResult{po_number, status} — verified po_number written to shared state
    Agent->>S1: SSE: "PO identified successfully"
    Agent->>TaxT: execute(context)
    TaxT->>DAL: get_po_by_number(verified po_number)
    DAL-->>TaxT: PO record + items
    Agent->>TotalT: execute(context)
    TotalT->>DAL: get_po_by_number(verified po_number)
    DAL-->>TotalT: PO record + items
    TaxT-->>Agent: ToolResult{tax_amount, variance=0.005, decision=accepted}
    TotalT-->>Agent: ToolResult{total_amount, variance=0.02, decision=human_review}
    Agent->>S1: SSE: "Tax Deduction completed"
    Agent->>S1: SSE: "Total Amount Deduction completed"
    Agent->>S1: SSE: final {event: "final", stream_status: "stream_completed", decision: "human_review", result: {...}}
```

Note: Tax and Total tools never query `po_repository` on the **raw extracted** `po_number`. They load PO details using the verified `po_number` written to shared state (or `available_context.po_context` when supplied), and the PO Identification Tool returns only `{po_number, status}` — full record retrieval stays behind the repository layer.

### Scenario 4: Tool Failure (Partial)

```mermaid
sequenceDiagram
    participant S1 as Service 1
    participant API
    participant LG as LangGraph
    participant VT as Vendor Tool Node
    participant PT as PO Tool Node
    participant Log as Log Repo

    S1->>API: POST /Deduction {missing_fields: ["vendor_name","po_number"]}
    API-->>S1: HTTP 200 (stream established)
    API->>LG: compile_and_run_graph(request)
    LG->>S1: SSE: "Vendor Identification started"
    LG->>VT: execute vendor_tool_node(state)
    VT--xLG: raises ToolExecutionError
    LG->>Log: append_error_log(stage=vendor_identification)
    Note over LG: vendor_name → unresolved_fields; graph continues
    LG->>S1: SSE: "PO Identification started"
    LG->>PT: execute po_tool_node(state — vendor missing)
    PT--xLG: cannot proceed without vendor_id, returns unresolved
    LG->>S1: SSE: final {event: "final", stream_status: "stream_completed", decision: "human_review", result: {unresolved_fields: ["vendor_name","po_number"]}}
```

---

## `config/thresholds.json` Reference

```json
{
  "vendor_identification_acceptance_threshold": 0.85,
  "vendor_identification_rejection_threshold": 0.65,
  "po_identification_acceptance_threshold": 0.85,
  "po_identification_rejection_threshold": 0.65,
  "variance_acceptance_threshold": 0.01,
  "variance_rejection_threshold": 0.03,
  "reference_tax_rate": 0.18,
  "po_eligible_statuses": ["processing", "partially_completed"],
  "allowed_vendors": [
    "ABC Technologies Pvt Ltd",
    "Global Office Supplies",
    "Smart Electronics Pvt Ltd",
    "Prime IT Solutions",
    "XYZ Traders"
  ]
}
```

---

## Key Design Decisions

### Technical Stack

| Component | Technology |
|---|---|
| API framework | FastAPI |
| Request/response validation | Pydantic v2 |
| Workflow orchestration | **LangGraph** — stateful `StateGraph`, conditional routing, dependency management, parallel tool execution via Send API, result aggregation |
| LLM provider | **Groq** — dynamic tool selection and PO candidate ranking in the agent node |
| Business logic modules | **Independent Python tool modules** — one per detection workflow (`vendor_tool.py`, `po_tool.py`, `tax_tool.py`, `total_tool.py`) |
| Shared workflow state | **`DeductionState` (TypedDict)** — typed shared state passed between all LangGraph nodes and tool wrappers |
| Threshold decisions | **Deterministic** — all confidence and variance threshold evaluations are computed in application code, not delegated to the LLM |
| Data storage | JSON flat files (no traditional database) |
| Logging | Structured JSON logs for LLM usage and errors |
| API documentation | Swagger / OpenAPI via FastAPI auto-generation |

### Design Rationale

| Decision | Rationale |
|---|---|
| LangGraph `StateGraph` for orchestration | The tool execution plan is dynamic — the LLM analyses invoice data, missing fields, available context, and tool prerequisites to decide which tools run and in what order. LangGraph executes that selection: it maintains shared state, enforces the stage topology (Vendor → PO → Stage 3), dispatches independent Stage 3 tools in parallel, and aggregates results. The dependency node validates tool names only; it never selects or adds tools. Business rules (thresholds, variance calculations) remain in deterministic application code. |
| Groq remains the LLM provider | LangGraph is the orchestration framework, not an LLM provider. Groq handles all inference; LangGraph manages state and routing between nodes. |
| SSE over WebSocket for progress streaming | The caller (Service 1) needs a simple unidirectional event push. SSE requires no handshake upgrade and works naturally with FastAPI's `StreamingResponse`. LangGraph execution events are bridged to the SSE queue via the `configurable` key. |
| JSON flat files instead of a database | Specified requirement. Keeps Service 2 deployable without any infrastructure. This service is strictly read-only on business data (`vendors.json`, `purchase_orders.json`, `purchase_order_items.json`) and append-only on logs (`llm_logs.json`, `error_logs.json`). Post-approval PO balance and quantity updates are performed by Service 1 in its own data layer, idempotently keyed by vendor and invoice number. |
| Similarity computed locally, LLM used only for final selection | Avoids paying Groq call latency for the similarity step and keeps the similarity computation deterministic and testable without mocking. |
| Single tool failure is non-fatal | Aligns with Requirement 11.3. Partial results are more useful to Service 1 than a blanket HTTP 500. Tool nodes catch exceptions, log them, and add the field to `unresolved_fields`; LangGraph continues to the next node. |
| Config loaded at startup, not per-request | Thresholds are constant for the lifetime of the process. Loading once at startup fails fast on misconfiguration and avoids repeated file I/O on the hot path. |
| Pydantic v2 `ConfigDict(extra="allow")` on `ExtractedDocument` | Invoices vary widely in structure. The service must not reject requests because an invoice contains extra fields beyond the ones it cares about. |
| Atomic log append (read-modify-write) | Avoids JSON corruption. Safe for single-instance deployment. If multi-instance is needed later, the log_repository can be replaced with an append-write strategy using newline-delimited JSON. |
