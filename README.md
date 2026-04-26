# AgentFlow

**AgentFlow** is a production-grade LangGraph task orchestration runtime. It exposes a FastAPI control plane for submitting structured tasks, routes them through a configurable LangGraph execution graph, integrates MCP (Model Context Protocol) tool servers, and persists results with memory across sessions using Postgres + pgvector.

Key capabilities:
- **Three task classes**: `single_tool` (one MCP call), `multi_step` (sequential planning), `memory_dependent` (retrieves prior session context)
- **Durable execution**: Redis Streams consumer groups + LangGraph Postgres checkpointing survive worker restarts
- **MCP tool layer**: local stdio + remote HTTP MCP servers, per-agent allowlists, retry policies, full audit trail
- **Memory**: hot (Redis) → structured (Postgres JSONB) → semantic (pgvector HNSW cosine) retrieval chain
- **Concurrency**: per-session + per-tool semaphores, backpressure via `429`, dead-letter queue
- **Observability**: structlog structured logs, Prometheus metrics, OpenTelemetry traces spanning API → worker → graph node → MCP call
- **SSE streaming**: real-time task lifecycle events over `GET /stream/{session_id}`
- **Multi-provider LLMs**: OpenAI, Anthropic, OpenRouter — selectable per agent role

---

## Table of Contents

