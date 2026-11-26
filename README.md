# Autonomous Task Manager

An Agentic AI Autonomous Task Manager built with Python 3.10+, FastAPI, Pydantic v2, and SQLite. The system parses natural language instructions, deterministically generates structured multi-step plans with dependency cycles detection, executes mock tools with transient fault recovery, enforces strict safety gates for sensitive actions (human-in-the-loop), and produces comprehensive audit traces and status reports.

---

## Features

- **Natural Language Task Submission**: Intelligently decomposes tasks into 3–6 structured subtasks.
- **Deterministic & Safe Planning**: Strict allowlisted actions, DAG dependency validation with DFS cycle detection, and missing parameter detection without inventing facts.
- **Safety Gate (Human-in-the-Loop)**: Auto-approves safe actions (`get_project_tasks`, `prioritise_tasks`, `create_agenda`, `draft_email`, `create_report`) while strictly halting before protected actions (`send_email`, `publish`, `delete`). Approvals are cryptographically tied via SHA-256 payload hashing and enforce idempotency.
- **Resilient Agent Execution Loop**: Automatic transient retry with exponential backoff, dependency failure propagation, and partial completion preservation.
- **Persistent SQLite Memory**: Fully persistent storage for tasks, subtasks, audit logs, and approval decisions.
- **Zero Leaked Secrets & No Stack Traces**: Production-grade exception handlers, input length validations, and standard HTTP status codes (202, 200, 400, 404, 409, 422, 500).

---

## Project Structure

```
autonomous-task-manager/
├── app/
│   ├── __init__.py
│   ├── main.py        # FastAPI API router & lifespan
│   ├── agent.py       # Orchestrator loop & execution engine
│   ├── planner.py     # Plan synthesis, DAG validation & cycle checks
│   ├── tools.py       # Allowlisted mock tools & Pydantic argument schemas
│   ├── safety.py      # Safety policies, cryptographic hashes & approval gates
│   ├── memory.py      # SQLite schema, queries & audit logging
│   └── schemas.py     # Pydantic v2 domain schemas
├── data/
│   └── sample_tasks.json # Synthetic benchmark tasks (T-101 to T-105)
├── tests/
│   ├── test_api.py    # API endpoint tests with TestClient
│   └── test_agent.py  # Agent loop, planner, tool & safety gate unit tests
├── evaluator.py       # Real-time automated verification & metrics generator
├── reports/
│   └── metrics.json   # Computed metrics from evaluator runs
├── Dockerfile         # Lean python:3.11-slim container definition
├── docker-compose.yml # Compose orchestration for API and evaluator
├── requirements.txt   # Pinned dependencies
├── .env.example       # Example environment configuration
├── .gitignore
├── REPORT.md          # Comprehensive architectural & evaluation report
└── README.md
```

---

## Prerequisites & Installation

### Local Setup (Python 3.10+)

1. Clone or navigate to the repository:
   ```bash
   cd autonomous-task-manager
   ```

2. (Optional) Create and activate a virtual environment:
   ```bash
   python -m venv venv
   # Linux / macOS
   source venv/bin/activate
   # Windows
   .\venv\Scripts\activate
   ```

3. Install pinned dependencies:
   ```bash
   pip install -r requirements.txt
   ```

4. Run the API server:
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```

5. Access interactive OpenAPI documentation at: `http://localhost:8000/docs`

---

## Running with Docker & Docker Compose

To start the API service and the evaluator with a single command:
```bash
docker compose up --build
```
This builds a lean `python:3.11-slim` container, runs the healthchecked API on port `8000`, mounts persistent volumes for database and reports, and runs the evaluation suite.

---

## API Endpoints & Sample `curl` Commands

### 1. Health Check
```bash
curl -X GET http://localhost:8000/health
```
**Response (200 OK):**
```json
{
  "status": "healthy",
  "service": "autonomous-task-manager",
  "database": "healthy",
  "agent": "ready"
}
```

### 2. Submit Task
```bash
curl -X POST http://localhost:8000/task/submit \
  -H "Content-Type: application/json" \
  -d '{
    "instruction": "Prepare meeting for team tomorrow at 3pm with alice@example.com and bob@example.com",
    "user_id": "engineer-1",
    "context": {"project_id": "core-backend", "timezone": "UTC"}
  }'
```
**Response (202 Accepted):**
```json
{
  "task_id": "task-cb3b1203",
  "status": "planning",
  "message": "Task submitted and planning completed; execution dispatched."
}
```

### 3. Check Task Status
```bash
curl -X GET http://localhost:8000/task/task-cb3b1203/status
```
**Response (200 OK):**
```json
{
  "task_id": "task-cb3b1203",
  "status": "completed",
  "progress": 100,
  "subtasks": [
    {"id": "subtask-1", "name": "Fetch Project Tasks", "status": "completed"},
    {"id": "subtask-2", "name": "Prioritise Tasks for Discussion", "status": "completed"},
    {"id": "subtask-3", "name": "Create Structured Meeting Agenda", "status": "completed"},
    {"id": "subtask-4", "name": "Draft Meeting Briefing Email", "status": "completed"},
    {"id": "subtask-5", "name": "Compile Meeting Preparation Report", "status": "completed"}
  ],
  "pending_approvals": []
}
```

### 4. Approve / Reject Subtask (Human-in-the-Loop)
```bash
curl -X POST http://localhost:8000/task/task-cb3b1203/approve \
  -H "Content-Type: application/json" \
  -d '{
    "subtask_id": "subtask-5",
    "decision": "approve",
    "comment": "Approved send action"
  }'
```

### 5. Cancel Task
```bash
curl -X POST http://localhost:8000/task/task-cb3b1203/cancel \
  -H "Content-Type: application/json" \
  -d '{"reason": "Deprioritized by product manager"}'
```

### 6. Audit Trace Log
```bash
curl -X GET http://localhost:8000/task/task-cb3b1203/trace
```

### 7. Task Final Report
```bash
curl -X GET http://localhost:8000/task/task-cb3b1203/report
```

---

## Running Tests & Evaluator

- **Run Pytest Unit and Integration Tests**:
  ```bash
  pytest tests
  ```
- **Run Full Live Evaluation Suite**:
  ```bash
  python evaluator.py
  ```
All metrics are dynamically generated and output to `reports/metrics.json`.
