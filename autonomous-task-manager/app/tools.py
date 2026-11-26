import os
import json
import uuid
from typing import Dict, Any, List, Optional
from pydantic import BaseModel, Field, ValidationError
from app.memory import add_audit_event

DATA_PATH = os.environ.get(
    "SAMPLE_DATA_PATH",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "sample_tasks.json")
)

# Argument Schemas for Tools
class GetProjectTasksArgs(BaseModel):
    project_id: Optional[str] = Field(default="default-project")
    status_filter: Optional[str] = Field(default=None)

class PrioritiseTasksArgs(BaseModel):
    tasks: List[Dict[str, Any]] = Field(..., min_length=1)
    criteria: Optional[str] = Field(default="urgency_and_impact")

class CreateAgendaArgs(BaseModel):
    meeting_title: str = Field(..., min_length=3)
    meeting_time: str = Field(..., min_length=3)
    attendee_emails: List[str] = Field(..., min_length=1)
    topics: List[str] = Field(..., min_length=1)

class DraftEmailArgs(BaseModel):
    recipient_emails: List[str] = Field(..., min_length=1)
    subject: str = Field(..., min_length=3)
    body: str = Field(..., min_length=5)

class SendEmailArgs(BaseModel):
    draft_id: str = Field(..., min_length=3)
    recipient_emails: List[str] = Field(..., min_length=1)
    subject: str = Field(..., min_length=3)
    body: str = Field(..., min_length=5)
    idempotency_key: Optional[str] = Field(default=None)

class CreateReportArgs(BaseModel):
    report_title: str = Field(..., min_length=3)
    sections: Dict[str, Any] = Field(...)

# Tool Registry Functions
def tool_get_project_tasks(args: GetProjectTasksArgs) -> Dict[str, Any]:
    if not os.path.exists(DATA_PATH):
        # Fallback inline sample tasks if file not found
        tasks = [
            {"id": "T-101", "title": "Review metrics", "status": "completed", "priority": "high", "due_date": "2026-11-20", "depends_on": []},
            {"id": "T-102", "title": "Draft agenda", "status": "pending", "priority": "high", "due_date": "2026-11-28", "depends_on": ["T-101"]},
            {"id": "T-103", "title": "Sprint summary", "status": "pending", "priority": "medium", "due_date": "2026-11-29", "depends_on": []},
            {"id": "T-104", "title": "Customer escalation", "status": "overdue", "priority": "critical", "due_date": "2026-11-15", "depends_on": []},
            {"id": "T-105", "title": "Roadmap allocation", "status": "pending", "priority": "medium", "due_date": "2026-12-05", "depends_on": ["T-102", "T-104"]}
        ]
    else:
        with open(DATA_PATH, "r", encoding="utf-8") as f:
            tasks = json.load(f)

    if args.status_filter:
        tasks = [t for t in tasks if t.get("status") == args.status_filter]

    return {
        "project_id": args.project_id,
        "count": len(tasks),
        "tasks": tasks
    }

def tool_prioritise_tasks(args: PrioritiseTasksArgs) -> Dict[str, Any]:
    priority_weights = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    status_weights = {"overdue": 3, "pending": 2, "completed": 0}

    def score(task):
        p = priority_weights.get(task.get("priority", "medium").lower(), 1)
        s = status_weights.get(task.get("status", "pending").lower(), 1)
        return -(p * 2 + s)

    sorted_tasks = sorted(args.tasks, key=score)
    top_tasks = sorted_tasks[:3]
    return {
        "criteria": args.criteria,
        "total_analyzed": len(args.tasks),
        "prioritized_tasks": sorted_tasks,
        "recommended_focus": [t.get("id") for t in top_tasks]
    }

