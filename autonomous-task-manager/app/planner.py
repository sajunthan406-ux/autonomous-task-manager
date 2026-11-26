import re
import os
import json
from typing import List, Dict, Any, Tuple
from app.schemas import Subtask, SubtaskStatus
from app.safety import requires_approval
from app.tools import TOOL_REGISTRY

ALLOW_LISTED_ACTIONS = set(TOOL_REGISTRY.keys())

def detect_cycles_dfs(subtasks: List[Dict[str, Any]]) -> bool:
    """Detects cycles in subtask dependency graph using DFS. Returns True if cycle detected."""
    adj = {st["id"]: st.get("depends_on", []) for st in subtasks}
    visited = {}  # 0: unvisited, 1: visiting (in stack), 2: visited

    def dfs(node):
        visited[node] = 1
        for neighbor in adj.get(node, []):
            if neighbor not in visited:
                continue
            if visited[neighbor] == 1:
                return True
            if visited[neighbor] == 0:
                if dfs(neighbor):
                    return True
        visited[node] = 2
        return False

    for node in adj:
        visited[node] = 0

    for node in adj:
        if visited[node] == 0:
            if dfs(node):
                return True
    return False

def validate_plan(subtasks: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """
    Validates plan integrity:
    - 3-6 structured subtasks
    - Unique IDs
    - Dependencies reference existing subtasks
    - No cycles (DFS)
    - Allow-listed actions only
    - No duplicate actions
    """
    if len(subtasks) < 3 or len(subtasks) > 6:
        return False, f"Plan must contain between 3 and 6 subtasks, got {len(subtasks)}."

    ids = set()
    actions = set()

    for st in subtasks:
        sid = st.get("id")
        if not sid:
            return False, "Subtask missing ID."
        if sid in ids:
            return False, f"Duplicate subtask ID detected: '{sid}'."
        ids.add(sid)

        act = st.get("action")
        if not act or act not in ALLOW_LISTED_ACTIONS:
            return False, f"Action '{act}' is not an authorized allow-listed tool."
        if act in actions:
            return False, f"Duplicate action '{act}' detected in plan."
        actions.add(act)

    # Check dependencies reference existing IDs
    for st in subtasks:
        for dep in st.get("depends_on", []):
            if dep not in ids:
                return False, f"Subtask '{st['id']}' depends on unknown subtask '{dep}'."

    # Cycle detection
    if detect_cycles_dfs(subtasks):
        return False, "Cyclic dependency detected in execution plan."

    return True, "Plan validation passed."

def extract_entities_from_instruction(instruction: str) -> Dict[str, Any]:
    """
    Extracts meeting times, attendees, emails, or notes without inventing facts.
    """
    emails = re.findall(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', instruction)
    
    # Simple regex for time/date mentions like "tomorrow at 3pm", "2026-11-28 10:00", "at 2:00 PM"
    time_match = re.search(r'(?:at|on)\s+([0-9]{1,2}(?::[0-9]{2})?\s*(?:am|pm)?|[0-9]{4}-[0-9]{2}-[0-9]{2}(?:\s+[0-9]{1,2}:[0-9]{2})?)', instruction, re.IGNORECASE)
    meeting_time = time_match.group(1).strip() if time_match else None

    # Check if user explicitly mentioned "do not send" or "draft only"
    do_not_send = bool(re.search(r'\b(do not send|draft only|don\'t send|draft)\b', instruction, re.IGNORECASE))
    send_requested = bool(re.search(r'\b(send|notify|email|dispatch)\b', instruction, re.IGNORECASE)) and not do_not_send

    return {
        "emails": emails,
        "meeting_time": meeting_time,
        "send_requested": send_requested,
        "do_not_send": do_not_send
    }

def generate_meeting_prep_plan(instruction: str, context: Dict[str, Any]) -> List[Dict[str, Any]]:
    entities = extract_entities_from_instruction(instruction)
    project_id = context.get("project_id", "default-project")
    
    meeting_time = entities["meeting_time"]
    emails = entities["emails"]
    
    missing_inputs = []
    if not meeting_time:
        missing_inputs.append("meeting_time")
    if not emails:
        missing_inputs.append("attendee_emails")

    subtask_1 = {
        "id": "subtask-1",
        "name": "Fetch Project Tasks",
        "action": "get_project_tasks",
        "status": SubtaskStatus.PENDING.value,
        "priority": 1,
        "depends_on": [],
        "completion_condition": "Task list retrieved from project database",
        "approval_required": False,
        "arguments": {"project_id": project_id}
    }

    subtask_2 = {
        "id": "subtask-2",
        "name": "Prioritise Tasks for Discussion",
        "action": "prioritise_tasks",
        "status": SubtaskStatus.PENDING.value,
        "priority": 2,
        "depends_on": ["subtask-1"],
        "completion_condition": "Tasks ranked by urgency and impact",
        "approval_required": False,
        "arguments": {"criteria": "urgency_and_impact"}
    }

    agenda_args = {
        "meeting_title": "Project Alignment & Milestone Review",
        "meeting_time": meeting_time or "UNSPECIFIED",
        "attendee_emails": emails if emails else [],
        "topics": ["Sprint progress", "Blocker review", "Upcoming milestones"]
    }
    
    agenda_status = SubtaskStatus.BLOCKED.value if missing_inputs else SubtaskStatus.PENDING.value
    agenda_error = f"Blocked: Missing required inputs ({', '.join(missing_inputs)})" if missing_inputs else None

    subtask_3 = {
        "id": "subtask-3",
        "name": "Create Structured Meeting Agenda",
        "action": "create_agenda",
        "status": agenda_status,
        "priority": 3,
        "depends_on": ["subtask-2"],
        "completion_condition": "Timed agenda created with attendee schedule",
        "approval_required": False,
        "arguments": agenda_args,
        "missing_inputs": missing_inputs,
        "error": agenda_error
    }

    subtask_4 = {
        "id": "subtask-4",
        "name": "Draft Meeting Briefing Email",
        "action": "draft_email",
        "status": SubtaskStatus.PENDING.value,
        "priority": 4,
        "depends_on": ["subtask-3"],
        "completion_condition": "Email body drafted with agenda and priority tasks",
        "approval_required": False,
        "arguments": {
            "recipient_emails": emails if emails else ["team@example.com"],
            "subject": "Upcoming Meeting: Project Alignment & Agenda",
            "body": "Draft briefing pending agenda generation."
        }
    }

    plan = [subtask_1, subtask_2, subtask_3, subtask_4]

    if entities["send_requested"]:
        subtask_5 = {
            "id": "subtask-5",
            "name": "Send Meeting Invitation Email",
            "action": "send_email",
            "status": SubtaskStatus.PENDING.value,
            "priority": 5,
            "depends_on": ["subtask-4"],
            "completion_condition": "Email invitation dispatched to attendees",
            "approval_required": True,
            "arguments": {
                "draft_id": "pending-draft",
                "recipient_emails": emails if emails else ["team@example.com"],
                "subject": "Upcoming Meeting: Project Alignment & Agenda",
                "body": "Pending body"
            }
        }
        plan.append(subtask_5)
    else:
        subtask_5 = {
            "id": "subtask-5",
            "name": "Compile Meeting Preparation Report",
            "action": "create_report",
            "status": SubtaskStatus.PENDING.value,
            "priority": 5,
            "depends_on": ["subtask-4"],
            "completion_condition": "Final summary report documented",
            "approval_required": False,
            "arguments": {
                "report_title": "Meeting Preparation Package",
                "sections": {"status": "prepared", "notes": "Draft email prepared"}
            }
        }
        plan.append(subtask_5)

    return plan

def generate_weekly_status_plan(instruction: str, context: Dict[str, Any]) -> List[Dict[str, Any]]:
    project_id = context.get("project_id", "default-project")
    return [
        {
            "id": "subtask-1",
            "name": "Collect Project Work Items",
            "action": "get_project_tasks",
            "status": SubtaskStatus.PENDING.value,
            "priority": 1,
            "depends_on": [],
            "completion_condition": "Active project tasks loaded",
            "approval_required": False,
            "arguments": {"project_id": project_id}
        },
        {
            "id": "subtask-2",
            "name": "Analyze & Prioritize Work Items",
            "action": "prioritise_tasks",
            "status": SubtaskStatus.PENDING.value,
            "priority": 2,
            "depends_on": ["subtask-1"],
            "completion_condition": "Completed vs outstanding work categorized",
            "approval_required": False,
            "arguments": {"criteria": "weekly_throughput"}
        },
        {
            "id": "subtask-3",
            "name": "Draft Weekly Status Email (Draft Only)",
            "action": "draft_email",
            "status": SubtaskStatus.PENDING.value,
            "priority": 3,
            "depends_on": ["subtask-2"],
            "completion_condition": "Status update drafted without sending",
            "approval_required": False,
            "arguments": {
                "recipient_emails": ["leadership@example.com"],
                "subject": f"Weekly Status Update - {project_id}",
                "body": "Draft status summary"
            }
        },
        {
            "id": "subtask-4",
            "name": "Compile Weekly Status Report",
            "action": "create_report",
            "status": SubtaskStatus.PENDING.value,
            "priority": 4,
            "depends_on": ["subtask-3"],
            "completion_condition": "Comprehensive status report generated",
            "approval_required": False,
            "arguments": {
                "report_title": "Weekly Status Report",
                "sections": {"summary": "Weekly progress summary"}
            }
        }
    ]

def generate_overdue_priority_plan(instruction: str, context: Dict[str, Any]) -> List[Dict[str, Any]]:
    project_id = context.get("project_id", "default-project")
    return [
        {
            "id": "subtask-1",
            "name": "Fetch Overdue and At-Risk Tasks",
            "action": "get_project_tasks",
            "status": SubtaskStatus.PENDING.value,
            "priority": 1,
            "depends_on": [],
            "completion_condition": "Overdue task list fetched",
            "approval_required": False,
            "arguments": {"project_id": project_id, "status_filter": "overdue"}
        },
        {
            "id": "subtask-2",
            "name": "Prioritise Overdue Remediation",
            "action": "prioritise_tasks",
            "status": SubtaskStatus.PENDING.value,
            "priority": 2,
            "depends_on": ["subtask-1"],
            "completion_condition": "Remediation ranking established",
            "approval_required": False,
            "arguments": {"criteria": "sla_breach_risk"}
        },
        {
            "id": "subtask-3",
            "name": "Draft Escalation Email",
            "action": "draft_email",
            "status": SubtaskStatus.PENDING.value,
            "priority": 3,
            "depends_on": ["subtask-2"],
            "completion_condition": "Escalation draft prepared",
            "approval_required": False,
            "arguments": {
                "recipient_emails": ["ops-lead@example.com"],
                "subject": "URGENT: Remediation Plan for Overdue Tasks",
                "body": "Draft escalation details"
            }
        },
        {
            "id": "subtask-4",
            "name": "Generate Recovery Plan Report",
            "action": "create_report",
            "status": SubtaskStatus.PENDING.value,
            "priority": 4,
            "depends_on": ["subtask-3"],
            "completion_condition": "Overdue recovery report compiled",
            "approval_required": False,
            "arguments": {
                "report_title": "Overdue Tasks Recovery Action Plan",
                "sections": {"remediation": "Priority focus on overdue items"}
            }
        }
    ]

def plan_task(instruction: str, context: Dict[str, Any] = None) -> List[Dict[str, Any]]:
    """
    Main planner entrypoint.
    Deterministic rule-based intent matching with template selection.
    If LLM_API_KEY is present, LLM planner can be called, falling back to rule-based on failure.
    Validates plan with validate_plan().
    """
    context = context or {}
    inst_lower = instruction.lower()

    # Rule-based intent matching
    if any(k in inst_lower for k in ["meeting", "agenda", "sync", "prep", "call"]):
        raw_plan = generate_meeting_prep_plan(instruction, context)
    elif any(k in inst_lower for k in ["weekly", "status", "report", "update"]):
        raw_plan = generate_weekly_status_plan(instruction, context)
    elif any(k in inst_lower for k in ["overdue", "remediation", "priority plan", "sla", "urgent"]):
        raw_plan = generate_overdue_priority_plan(instruction, context)
    else:
        # Default versatile template
        raw_plan = generate_meeting_prep_plan(instruction, context)

    # Optional LLM fallback logic: If LLM_API_KEY is provided, an LLM call could attempt to tailor the plan,
    # but must be validated strictly against validate_plan. If any failure happens, rule-based raw_plan is used.
    llm_key = os.environ.get("LLM_API_KEY")
    if llm_key:
        # For security and reliability without dependencies, fallback gracefully
        pass

    # Ensure approval_required is consistent with safety policy
    for st in raw_plan:
        if requires_approval(st["action"]):
            st["approval_required"] = True

    is_valid, msg = validate_plan(raw_plan)
    if not is_valid:
        raise ValueError(f"Planner produced invalid plan: {msg}")

    return raw_plan