1. [Architecture](#architecture)
2. [Prerequisites](#prerequisites)
3. [Quickstart](#quickstart)
4. [Local Dev Without Docker](#local-dev-without-docker)
5. [Configuration](#configuration)
6. [API Reference](#api-reference)
7. [Task Classes](#task-classes)
8. [MCP Tool Servers](#mcp-tool-servers)
9. [Memory System](#memory-system)
10. [Streaming (SSE)](#streaming-sse)
11. [Observability](#observability)
12. [Benchmarks](#benchmarks)
13. [Testing](#testing)
14. [Make Targets](#make-targets)
15. [Project Layout](#project-layout)

---

## Architecture

```
Client
  │  POST /tasks  (Authorization: Bearer <key>)
  ▼
FastAPI (app/main.py)
  │  validate auth → insert task row → XADD queue:tasks → return 202
  ▼
Redis Streams (queue:tasks)
  │  XREADGROUP consumer group
  ▼
Worker (app/workers/runner.py)
  │  claim → per-session semaphore → GraphRunner.run()
  ▼
LangGraph StateGraph  ←→  Postgres checkpointer (checkpoint_metadata)
  │
  ├─ ingest → route → retrieve_memory → plan → execute_workers → validate → persist_memory → respond
  │                         │                         │
  │                    MemoryAgent               ToolWorker
  │               (hot→structured→semantic)    (MCP calls via MCPClient)
  │
  ▼
Task status written to Postgres (tasks table)
Events published to Redis pubsub → GET /stream/{session_id} SSE
```

Two processes run from the **same Docker image**, different `CMD`:
- `api` — uvicorn FastAPI server
- `worker` — Redis Streams consumer loop

---

## Prerequisites

| Requirement | Minimum version |
|-------------|----------------|
| Docker + Docker Compose | v2.x |
| Python | 3.11 – 3.13 |
| [uv](https://docs.astral.sh/uv/) | any recent |
| k6 _(benchmarks only)_ | v0.50+ |

At least one LLM provider API key is needed for multi-step and memory-dependent tasks:
- `OPENAI_API_KEY` — required for semantic memory embeddings (`text-embedding-3-small`)
- `ANTHROPIC_API_KEY` _(optional)_
- `OPENROUTER_API_KEY` _(optional)_

---

## Quickstart

```bash
# 1. Clone and enter the repo
git clone <repo-url> agentflow && cd agentflow

# 2. Create your env file and fill in API keys
cp deploy/.env.example deploy/.env
$EDITOR deploy/.env          # set OPENAI_API_KEY at minimum

# 3. Start the full stack (Postgres + pgvector, Redis, API, worker, MCP HTTP server)
make dev
# Prints: AgentFlow up. API on 8000
# Also prints: your seed API key — copy it!

# 4. Smoke test
export AF_KEY=af-<your-printed-key>
curl -s -H "Authorization: Bearer $AF_KEY" http://localhost:8000/health/ready | jq
# {"status":"ok","components":{"postgres":"ok","redis":"ok"}}

# 5. Create a session
SESSION=$(curl -s -X POST http://localhost:8000/sessions \
  -H "Authorization: Bearer $AF_KEY" \
  -H "Content-Type: application/json" \
  -d '{"metadata":{}}' | jq -r '.id')

# 6. Submit a task
TASK=$(curl -s -X POST http://localhost:8000/tasks \
  -H "Authorization: Bearer $AF_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d "{\"session_id\":\"$SESSION\",\"task_class\":\"single_tool\",\"input\":{\"message\":\"hello\"}}" \
  | jq -r '.id')

# 7. Poll for result
curl -s http://localhost:8000/tasks/$TASK \
  -H "Authorization: Bearer $AF_KEY" | jq '{status, output}'
```

---

## Local Dev Without Docker

Use this when iterating quickly without rebuilding containers:

```bash
# 1. Install Python deps
uv sync --extra dev

# 2. Start only infrastructure (Postgres + Redis)
docker compose -f deploy/docker-compose.yml up -d postgres redis

# 3. Set local env vars (point to localhost instead of container hostnames)
export DATABASE_URL="postgresql+psycopg://agentflow:agentflow@localhost:5432/agentflow"
export DATABASE_DSN_SYNC="postgresql://agentflow:agentflow@localhost:5432/agentflow"
export REDIS_URL="redis://localhost:6379/0"
export OPENAI_API_KEY="sk-..."

# 4. Apply migrations
alembic upgrade head

# 5. Seed an API key
python -m app.cli seed-key --user-id dev

# 6. Start API and worker in separate terminals
make api      # terminal 1
make worker   # terminal 2
```

---

## Configuration

All settings live in `app/config.py` as a `pydantic-settings` `Settings` object.
Values are read from environment variables or `deploy/.env`.

### Core

| Variable | Default | Description |
|----------|---------|-------------|
| `ENV` | `dev` | `dev`, `test`, or `prod` |
| `LOG_LEVEL` | `INFO` | Structlog log level |
| `SERVICE_NAME` | `agentflow` | Service name in logs and OTel traces |
| `API_HOST` | `0.0.0.0` | Uvicorn bind host |
| `API_PORT` | `8000` | Uvicorn bind port |

### Database

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | — | Async SQLAlchemy DSN (`postgresql+psycopg://...`) |
| `DATABASE_DSN_SYNC` | — | Sync DSN used by LangGraph Postgres checkpointer |
| `POSTGRES_USER` | `agentflow` | Postgres user (compose only) |
| `POSTGRES_PASSWORD` | `agentflow` | Postgres password (compose only) |
| `POSTGRES_DB` | `agentflow` | Postgres database (compose only) |

### Redis / Queue

| Variable | Default | Description |
|----------|---------|-------------|
| `REDIS_URL` | `redis://redis:6379/0` | Redis connection URL |
| `QUEUE_STREAM` | `queue:tasks` | Redis Streams stream name |
| `QUEUE_DLQ_STREAM` | `queue:tasks:dlq` | Dead-letter stream name |
| `QUEUE_CONSUMER_GROUP` | `agentflow-workers` | Consumer group name |

### Concurrency

Configured via `ConcurrencyConfig` (nested under `concurrency.*`):

| Setting | Default | Description |
|---------|---------|-------------|
| `per_session_max_inflight` | `4` | Max concurrent tasks per session (worker-side semaphore + API 429) |
| `per_tool_max_inflight` | `8` | Max concurrent calls to any single MCP tool |
| `dead_letter_after_attempts` | `5` | Task attempts before moving to DLQ |
| `worker_batch_size` | `4` | Tasks claimed per XREADGROUP call |
| `worker_consumer_block_ms` | `5000` | XREADGROUP block timeout (ms) |

### LLM Providers

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | OpenAI key — also used for `text-embedding-3-small` embeddings |
| `ANTHROPIC_API_KEY` | Anthropic key |
| `OPENROUTER_API_KEY` | OpenRouter key (uses OpenAI-compatible API) |

### Validator

| Variable | Default | Description |
|----------|---------|-------------|
| `VALIDATOR_MODE` | `rules` | `rules` (JSON-schema), `llm`, or `hybrid` |

### Observability

| Variable | Default | Description |
|----------|---------|-------------|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | _(none)_ | OTLP endpoint; if unset, traces go to stdout |
| `OTEL_TRACES_SAMPLER_ARG` | `1.0` | Sampling ratio (`1.0` = 100%) |

### Streaming

| Setting | Default | Description |
|---------|---------|-------------|
| `STREAM_KEEPALIVE_SECONDS` | `15` | SSE keepalive heartbeat interval |

---

## API Reference

All routes (except health) require `Authorization: Bearer <key>`.

### Health

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health/live` | Process is up (no dependency check) |
| `GET` | `/health/ready` | Postgres + Redis reachable |

```bash
curl http://localhost:8000/health/ready
# {"status":"ok","components":{"postgres":"ok","redis":"ok"}}
```

### Sessions

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/sessions` | Create a session |

```bash
# Create session
curl -X POST http://localhost:8000/sessions \
  -H "Authorization: Bearer $AF_KEY" \
  -H "Content-Type: application/json" \
  -d '{"metadata": {"user": "alice", "app": "my-app"}}'
# {"id":"<uuid>","user_id":"...","metadata":{...},"created_at":"..."}
```

### Tasks

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/tasks` | Submit a task (returns `202 Accepted`) |
| `GET` | `/tasks/{id}` | Get task status and output |
| `GET` | `/tasks` | List tasks (filterable by `session_id`, `status`, `limit`) |
| `POST` | `/tasks/{id}/cancel` | Request task cancellation |

**Submit a task:**
```bash
curl -X POST http://localhost:8000/tasks \
  -H "Authorization: Bearer $AF_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{
    "session_id": "<session-uuid>",
    "task_class": "single_tool",
    "input": {"message": "hello world"},
    "memory_disabled": false
  }'
# {"id":"<task-uuid>","status":"queued", ...}
```

**Task statuses:** `queued` → `running` → `completed` | `failed` | `cancelled` | `waiting_retry`

**Cancel a task:**
```bash
curl -X POST http://localhost:8000/tasks/<task-id>/cancel \
  -H "Authorization: Bearer $AF_KEY"
```
Cancellation is cooperative — the worker checks the flag between graph nodes. Already-terminal tasks are returned as-is.

**Idempotency:** Send the same `Idempotency-Key` header on repeat calls. Within 24 hours, the original task row is returned with `200 OK` — no duplicate is created.

**Backpressure:** If a session already has `per_session_max_inflight` running tasks, `POST /tasks` returns `429 Too Many Requests` with `Retry-After: 5`.

### Streaming (SSE)

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/stream/{session_id}` | Server-Sent Events for all task lifecycle events in a session |

```bash
curl -N http://localhost:8000/stream/<session-id> \
  -H "Authorization: Bearer $AF_KEY"
# event: message
# data: {"event":"task.status","data":{"task_id":"...","status":"running"},"ts":"..."}
#
# event: message
# data: {"event":"task.done","data":{"task_id":"...","output":{...}},"ts":"..."}
#
# event: keepalive
# data:
```

**Event types:** `task.status`, `task.token`, `task.tool`, `task.done`, `task.error`

### Metrics

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/metrics` | Prometheus text format metrics |

```bash
curl http://localhost:8000/metrics | grep agentflow
```

---

## Task Classes

| Class | Description | Use case |
|-------|-------------|----------|
| `single_tool` | Routes input to one MCP tool, returns its output | Echo, lookup, single API call |
| `multi_step` | Supervisor plans a sequence of tool calls; each step executed in order | Research, multi-stage transforms |
| `memory_dependent` | Retrieves prior session context before planning | Follow-up questions, personalization |

Set `memory_disabled: true` in the task payload to bypass memory retrieval and persistence (useful for benchmarking or when memory is not relevant).

---

## MCP Tool Servers

AgentFlow integrates MCP servers via `langchain-mcp-adapters`. Two are included for development:

| Server | Type | Address |
|--------|------|---------|
| `echo_stdio` | local stdio | spawned in-process |
| `echo_http` | remote HTTP (Streamable HTTP) | `http://mcp_http:9000/mcp` |

### Adding a custom MCP server

Configure in `deploy/.env` (or via `Settings`):

```python
# In app/config.py Settings — add to mcp_servers list
MCPServerConfig(
    name="my_server",
    transport="streamable_http",
    url="http://my-mcp-host:8080/mcp",
)
```

### Allowlists

Control which agent roles can call which tools:

```python
# In Settings — mcp_allowlists
{
    "tool_worker": ["echo", "search"],   # tool_worker can only call these tools
    "supervisor":  [],                    # empty list = block all
}
# Absent key = allow all tools for that role
```

Unauthorized calls are blocked, logged to `tool_runs`, and raise `MCPUnauthorizedError`.

### tool_runs audit table

Every tool invocation writes a row with: `server`, `tool`, `agent_role`, `input_hash`, `output_hash`, `latency_ms`, `retry_count`, `error`. Useful for debugging and cost accounting.

---

## Memory System

Memory retrieval follows a three-tier chain on every `retrieve_memory` graph node:

```
1. Hot cache   — Redis sorted set (sub-millisecond)
2. Structured  — Postgres JSONB facts keyed by session (recent task outputs)
3. Semantic    — pgvector HNSW cosine search (text-embedding-3-small, 1536-d)
```

Writing is gated by a 5-question rubric (`should_persist`):
- Task produced at least one worker result
- Final output is non-empty
- No worker errors
- Input was non-empty
- Not a trivial echo (for `single_tool` class)

Hot cache is invalidated on every memory write so the next task gets fresh hits.

**`memory_disabled: true`** skips all retrieval and writing — no Redis or Postgres memory traffic.

**Cleanup:** `app/workers/cleanup.py` contains a stub `DELETE WHERE expires_at <= NOW()` — wire to a cron/scheduler to expire old semantic memories.

---

## Streaming (SSE)

Connect once per session and receive all task events in real time:

```javascript
const es = new EventSource(
  `http://localhost:8000/stream/${sessionId}`,
  { headers: { Authorization: `Bearer ${apiKey}` } }
);
es.onmessage = (e) => {
  const evt = JSON.parse(e.data); // { event, data, ts }
  console.log(evt.event, evt.data);
};
```

A `:keepalive` event is sent every 15 seconds (configurable) to keep proxies from closing the connection.

---

## Observability

### Logs

Structured JSON via `structlog`. Every log line includes `request_id` and `task_id` context vars set automatically by middleware and the worker.

```bash
docker compose -f deploy/docker-compose.yml logs -f api worker
```

### Metrics

Prometheus metrics at `GET /metrics`:

| Metric | Type | Labels |
|--------|------|--------|
| `agentflow_tasks_submitted_total` | Counter | `user_id` |
| `agentflow_tasks_completed_total` | Counter | `status` |
| `agentflow_graph_step_seconds` | Histogram | `node` |
| `agentflow_mcp_tool_seconds` | Histogram | `server`, `tool`, `status` |
| `agentflow_queue_depth` | Gauge | `stream` |
| `agentflow_worker_inflight` | Gauge | — |
| `agentflow_task_dispatch_latency_seconds` | Histogram | — |
| `agentflow_session_inflight` | Gauge | `session_id` |

### Traces (OpenTelemetry)

Spans cover: `task.execute` (runner) → `graph.<node>` (each node) → `mcp.tool_call` (each MCP invocation).

To export to an OTLP backend (e.g., Jaeger, Honeycomb, Grafana Tempo):

```bash
# In deploy/.env
OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318
OTEL_TRACES_SAMPLER_ARG=0.1   # 10% sampling in prod
```

Without an endpoint, traces are printed to stdout (useful for development).

---

## Benchmarks

### Load benchmark (k6)

Requires [k6](https://k6.io/docs/get-started/installation/) installed.

```bash
make dev           # stack must be running
export AF_KEY=af-<key>
make bench-load    # 50 → 100 → 250 → 500 VU staged ramp
```

Thresholds: p95 < 500 ms, p99 < 1000 ms, error rate < 1%. Results written to `benchmarks/reports/load_<timestamp>.json`.

### Accuracy benchmark

Runs 30 frozen scenarios (10 per task class) twice — once with memory on, once off — and reports accuracy lift.

```bash
export AF_KEY=af-<key>
make bench-acc
```

Requires `OPENAI_API_KEY` for LLM-as-judge scoring on multi-step and memory-dependent scenarios. Results written to `benchmarks/reports/accuracy_<timestamp>.json`.

See `benchmarks/reports/phase6_gap_report.md` for benchmark targets and current measurement status.

### Demo script

Exercises all four Phase 6 demo scenarios end-to-end:

```bash
export AF_KEY=af-<key>
make demo
```

Scenarios: parallel workers (8 concurrent tasks), MCP echo execution, checkpoint recovery, memory-assisted follow-up vs `memory_disabled`.

---

## Testing

```bash
# Unit tests only (no infrastructure required)
pytest tests/unit -q

# All tests (integration tests skip automatically if Docker is not running)
make test

# With coverage
pytest --cov=app --cov-report=term-missing -q
```

Integration tests use `testcontainers` and are guarded with `pytest.mark.skipif(not _docker_running())` — they are safe to run in any environment.

---

## Make Targets

| Target | Effect |
|--------|--------|
| `dev` | `up` + `migrate` + `seed` — full stack ready |
| `up` | `docker compose up -d --build` |
| `down` | Tear down stack and wipe volumes |
| `migrate` | `alembic upgrade head` inside api container |
| `seed` | Issue one API key (printed once, store it) |
| `api` | Run uvicorn locally (requires local env vars) |
| `worker` | Run worker process locally |
| `test` | `pytest -q` |
| `lint` | `ruff check app tests` |
| `format` | `ruff format app tests` |
| `demo` | `scripts/demo.py` — requires `AF_KEY=<key>` |
| `bench-load` | k6 load benchmark — requires k6 + `AF_KEY=<key>` |
| `bench-acc` | Accuracy harness — requires `AF_KEY=<key>` |

---

## Project Layout

```
app/
  api/            routes_sessions.py  routes_tasks.py  routes_stream.py
                  routes_health.py    routes_metrics.py  deps.py  events.py
  orchestrator/   graph.py  state.py  nodes.py  routing.py  graph_runner.py  checkpoints.py
  agents/         supervisor.py  tool_worker.py  memory_agent.py  validator.py
  mcp/            registry.py  client.py  policies.py
  memory/         structured.py  semantic.py  redis_hot.py  redis_keys.py
  workers/        runner.py  queue.py  cleanup.py
  models/         api.py  db.py
  observability/  setup.py  logging.py  metrics.py  tracing.py
  security/       (API key hashing + verification)
  config.py       pydantic-settings — all tunables
  cli.py          `python -m app.cli seed-key`
  main.py         FastAPI app factory
  db.py           SQLAlchemy async engine + session factory
  redis_client.py Redis connection pool

migrations/
  versions/0001_baseline.py   full hand-written Alembic migration

deploy/
  docker-compose.yml   api + worker + postgres/pgvector + redis + mcp_http
  Dockerfile
  .env.example

mcp_servers/
  echo_stdio.py    local stdio MCP server (FastMCP)
  echo_http.py     remote HTTP MCP server (FastMCP, port 9000)

benchmarks/
  load/            dispatch.js  (k6 staged ramp)
  accuracy/        harness.py + scenarios/*.json (30 tasks)
  reports/         generated output (gitignored except README)

scripts/
  demo.py          Phase 6 end-to-end demo

tests/
  unit/            test_config.py  test_security.py  test_queue_unpack.py
                   test_graph_routing.py  test_mcp_allowlist.py  test_memory_agent.py
  integration/     test_task_handoff.py  test_checkpoint_survival.py  test_mcp_tool_runs.py
```
