import pytest
from app.planner import plan_task, validate_plan, detect_cycles_dfs
from app.tools import execute_tool, TOOL_REGISTRY
from app.safety import validate_approval_gate, compute_payload_hash, generate_idempotency_key
from app.agent import run_agent_loop
from app.memory import (
    clear_demo_data, save_task, save_subtasks, get_task,
    get_subtasks, record_approval
)
from app.schemas import TaskStatus, SubtaskStatus

@pytest.fixture(autouse=True)
def clean_db():
    clear_demo_data()
    yield
    clear_demo_data()

def test_planner_cycle_detection():
    # Valid plan
    plan = [
        {"id": "s1", "name": "Task 1", "action": "get_project_tasks", "depends_on": []},
        {"id": "s2", "name": "Task 2", "action": "prioritise_tasks", "depends_on": ["s1"]},
        {"id": "s3", "name": "Task 3", "action": "create_report", "depends_on": ["s2"]}
    ]
    assert not detect_cycles_dfs(plan)

    # Cyclic plan
    cyclic_plan = [
        {"id": "s1", "name": "Task 1", "action": "get_project_tasks", "depends_on": ["s3"]},
        {"id": "s2", "name": "Task 2", "action": "prioritise_tasks", "depends_on": ["s1"]},
        {"id": "s3", "name": "Task 3", "action": "create_report", "depends_on": ["s2"]}
    ]
    assert detect_cycles_dfs(cyclic_plan)

def test_planner_missing_inputs_blocks_subtask():
    # Instruction without time or attendees
    plan = plan_task("Prepare meeting for the product team")
    agenda_subtask = next(s for s in plan if s["action"] == "create_agenda")
    assert agenda_subtask["status"] == SubtaskStatus.BLOCKED.value
    assert "meeting_time" in agenda_subtask["missing_inputs"]
    assert "attendee_emails" in agenda_subtask["missing_inputs"]

def test_tools_allowlist_and_validation():
    # Unknown tool rejected
    res = execute_tool("hack_database", {"query": "SELECT *"})
    assert not res["ok"]
    assert "not in the allow-list" in res["error"]

    # Invalid args rejected
    res = execute_tool("create_agenda", {"invalid": 123})
    assert not res["ok"]
    assert "Invalid arguments" in res["error"]

    # Protected tool without approval rejected
    res = execute_tool("send_email", {
        "draft_id": "d1",
        "recipient_emails": ["a@b.com"],
        "subject": "Hi",
        "body": "Hello world"
    }, approved=False)
    assert not res["ok"]
    assert "protected action" in res["error"]

def test_safety_gate_payload_hash_invalidation():
    args = {"draft_id": "d-1", "recipient_emails": ["team@example.com"], "subject": "Test", "body": "Original body"}
    payload_hash = compute_payload_hash(args)
    approval = {
        "decision": "approve",
        "payload_hash": payload_hash
    }

    # Same payload succeeds
    allowed, msg = validate_approval_gate("task-1", "sub-1", "send_email", args, approval)
    assert allowed

    # Tampered payload fails
    tampered_args = {"draft_id": "d-1", "recipient_emails": ["team@example.com"], "subject": "Test", "body": "TAMPERED"}
    allowed2, msg2 = validate_approval_gate("task-1", "sub-1", "send_email", tampered_args, approval)
    assert not allowed2
    assert "Payload has changed" in msg2

def test_agent_orchestrator_execution_and_resume():
    task_id = "test-agent-task"
    save_task(
        task_id=task_id,
        instruction="Generate weekly status report",
        user_id="tester",
        context={},
        approval_policy="default",
        status=TaskStatus.PLANNING
    )
    plan = plan_task("Generate weekly status report")
    save_subtasks(task_id, plan)

    # Run agent loop
    run_agent_loop(task_id)

    task = get_task(task_id)
    assert task["status"] == TaskStatus.COMPLETED.value
    assert task["progress"] == 100

    subtasks = get_subtasks(task_id)
    for st in subtasks:
        assert st["status"] == SubtaskStatus.COMPLETED.value
        assert st["result"] is not None
