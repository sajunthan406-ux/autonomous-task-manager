import uuid
import logging
from typing import Dict, Any, List
from fastapi import FastAPI, BackgroundTasks, HTTPException, status, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.exceptions import RequestValidationError
from app.schemas import (
    TaskSubmitRequest, TaskSubmitResponse,
    TaskStatusResponse, SubtaskSummary,
    TaskApprovalRequest, TaskApprovalResponse,
    TaskCancelRequest, TaskCancelResponse,
    TaskTraceResponse, TaskReportResponse,
    HealthResponse, TaskStatus, SubtaskStatus
)
from app.memory import (
    init_db, save_task, update_task_status, get_task,
    save_subtasks, get_subtasks, update_subtask,
    add_audit_event, get_audit_events, record_approval, get_approval,
    get_db_connection
)
from app.planner import plan_task
from app.agent import run_agent_loop
from app.safety import compute_payload_hash

# Setup safe structured logging without secrets
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("autonomous-task-manager")

from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("Database and tables initialized.")
    yield

app = FastAPI(
    title="Autonomous Task Manager API",
    version="1.0.0",
    description="Agentic AI Autonomous Task Manager with deterministic planning, safety gates, fault tolerance, and audit logging.",
    docs_url="/doc",
    lifespan=lifespan
)

@app.get("/", include_in_schema=False)
def root_redirect():
    return RedirectResponse(url="/doc")

@app.get("/docs", include_in_schema=False)
def docs_redirect():
    return RedirectResponse(url="/doc")

# Custom exception handlers ensuring no stack traces are leaked to clients
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": "Schema validation error", "errors": exc.errors()}
    )

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail}
    )

@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.error("Unexpected error occurred: %s", str(exc))
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error occurred."}
    )

@app.get("/health", response_model=HealthResponse)
def get_health():
    db_status = "healthy"
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        conn.close()
    except Exception as e:
        db_status = f"unhealthy: {str(e)}"

    return HealthResponse(
        status="healthy" if db_status == "healthy" else "degraded",
        service="autonomous-task-manager",
        database=db_status,
        agent="ready"
    )

@app.post("/task/submit", response_model=TaskSubmitResponse, status_code=status.HTTP_202_ACCEPTED)
def submit_task(request: TaskSubmitRequest, background_tasks: BackgroundTasks):
    task_id = f"task-{uuid.uuid4().hex[:8]}"

    # Validate non-empty / valid instruction
    if not request.instruction.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Instruction cannot be empty or blank.")

    context_dict = request.context.model_dump() if request.context else {}

    # Persist task in planning state
    save_task(
        task_id=task_id,
        instruction=request.instruction,
        user_id=request.user_id,
        context=context_dict,
        approval_policy=request.approval_policy,
        status=TaskStatus.PLANNING,
        progress=0
    )
    add_audit_event(task_id, "task_submitted", {
        "instruction": request.instruction,
        "user_id": request.user_id,
        "context": context_dict
    })

    # Generate plan
    try:
        subtasks = plan_task(request.instruction, context_dict)
    except Exception as exc:
        update_task_status(task_id, TaskStatus.FAILED)
        add_audit_event(task_id, "planning_failed", {"error": str(exc)})
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Planning error: {str(exc)}")

    # Save subtasks
    save_subtasks(task_id, subtasks)
    add_audit_event(task_id, "plan_created", {
        "subtask_count": len(subtasks),
        "subtasks": [{"id": s["id"], "action": s["action"], "name": s["name"]} for s in subtasks]
    })

    # Dispatch agent loop to background
    background_tasks.add_task(run_agent_loop, task_id)

    return TaskSubmitResponse(
        task_id=task_id,
        status=TaskStatus.PLANNING.value,
        message="Task submitted and planning completed; execution dispatched."
    )

@app.get("/task/{task_id}/status", response_model=TaskStatusResponse)
def get_task_status(task_id: str):
    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Task '{task_id}' not found.")

    subtasks = get_subtasks(task_id)
    summaries = [
        SubtaskSummary(id=st["id"], name=st["name"], status=st["status"])
        for st in subtasks
    ]

    pending_approvals = []
    for st in subtasks:
        if st["status"] == SubtaskStatus.AWAITING_APPROVAL.value:
            pending_approvals.append({
                "subtask_id": st["id"],
                "name": st["name"],
                "action": st["action"],
                "arguments": st.get("arguments", {}),
                "payload_hash": compute_payload_hash(st.get("arguments", {}))
            })

    return TaskStatusResponse(
        task_id=task_id,
        status=task["status"],
        progress=task["progress"],
        subtasks=summaries,
        pending_approvals=pending_approvals
    )

