import hashlib
import json
from typing import Dict, Any, Tuple

# Policy classification
AUTO_APPROVED_ACTIONS = {
    "get_project_tasks",
    "prioritise_tasks",
    "create_agenda",
    "create_report",
    "draft_email",
    "set_reminders",
    "cancel_task_action"
}

PROTECTED_ACTIONS = {
    "send_email",
    "publish",
    "delete",
    "purchase",
    "booking"
}

PROHIBITED_ACTIONS = {
    "execute_arbitrary_code",
    "shell",
    "read_secrets",
    "raw_sql"
}

def is_prohibited_action(action: str) -> bool:
    if action in PROHIBITED_ACTIONS:
        return True
    lower = action.lower()
    for prohibited in ["shell", "exec", "eval", "secret", "drop", "sudo"]:
        if prohibited in lower:
            return True
    return False

def requires_approval(action: str) -> bool:
    if is_prohibited_action(action):
        return True
    return action in PROTECTED_ACTIONS

def compute_payload_hash(arguments: Dict[str, Any]) -> str:
    """Computes a deterministic SHA-256 hash of the tool arguments payload."""
    serialized = json.dumps(arguments, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()

def generate_idempotency_key(task_id: str, subtask_id: str, draft_id: str) -> str:
    """Generates an idempotency key to prevent duplicate email sends."""
    raw = f"{task_id}:{subtask_id}:{draft_id}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()

def validate_approval_gate(
    task_id: str,
    subtask_id: str,
    action: str,
    arguments: Dict[str, Any],
    stored_approval: Dict[str, Any] | None
) -> Tuple[bool, str]:
    """
    Validates if a protected subtask can execute.
    Returns (is_allowed, reason).
    """
    if is_prohibited_action(action):
        return False, f"Action '{action}' is strictly prohibited by safety gate policy."

    if not requires_approval(action):
        return True, "Auto-approved by policy."

    if not stored_approval:
        return False, f"Action '{action}' requires explicit human approval before execution."

    if stored_approval.get("decision") != "approve":
        return False, f"Action '{action}' was rejected by approver."

    current_hash = compute_payload_hash(arguments)
    approved_hash = stored_approval.get("payload_hash")

    if current_hash != approved_hash:
        return False, "Payload has changed after approval was granted; approval invalidated."

    return True, "Approval verified successfully."
