/**
 * AgentFlow load benchmark — staged concurrency ramp
 *
 * Stages: 50 → 100 → 250 → 500 virtual sessions
 *
 * Usage:
 *   k6 run benchmarks/load/dispatch.js \
 *       -e BASE_URL=http://localhost:8000 \
 *       -e API_KEY=af-<key>
 *
 * Thresholds (pass/fail criteria):
 *   p95 task submission latency < 500 ms
 *   p99 task submission latency < 1000 ms
 *   error rate < 1%
 */

import http from "k6/http";
import { check, sleep } from "k6";
import { Rate, Trend } from "k6/metrics";

// ---------------------------------------------------------------------------
// Custom metrics
// ---------------------------------------------------------------------------

const submitErrors = new Rate("submit_errors");
const pollErrors = new Rate("poll_errors");
const taskLatency = new Trend("task_e2e_ms", true);

// ---------------------------------------------------------------------------
// Scenario config
// ---------------------------------------------------------------------------

export const options = {
  stages: [
    { duration: "30s", target: 50 },   // ramp to 50 VUs
    { duration: "60s", target: 50 },   // hold at 50
    { duration: "30s", target: 100 },  // ramp to 100
    { duration: "60s", target: 100 },  // hold at 100
    { duration: "30s", target: 250 },  // ramp to 250
    { duration: "60s", target: 250 },  // hold at 250
    { duration: "30s", target: 500 },  // ramp to 500
    { duration: "60s", target: 500 },  // hold at 500
    { duration: "30s", target: 0 },    // ramp down
  ],
  thresholds: {
    http_req_duration: ["p(95)<500", "p(99)<1000"],
    submit_errors: ["rate<0.01"],
    poll_errors: ["rate<0.01"],
  },
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const API_KEY = __ENV.API_KEY || "af-test";

function authHeaders(idempotencyKey) {
  const h = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${API_KEY}`,
  };
  if (idempotencyKey) {
    h["Idempotency-Key"] = idempotencyKey;
  }
  return h;
}

function createSession() {
  const res = http.post(
    `${BASE_URL}/sessions`,
    JSON.stringify({ metadata: { src: "load_benchmark" } }),
    { headers: authHeaders() }
  );
  if (!check(res, { "session created": (r) => r.status === 201 })) {
    return null;
  }
  return res.json("id");
}

function submitTask(sessionId, taskClass, input) {
  const idempKey = `lb-${sessionId}-${Date.now()}-${Math.random()}`;
  const res = http.post(
    `${BASE_URL}/tasks`,
    JSON.stringify({
      session_id: sessionId,
      task_class: taskClass,
      input: input,
      memory_disabled: false,
    }),
    { headers: authHeaders(idempKey), timeout: "10s" }
  );
  submitErrors.add(res.status >= 400 && res.status !== 429);
  if (res.status === 429) {
    // Backpressure — expected under load; not counted as error
    return null;
  }
  if (!check(res, { "task accepted": (r) => r.status === 202 || r.status === 200 })) {
    return null;
  }
  return res.json("id");
}

function pollTask(taskId, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const res = http.get(`${BASE_URL}/tasks/${taskId}`, {
      headers: authHeaders(),
    });
    if (!check(res, { "poll ok": (r) => r.status === 200 })) {
      pollErrors.add(1);
      return null;
    }
    const data = res.json();
    if (["completed", "failed", "cancelled"].includes(data.status)) {
      return data;
    }
    sleep(0.5);
  }
  pollErrors.add(1);
  return null;
}

// ---------------------------------------------------------------------------
// Task input fixtures (one per class)
// ---------------------------------------------------------------------------

const FIXTURES = {
  single_tool: { message: "benchmark-echo" },
  multi_step: { questions: ["What is 2+2?", "Double that result."] },
  memory_dependent: {
    context_hint: "User previously chose Python",
    question: "What language did the user choose?",
  },
};

const TASK_CLASSES = Object.keys(FIXTURES);

// ---------------------------------------------------------------------------
// VU entrypoint
// ---------------------------------------------------------------------------

export default function () {
  const sessionId = createSession();
  if (!sessionId) {
    sleep(1);
    return;
  }

  // Each VU cycles through task classes to give even class distribution
  const taskClass = TASK_CLASSES[Math.floor(Math.random() * TASK_CLASSES.length)];
  const input = FIXTURES[taskClass];

  const t0 = Date.now();
  const taskId = submitTask(sessionId, taskClass, input);
  if (!taskId) {
    sleep(0.2);
    return;
  }

  const result = pollTask(taskId);
  if (result) {
    taskLatency.add(Date.now() - t0);
  }

  sleep(0.1);
}