@app.post("/task/{task_id}/approve", response_model=TaskApprovalResponse)
def approve_subtask(task_id: str, request: TaskApprovalRequest, background_tasks: BackgroundTasks):
    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Task '{task_id}' not found.")

    if task["status"] == TaskStatus.CANCELLED.value:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cannot approve subtask on a cancelled task.")

    subtasks = get_subtasks(task_id)
    target_st = next((s for s in subtasks if s["id"] == request.subtask_id), None)
    if not target_st:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Subtask '{request.subtask_id}' not found.")

    # Idempotency check: if already approved/rejected with same decision
    existing_approval = get_approval(task_id, request.subtask_id)
    if existing_approval and existing_approval.get("decision") == request.decision.value:
        return TaskApprovalResponse(
            task_id=task_id,
            subtask_id=request.subtask_id,
            status=task["status"],
            message=f"Subtask '{request.subtask_id}' already has recorded decision '{request.decision.value}' (Idempotent)."
        )

    current_hash = compute_payload_hash(target_st.get("arguments", {}))
    record_approval(
        task_id=task_id,
        subtask_id=request.subtask_id,
        payload_hash=current_hash,
        decision=request.decision.value,
        approver="authorized-user",
        comment=request.comment or "",
        action_summary=f"Decision {request.decision.value} for subtask {target_st['name']}"
    )

    add_audit_event(task_id, "approval_decision_recorded", {
        "subtask_id": request.subtask_id,
        "decision": request.decision.value,
        "payload_hash": current_hash,
        "comment": request.comment
    })

    if request.decision.value == "approve":
        update_subtask(task_id, request.subtask_id, {
            "status": SubtaskStatus.PENDING.value,
            "error": None
        })
        # Resume agent execution loop
        background_tasks.add_task(run_agent_loop, task_id)
        return TaskApprovalResponse(
            task_id=task_id,
            subtask_id=request.subtask_id,
            status=TaskStatus.RUNNING.value,
            message="Approval granted. Subtask queued and agent execution resumed."
        )
    else:
        update_subtask(task_id, request.subtask_id, {
            "status": SubtaskStatus.FAILED.value,
            "error": f"Rejected by human approver: {request.comment}"
        })
        background_tasks.add_task(run_agent_loop, task_id)
        return TaskApprovalResponse(
            task_id=task_id,
            subtask_id=request.subtask_id,
            status=TaskStatus.RUNNING.value,
            message="Subtask rejected. Dependent tasks will be blocked and task terminated."
        )

@app.post("/task/{task_id}/cancel", response_model=TaskCancelResponse)
def cancel_task(task_id: str, request: TaskCancelRequest):
    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Task '{task_id}' not found.")

    if task["status"] in (TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot cancel task in '{task['status']}' state."
        )

    # Immediately set task status to CANCELLED in DB
    update_task_status(task_id, TaskStatus.CANCELLED)
    add_audit_event(task_id, "task_cancelled", {
        "reason": request.reason
    })

    # Mark all currently pending or awaiting approval subtasks as SKIPPED
    subtasks = get_subtasks(task_id)
    for st in subtasks:
        if st["status"] in (SubtaskStatus.PENDING.value, SubtaskStatus.AWAITING_APPROVAL.value):
            update_subtask(task_id, st["id"], {
                "status": SubtaskStatus.SKIPPED.value,
                "error": f"Cancelled: {request.reason}"
            })

    return TaskCancelResponse(
        task_id=task_id,
        status=TaskStatus.CANCELLED.value,
        message="Task cancelled successfully. No further subtasks will be executed."
    )

@app.get("/task/{task_id}/trace", response_model=TaskTraceResponse)
def get_task_trace(task_id: str):
    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Task '{task_id}' not found.")

    subtasks = get_subtasks(task_id)
    events = get_audit_events(task_id)

    return TaskTraceResponse(
        task_id=task_id,
        status=task["status"],
        plan=subtasks,
        audit_log=events
    )

@app.get("/task/{task_id}/report", response_model=TaskReportResponse)
def get_task_report(task_id: str):
    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Task '{task_id}' not found.")

    subtasks = get_subtasks(task_id)
    events = get_audit_events(task_id)

    completed = [s for s in subtasks if s["status"] == SubtaskStatus.COMPLETED.value]
    pending = [s for s in subtasks if s["status"] in (SubtaskStatus.PENDING.value, SubtaskStatus.RUNNING.value)]
    failed = [s for s in subtasks if s["status"] == SubtaskStatus.FAILED.value]
    approval_required = [s for s in subtasks if s["approval_required"]]
    blocked_missing_input = [s for s in subtasks if s["status"] == SubtaskStatus.BLOCKED.value or s.get("missing_inputs")]

    recovery_actions = []
    for ev in events:
        if ev["event_type"] in ("subtask_attempt_failed", "chaos_injected_timeout", "subtask_blocked_by_dependency"):
            recovery_actions.append(ev)

    # Determine recommended next action
    next_action = None
    if task["status"] == TaskStatus.AWAITING_APPROVAL.value:
        next_action = "Review and approve/reject pending action via POST /task/{task_id}/approve"
    elif blocked_missing_input:
        missing_keys = []
        for b in blocked_missing_input:
            missing_keys.extend(b.get("missing_inputs", []))
        next_action = f"Provide missing inputs ({', '.join(set(missing_keys))}) and resubmit task"
    elif failed:
        next_action = "Review failed subtasks in trace audit log and retry with corrected parameters"
    elif task["status"] == TaskStatus.COMPLETED.value:
        next_action = "Review generated deliverables and proceed with next project milestone"

    return TaskReportResponse(
        task_id=task_id,
        status=task["status"],
        instruction=task["instruction"],
        completed=completed,
        pending=pending,
        failed=failed,
        approval_required=approval_required,
        blocked_missing_input=blocked_missing_input,
        recovery_actions=recovery_actions,
        next_action=next_action,
        created_at=task["created_at"],
        updated_at=task["updated_at"]
    )
