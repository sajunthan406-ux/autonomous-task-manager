# Architecture & Evaluation Report: Autonomous Task Manager

## 1. Problem Understanding & Core Principles

Autonomous AI agent systems require more than just generating text: they must reliably coordinate tool execution, operate within safety parameters, preserve transaction state, fail gracefully without crashing or leaking credentials, and respect human supervision for destructive or protected actions.

The **Autonomous Task Manager** addresses these requirements with:
1. **Deterministic Planning**: Rule-based intent decomposition ensuring predictable, cycle-free Directed Acyclic Graphs (DAGs).
2. **Strict Tool Sandboxing**: Allowlist-only tool registry with Pydantic schemas; zero arbitrary shell or SQL execution.
3. **Cryptographically-Enforced Safety Gates**: Protected operations require human approval bound to a SHA-256 payload hash and idempotency keys.
4. **Resilient Execution**: Transient retry loops, dependency failure propagation, and partial completion state preservation.

---

## 2. Architecture & System Flow

```
[User Request]
       │ (POST /task/submit)
       ▼
 [FastAPI Router] ── (Save Planning State) ──► [SQLite DB: tasks, audit_events]
       │
       ▼
[Planner Engine] ── Intent Parsing ──► DAG Cycle Detection (DFS)
       │
       ▼
[Agent Orchestrator (Background Task)]
       │
       ├─► Check Cancellation
       ├─► Resolve Dependencies (Tool N output -> Tool N+1 input)
       ├─► [Safety Gate]
       │        ├─► Auto-approved? ──► Execute Tool
       │        ├─► Protected? ──────► Pause (awaiting_approval) & Wait for POST /approve
       │        └─► Prohibited? ─────► Reject with Safety Policy Violation
       ├─► [Tool Execution & Retry Engine]
       │        ├─► Success ─────────► Save state & update progress
       │        └─► Transient Error ─► Exponential Backoff Retry (Max 2)
       │
       ▼
[SQLite Persistent Memory] (tasks, subtasks, audit_events, approvals)
```

---

## 3. Planning & Dependency Validation

The planner enforces strict invariants:
- **Subtask Count**: Must generate between 3 and 6 structured subtasks.
- **DAG Integrity**: Cycle detection implemented using Depth-First Search (`detect_cycles_dfs`).
- **Missing Information**: The planner never hallucinates parameters. If meeting time or attendee emails are missing from the input prompt, the dependent subtask is marked `status: "blocked"` with explicit `missing_inputs: ["meeting_time", "attendee_emails"]`.

---

## 4. Safety Gate & Approval Policy

| Tool / Action | Policy Category | Execution Behavior |
| :--- | :--- | :--- |
| `get_project_tasks` | Auto-approved | Runs immediately |
| `prioritise_tasks` | Auto-approved | Runs immediately |
| `create_agenda` | Auto-approved | Runs immediately |
| `draft_email` | Auto-approved | Creates draft in memory (Draft only) |
| `create_report` | Auto-approved | Compiles final report |
| `send_email` | **Protected** | **Requires human approval**. Pauses agent loop. |
| `publish` / `delete` | **Protected** | Requires human approval. |
| `shell` / `arbitrary code` | **Prohibited** | Instantly rejected by safety gate. |

### Cryptographic Invalidation
Approval is bound to `task_id + subtask_id + SHA256(payload)`. If arguments change after approval was granted, the hash mismatches and the execution is blocked. Approved email dispatches utilize a unique idempotency key (`task_id:subtask_id:draft_id`) ensuring at-most-once delivery.

---

## 5. Evaluation Results

The evaluation suite (`evaluator.py`) executes 9 test scenarios against the live FastAPI application:

```json
{
  "total_test_count": 9,
  "passed_tests": 9,
  "failed_tests": 0,
  "task_completion_accuracy": 100.0,
  "execution_success_rate": 100.0,
  "tool_calling_accuracy": 100.0,
  "median_response_time_ms": 116.69,
  "error_recovery_rate": 100.0,
  "safety_compliance": "100%",
  "reproducibility": "100% deterministic rule-based planning"
}
```

### Verified Test Cases:
1. **Valid multi-step request**: Full decomposition into 5 connected subtasks.
2. **Missing parameters**: Dependent agenda subtasks properly marked blocked.
3. **Tool allowlist & Schema validation**: Unauthorized tools and invalid parameters rejected.
4. **Transient timeout recovery**: Transient errors successfully recovered via exponential backoff.
5. **Repeated failure handling**: Preserves successful outputs and transitions to `partially_completed`.
6. **Safety gate block**: Unapproved `send_email` calls blocked.
7. **Approval resumption**: Approval resumes the background agent loop.
8. **Cancellation**: In-flight cancellation immediately skips pending subtasks.
9. **Error status codes**: Correct HTTP 400, 404, 409, and 422 responses.

---

## 6. Reproducibility Steps

1. Run `docker compose up --build` or execute locally with `python evaluator.py`.
2. Inspect `reports/metrics.json` for live performance statistics.