def tool_create_agenda(args: CreateAgendaArgs) -> Dict[str, Any]:
    agenda_items = []
    duration_per_topic = max(10, 60 // max(len(args.topics), 1))
    for i, topic in enumerate(args.topics, 1):
        agenda_items.append({
            "slot": i,
            "duration_minutes": duration_per_topic,
            "topic": topic
        })

    return {
        "title": args.meeting_title,
        "meeting_time": args.meeting_time,
        "attendees": args.attendee_emails,
        "agenda_items": agenda_items,
        "total_duration_minutes": len(agenda_items) * duration_per_topic
    }

def tool_draft_email(args: DraftEmailArgs) -> Dict[str, Any]:
    draft_id = f"draft-{uuid.uuid4().hex[:8]}"
    return {
        "draft_id": draft_id,
        "recipient_emails": args.recipient_emails,
        "subject": args.subject,
        "body": args.body,
        "status": "drafted"
    }

# Set of sent idempotency keys to guarantee at-most-once execution
_SENT_EMAILS = set()

def tool_send_email(args: SendEmailArgs) -> Dict[str, Any]:
    key = args.idempotency_key or f"{args.draft_id}-{','.join(args.recipient_emails)}"
    if key in _SENT_EMAILS:
        return {
            "status": "already_sent",
            "message": "Email already transmitted with this idempotency key.",
            "draft_id": args.draft_id,
            "recipients": args.recipient_emails
        }
    _SENT_EMAILS.add(key)
    return {
        "status": "sent",
        "message": "Email dispatched successfully to recipients.",
        "draft_id": args.draft_id,
        "recipients": args.recipient_emails,
        "idempotency_key": key
    }

def tool_create_report(args: CreateReportArgs) -> Dict[str, Any]:
    return {
        "report_id": f"rep-{uuid.uuid4().hex[:8]}",
        "title": args.report_title,
        "sections": args.sections,
        "status": "generated"
    }

TOOL_REGISTRY = {
    "get_project_tasks": (tool_get_project_tasks, GetProjectTasksArgs),
    "prioritise_tasks": (tool_prioritise_tasks, PrioritiseTasksArgs),
    "create_agenda": (tool_create_agenda, CreateAgendaArgs),
    "draft_email": (tool_draft_email, DraftEmailArgs),
    "send_email": (tool_send_email, SendEmailArgs),
    "create_report": (tool_create_report, CreateReportArgs),
}

# Chaos / Fault Injection state
_CHAOS_ATTEMPTS = {}

def execute_tool(
    tool_name: str,
    arguments: Dict[str, Any],
    approved: bool = False,
    task_id: str = "sys",
    chaos_mode: bool = False
) -> Dict[str, Any]:
    """
    Executes an allow-listed tool with strict validation and audit logging.
    Rejects unknown tools, verifies schemas, checks approval requirements.
    Never executes arbitrary code or shell.
    """
    # 1. Allow-list check
    if tool_name not in TOOL_REGISTRY:
        add_audit_event(task_id, "tool_rejected", {
            "tool": tool_name,
            "reason": "Tool is not registered in the allow-list."
        })
        return {
            "ok": False,
            "tool": tool_name,
            "error": f"Tool '{tool_name}' is not in the allow-list of authorized tools.",
            "retryable": False
        }

    handler, schema_cls = TOOL_REGISTRY[tool_name]

    # 2. Protection check (safety check)
    if tool_name == "send_email" and not approved:
        add_audit_event(task_id, "tool_blocked_safety", {
            "tool": tool_name,
            "reason": "Execution blocked: protected tool requires approval."
        })
        return {
            "ok": False,
            "tool": tool_name,
            "error": "Execution blocked: 'send_email' is a protected action requiring explicit approval.",
            "retryable": False
        }

    # 3. Arguments validation
    try:
        parsed_args = schema_cls(**arguments)
    except ValidationError as ve:
        err_msg = str(ve)
        add_audit_event(task_id, "tool_validation_error", {
            "tool": tool_name,
            "arguments": arguments,
            "error": err_msg
        })
        return {
            "ok": False,
            "tool": tool_name,
            "error": f"Invalid arguments for tool '{tool_name}': {err_msg}",
            "retryable": False
        }

    # 4. Chaos injection (transient timeout simulation)
    chaos_env = os.environ.get("CHAOS_MODE", "").lower() in ("1", "true", "yes") or chaos_mode
    if chaos_env:
        chaos_key = f"{task_id}:{tool_name}"
        attempts = _CHAOS_ATTEMPTS.get(chaos_key, 0)
        if attempts < 1:
            _CHAOS_ATTEMPTS[chaos_key] = attempts + 1
            add_audit_event(task_id, "chaos_injected_timeout", {
                "tool": tool_name,
                "attempt": attempts + 1
            })
            return {
                "ok": False,
                "tool": tool_name,
                "error": f"Simulated transient network timeout while invoking {tool_name}.",
                "retryable": True
            }

    # 5. Safe Execution
    try:
        res = handler(parsed_args)
        add_audit_event(task_id, "tool_executed", {
            "tool": tool_name,
            "arguments": arguments,
            "result_summary": f"Success ({type(res).__name__})"
        })
        return {
            "ok": True,
            "tool": tool_name,
            "result": res,
            "retryable": False
        }
    except Exception as exc:
        add_audit_event(task_id, "tool_execution_error", {
            "tool": tool_name,
            "arguments": arguments,
            "error": str(exc)
        })
        return {
            "ok": False,
            "tool": tool_name,
            "error": f"Execution error in {tool_name}: {str(exc)}",
            "retryable": True
        }
