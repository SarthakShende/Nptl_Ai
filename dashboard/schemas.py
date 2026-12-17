from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ActionResponse(BaseModel):
    ok: bool
    message: str
    status: Optional[str] = None
    scan_id: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class StartScanRequest(BaseModel):
    fresh: bool = False
    confirm_fresh: bool = False


class LogEntry(BaseModel):
    timestamp: Optional[str] = None
    level: str = "INFO"
    message: str
    source: str = "scan.log"


class LogsResponse(BaseModel):
    items: List[LogEntry]
    total_returned: int
    limit: int
