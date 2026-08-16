from enum import Enum
from typing import Any, Dict, Optional
from pydantic import BaseModel, Field


class JobType(str, Enum):
    PROCESS_INVOICE = "PROCESS_INVOICE"
    SEND_NOTIFICATION = "SEND_NOTIFICATION"
    GENERATE_REPORT = "GENERATE_REPORT"
    SYNC_INVENTORY = "SYNC_INVENTORY"
    PURGE_LOGS = "PURGE_LOGS"


class JobStatus(str, Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class WorkerStatus(str, Enum):
    RUNNING = "RUNNING"
    CRASHED = "CRASHED"
    DISABLED = "DISABLED"


class CreateJobRequest(BaseModel):
    id: str = Field(..., description="Unique job idempotency key")
    type: JobType = Field(..., description="Job classification")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Job parameters")


class ReleaseDeployRequest(BaseModel):
    version: str = Field(..., description="Release version tag (e.g. v1.0, v2.0-broken)")
    description: str = Field(..., description="Notes regarding this release")