from enum import Enum
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field

class TaskStatus(str, Enum):
    QUEUED = "queued"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

class SubtaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"

class Subtask(BaseModel):
    id: str = Field(..., description="Unique subtask ID, e.g., 'subtask-1'")
    name: str = Field(..., description="Human readable name of the subtask")
    action: str = Field(..., description="Action/tool name to execute")
    status: SubtaskStatus = Field(default=SubtaskStatus.PENDING)
    priority: int = Field(default=1, description="Execution priority (lower number runs earlier)")
    depends_on: List[str] = Field(default_factory=list, description="IDs of subtasks that must be completed first")
    completion_condition: str = Field(..., description="Criteria for considering this subtask completed")
    approval_required: bool = Field(default=False, description="Whether this subtask requires human approval")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Arguments to pass to the tool")
    result: Optional[Any] = Field(default=None, description="Output/result of execution")
    error: Optional[str] = Field(default=None, description="Error message if failed or blocked")
    retry_count: int = Field(default=0, description="Number of retries attempted")
    missing_inputs: List[str] = Field(default_factory=list, description="List of missing parameters if blocked")

class TaskContext(BaseModel):
    project_id: Optional[str] = Field(default="default-project")
    timezone: Optional[str] = Field(default="UTC")

class TaskSubmitRequest(BaseModel):
    instruction: str = Field(..., min_length=3, max_length=2000, description="Natural language user request")
    user_id: Optional[str] = Field(default="anonymous")
    context: Optional[TaskContext] = Field(default_factory=TaskContext)
    approval_policy: Optional[str] = Field(default="default")

class TaskSubmitResponse(BaseModel):
    task_id: str
    status: str
    message: str

class SubtaskSummary(BaseModel):
    id: str
    name: str
    status: str

class TaskStatusResponse(BaseModel):
    task_id: str
    status: str
    progress: int = Field(..., ge=0, le=100)
    subtasks: List[SubtaskSummary]
    pending_approvals: List[Dict[str, Any]]

class ApprovalDecision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"

class TaskApprovalRequest(BaseModel):
    subtask_id: str
    decision: ApprovalDecision
    comment: Optional[str] = Field(default="")

class TaskApprovalResponse(BaseModel):
    task_id: str
    subtask_id: str
    status: str
    message: str

class TaskCancelRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)

class TaskCancelResponse(BaseModel):
    task_id: str
    status: str
    message: str

class AuditEvent(BaseModel):
    id: Optional[int] = None
    task_id: str
    timestamp: str
    event_type: str
    details: Dict[str, Any]

class TaskTraceResponse(BaseModel):
    task_id: str
    status: str
    plan: List[Dict[str, Any]]
    audit_log: List[Dict[str, Any]]

class TaskReportResponse(BaseModel):
    task_id: str
    status: str
    instruction: str
    completed: List[Dict[str, Any]]
    pending: List[Dict[str, Any]]
    failed: List[Dict[str, Any]]
    approval_required: List[Dict[str, Any]]
    blocked_missing_input: List[Dict[str, Any]]
    recovery_actions: List[Dict[str, Any]]
    next_action: Optional[str] = None
    created_at: str
    updated_at: str

class HealthResponse(BaseModel):
    status: str
    service: str
    database: str
    agent: str
