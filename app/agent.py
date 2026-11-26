import time
import copy
from typing import Dict, Any, List
from app.schemas import TaskStatus, SubtaskStatus
from app.memory import (
    get_task, update_task_status, get_subtasks, update_subtask,
    add_audit_event, get_approval
)
from app.safety import (
    requires_approval, validate_approval_gate, compute_payload_hash,
    generate_idempotency_key
)
from app.tools import execute_tool

MAX_RETRIES = 2
BACKOFF_BASE_SECONDS = 0.1

def resolve_arguments_from_dependencies(subtask: Dict[str, Any], all_subtasks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Feeds output of preceding tools to the next tool in line:
    task IDs -> prioritisation -> agenda -> draft email -> send_email / report.
    """
    args = copy.deepcopy(subtask.get("arguments", {}))
    subtask_map = {st["id"]: st for st in all_subtasks}
    action = subtask["action"]

    # 1. Prioritise tasks feeds from get_project_tasks
    if action == "prioritise_tasks":
        for dep_id in subtask.get("depends_on", []):
            dep = subtask_map.get(dep_id)
            if dep and dep.get("result") and isinstance(dep["result"], dict) and "tasks" in dep["result"]:
                args["tasks"] = dep["result"]["tasks"]

    # 2. Create agenda can incorporate prioritised topics
    elif action == "create_agenda":
        for dep_id in subtask.get("depends_on", []):
            dep = subtask_map.get(dep_id)
            if dep and dep.get("result") and isinstance(dep["result"], dict):
                if "prioritized_tasks" in dep["result"]:
                    # Create discussion topics from highest priority tasks
                    top_tasks = dep["result"]["prioritized_tasks"][:3]
                    topics = [f"Discuss {t.get('id')}: {t.get('title')} ({t.get('priority')})" for t in top_tasks]
                    if topics:
                        args["topics"] = topics

    # 3. Draft email feeds from agenda and tasks
    elif action == "draft_email":
        for dep_id in subtask.get("depends_on", []):
            dep = subtask_map.get(dep_id)
            if dep and dep.get("result") and isinstance(dep["result"], dict):
                if "agenda_items" in dep["result"]:
                    agenda_str = "; ".join([f"{item['topic']}" for item in dep["result"]["agenda_items"]])
                    args["body"] = f"Agenda: {agenda_str}. Please review prior to meeting."
                elif "prioritized_tasks" in dep["result"]:
                    args["body"] = f"Summary of {len(dep['result']['prioritized_tasks'])} prioritized items."

    # 4. Send email feeds from draft email
    elif action == "send_email":
        for dep_id in subtask.get("depends_on", []):
            dep = subtask_map.get(dep_id)
            if dep and dep.get("result") and isinstance(dep["result"], dict):
                if "draft_id" in dep["result"]:
                    args["draft_id"] = dep["result"]["draft_id"]
                    args["subject"] = dep["result"].get("subject", args.get("subject"))
                    args["body"] = dep["result"].get("body", args.get("body"))
                    args["recipient_emails"] = dep["result"].get("recipient_emails", args.get("recipient_emails"))

    # 5. Create report compiles results from all preceding subtasks
    elif action == "create_report":
        sections = {}
        for dep_id in subtask.get("depends_on", []):
            dep = subtask_map.get(dep_id)
            if dep:
                sections[dep["name"]] = dep.get("result") or dep.get("error") or dep.get("status")
        args["sections"] = sections

    return args

def compute_overall_progress(subtasks: List[Dict[str, Any]]) -> int:
    if not subtasks:
        return 0
    completed_count = sum(1 for st in subtasks if st["status"] == SubtaskStatus.COMPLETED.value)
    return int((completed_count / len(subtasks)) * 100)

def run_agent_loop(task_id: str):
    """
    Autonomous Agent Orchestrator:
    - Checks cancellation status before every subtask.
    - Picks ready subtasks in priority order.
    - Resolves tool inputs from prior outputs.
    - Executes safety gate checks.
    - Executes tool with transient retry and error recovery.
    - Persists state and audit logs after EACH subtask.
    - Determines final task status: completed, partially_completed, failed, or awaiting_approval.
    """
    task = get_task(task_id)
    if not task:
        return

    if task["status"] in (TaskStatus.CANCELLED.value, TaskStatus.COMPLETED.value):
        return

    update_task_status(task_id, TaskStatus.RUNNING)
    add_audit_event(task_id, "agent_loop_started", {"task_id": task_id})

    while True:
        # 1. Fresh state check
        task = get_task(task_id)
        if not task or task["status"] == TaskStatus.CANCELLED.value:
            add_audit_event(task_id, "agent_loop_terminated", {"reason": "Task cancelled"})
            return

        subtasks = get_subtasks(task_id)
        subtask_map = {st["id"]: st for st in subtasks}

        # 2. Check for dependencies of pending subtasks
        # If any dependency failed or is blocked, mark dependent subtask blocked
        changed_any = False
        for st in subtasks:
            if st["status"] == SubtaskStatus.PENDING.value:
                for dep_id in st["depends_on"]:
                    dep = subtask_map.get(dep_id)
                    if dep and dep["status"] in (SubtaskStatus.FAILED.value, SubtaskStatus.BLOCKED.value):
                        st["status"] = SubtaskStatus.BLOCKED.value
                        st["error"] = f"Blocked: upstream dependency '{dep['name']}' ({dep_id}) is {dep['status']}."
                        update_subtask(task_id, st["id"], {
                            "status": SubtaskStatus.BLOCKED.value,
                            "error": st["error"]
                        })
                        add_audit_event(task_id, "subtask_blocked_by_dependency", {
                            "subtask_id": st["id"],
                            "failed_dependency": dep_id
                        })
                        changed_any = True

        if changed_any:
            subtasks = get_subtasks(task_id)
            subtask_map = {st["id"]: st for st in subtasks}

        # 3. Find subtasks that are ready:
        # Status is PENDING and all depends_on are COMPLETED
        ready_subtasks = []
        for st in subtasks:
            if st["status"] == SubtaskStatus.PENDING.value:
                deps_met = all(
                    subtask_map.get(dep_id, {}).get("status") == SubtaskStatus.COMPLETED.value
                    for dep_id in st["depends_on"]
                )
                if deps_met:
                    ready_subtasks.append(st)

        # If no ready subtasks, break loop and evaluate termination state
        if not ready_subtasks:
            break

        # Pick highest priority ready subtask (lowest priority integer)
        ready_subtasks.sort(key=lambda x: (x.get("priority", 1), x.get("id")))
        current = ready_subtasks[0]

        # Check if cancelled before starting subtask
        task = get_task(task_id)
        if task and task["status"] == TaskStatus.CANCELLED.value:
            return

        # Resolve dynamic arguments from dependencies
        resolved_args = resolve_arguments_from_dependencies(current, subtasks)
        update_subtask(task_id, current["id"], {"arguments": resolved_args})
        current["arguments"] = resolved_args

        # 4. Safety Gate Check
        action = current["action"]
        if requires_approval(action):
            approval_record = get_approval(task_id, current["id"])
            is_allowed, reason = validate_approval_gate(
                task_id=task_id,
                subtask_id=current["id"],
                action=action,
                arguments=resolved_args,
                stored_approval=approval_record
            )

            if not is_allowed:
                # Pause execution and transition task to awaiting_approval
                update_subtask(task_id, current["id"], {
                    "status": SubtaskStatus.AWAITING_APPROVAL.value,
                    "error": reason
                })
                update_task_status(task_id, TaskStatus.AWAITING_APPROVAL)
                add_audit_event(task_id, "paused_for_approval", {
                    "subtask_id": current["id"],
                    "action": action,
                    "reason": reason,
                    "payload_hash": compute_payload_hash(resolved_args)
                })
                return  # Agent pauses here! Resumed on /approve call

            # Add idempotency key for send_email to prevent duplication
            if action == "send_email":
                draft_id = resolved_args.get("draft_id", "default")
                resolved_args["idempotency_key"] = generate_idempotency_key(task_id, current["id"], draft_id)
                update_subtask(task_id, current["id"], {"arguments": resolved_args})

        # 5. Execute subtask tool with transient retries
        update_subtask(task_id, current["id"], {"status": SubtaskStatus.RUNNING.value})
        add_audit_event(task_id, "subtask_execution_started", {
            "subtask_id": current["id"],
            "action": action
        })

        success = False
        last_error = None
        retries = 0

        while retries <= MAX_RETRIES:
            exec_res = execute_tool(
                tool_name=action,
                arguments=resolved_args,
                approved=True if requires_approval(action) else False,
                task_id=task_id
            )

            if exec_res.get("ok"):
                success = True
                update_subtask(task_id, current["id"], {
                    "status": SubtaskStatus.COMPLETED.value,
                    "result": exec_res.get("result"),
                    "error": None,
                    "retry_count": retries
                })
                add_audit_event(task_id, "subtask_completed", {
                    "subtask_id": current["id"],
                    "action": action,
                    "retries": retries
                })
                break
            else:
                last_error = exec_res.get("error", "Unknown tool error")
                is_retryable = exec_res.get("retryable", False)
                retries += 1
                add_audit_event(task_id, "subtask_attempt_failed", {
                    "subtask_id": current["id"],
                    "attempt": retries,
                    "error": last_error,
                    "retryable": is_retryable
                })

                if not is_retryable or retries > MAX_RETRIES:
                    break

                # Exponential backoff
                time.sleep(BACKOFF_BASE_SECONDS * (2 ** (retries - 1)))

        if not success:
            update_subtask(task_id, current["id"], {
                "status": SubtaskStatus.FAILED.value,
                "error": last_error,
                "retry_count": max(0, retries - 1)
            })
            add_audit_event(task_id, "subtask_failed_final", {
                "subtask_id": current["id"],
                "error": last_error
            })

        # 6. Update task progress after EACH subtask
        all_now = get_subtasks(task_id)
        prog = compute_overall_progress(all_now)
        update_task_status(task_id, TaskStatus.RUNNING, progress=prog)

    # 7. Final Status Determination
    final_subtasks = get_subtasks(task_id)
    any_awaiting = any(st["status"] == SubtaskStatus.AWAITING_APPROVAL.value for st in final_subtasks)
    any_failed = any(st["status"] == SubtaskStatus.FAILED.value for st in final_subtasks)
    any_blocked = any(st["status"] == SubtaskStatus.BLOCKED.value for st in final_subtasks)
    all_completed = all(st["status"] == SubtaskStatus.COMPLETED.value for st in final_subtasks)
    any_completed = any(st["status"] == SubtaskStatus.COMPLETED.value for st in final_subtasks)

    if any_awaiting:
        update_task_status(task_id, TaskStatus.AWAITING_APPROVAL)
    elif all_completed:
        update_task_status(task_id, TaskStatus.COMPLETED, progress=100)
        add_audit_event(task_id, "task_completed_all_success", {"task_id": task_id})
    elif any_completed and (any_failed or any_blocked):
        update_task_status(task_id, TaskStatus.PARTIALLY_COMPLETED)
        add_audit_event(task_id, "task_partially_completed", {
            "task_id": task_id,
            "failed_or_blocked": [st["id"] for st in final_subtasks if st["status"] in (SubtaskStatus.FAILED.value, SubtaskStatus.BLOCKED.value)]
        })
    else:
        update_task_status(task_id, TaskStatus.FAILED)
        add_audit_event(task_id, "task_failed_completely", {"task_id": task_id})
