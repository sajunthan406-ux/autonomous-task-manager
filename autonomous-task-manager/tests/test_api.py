import pytest
import time
from fastapi.testclient import TestClient
from app.main import app
from app.memory import clear_demo_data

client = TestClient(app)

@pytest.fixture(autouse=True)
def run_around_tests():
    clear_demo_data()
    yield
    clear_demo_data()

def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["service"] == "autonomous-task-manager"
    assert data["database"] == "healthy"
    assert data["agent"] == "ready"

def test_task_submission_and_status():
    payload = {
        "instruction": "Prepare meeting for team tomorrow at 3pm with alice@example.com and bob@example.com",
        "user_id": "tester-1",
        "context": {"project_id": "test-proj", "timezone": "UTC"}
    }
    response = client.post("/task/submit", json=payload)
    assert response.status_code == 202
    data = response.json()
    task_id = data["task_id"]
    assert task_id.startswith("task-")

    # Check status endpoint
    status_resp = client.get(f"/task/{task_id}/status")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["task_id"] == task_id
    assert len(status_data["subtasks"]) >= 3

def test_validation_and_error_codes():
    # 400 for empty instruction
    resp = client.post("/task/submit", json={"instruction": "   "})
    assert resp.status_code == 400

    # 422 for schema validation (too short)
    resp = client.post("/task/submit", json={"instruction": "ab"})
    assert resp.status_code == 422

    # 404 for unknown task
    resp = client.get("/task/unknown-id-12345/status")
    assert resp.status_code == 404

def test_cancel_task():
    payload = {
        "instruction": "Prepare weekly status update for team",
        "user_id": "canceller"
    }
    resp = client.post("/task/submit", json=payload)
    task_id = resp.json()["task_id"]

    cancel_resp = client.post(f"/task/{task_id}/cancel", json={"reason": "User changed mind"})
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    # Subsequent status reflects cancelled
    status_resp = client.get(f"/task/{task_id}/status")
    assert status_resp.json()["status"] == "cancelled"

    # Cannot cancel again -> 409
    cancel_again = client.post(f"/task/{task_id}/cancel", json={"reason": "Duplicate cancel"})
    assert cancel_again.status_code == 409

def test_trace_and_report_endpoints():
    payload = {
        "instruction": "Organize overdue tasks and generate priority plan",
        "user_id": "analyst"
    }
    resp = client.post("/task/submit", json=payload)
    task_id = resp.json()["task_id"]

    trace_resp = client.get(f"/task/{task_id}/trace")
    assert trace_resp.status_code == 200
    trace_data = trace_resp.json()
    assert "plan" in trace_data
    assert "audit_log" in trace_data

    report_resp = client.get(f"/task/{task_id}/report")
    assert report_resp.status_code == 200
    report_data = report_resp.json()
    assert "completed" in report_data
    assert "pending" in report_data
    assert "failed" in report_data
