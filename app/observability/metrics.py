from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

REGISTRY = CollectorRegistry(auto_describe=True)

tasks_submitted_total = Counter(
    "agentflow_tasks_submitted_total",
    "Tasks submitted via API",
    labelnames=("user_id",),
    registry=REGISTRY,
)

tasks_completed_total = Counter(
    "agentflow_tasks_completed_total",
    "Tasks reaching terminal status",
    labelnames=("status",),
    registry=REGISTRY,
)

graph_step_seconds = Histogram(
    "agentflow_graph_step_seconds",
    "Graph node duration",
    labelnames=("node",),
    registry=REGISTRY,
)

mcp_tool_seconds = Histogram(
    "agentflow_mcp_tool_seconds",
    "MCP tool call duration",
    labelnames=("server", "tool", "status"),
    registry=REGISTRY,
)

queue_depth = Gauge(
    "agentflow_queue_depth",
    "Current depth of a Redis stream",
    labelnames=("stream",),
    registry=REGISTRY,
)

worker_inflight = Gauge(
    "agentflow_worker_inflight",
    "Tasks currently being processed by this worker",
    registry=REGISTRY,
)

task_dispatch_latency_seconds = Histogram(
    "agentflow_task_dispatch_latency_seconds",
    "Time from task queued to first worker claim",
    registry=REGISTRY,
)

session_inflight = Gauge(
    "agentflow_session_inflight",
    "In-flight tasks per session (sampled)",
    labelnames=("session_id",),
    registry=REGISTRY,
)
