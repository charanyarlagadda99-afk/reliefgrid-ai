from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models import AgentExecution


@dataclass
class AgentExecutionSpec:
    """Structured metadata and payload recorded for an autonomous agent execution step."""

    agent_id: str
    agent_name: str
    task_type: str
    triggering_event_id: int | None
    input_payload: dict[str, Any]
    output_payload: dict[str, Any]
    decision_summary: str
    state_changes: list[str]
    started_at: datetime
    start_perf: float
    prompt_version: str | None = None
    model_used: str = "deterministic-engine"
    fallback_used: bool = False
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    validation_status: str = "passed"
    final_status: str = "completed"
    error_message: str | None = None


def record_agent_execution(db: Session, spec: AgentExecutionSpec) -> AgentExecution:
    """Persist a traceable specialist/coordinator agent execution record in SQLAlchemy."""
    completed_at = datetime.now(timezone.utc)
    duration_ms = max(1, int((time.perf_counter() - spec.start_perf) * 1000))
    rec = AgentExecution(
        agent_id=spec.agent_id,
        agent_name=spec.agent_name,
        task_id=f"TSK-{uuid.uuid4().hex[:10].upper()}",
        triggering_event_id=spec.triggering_event_id,
        task_type=spec.task_type,
        input_payload=spec.input_payload,
        output_payload=spec.output_payload,
        prompt_version=spec.prompt_version,
        model_used=spec.model_used,
        fallback_used=spec.fallback_used,
        tool_calls=spec.tool_calls,
        validation_status=spec.validation_status,
        final_status=spec.final_status,
        decision_summary=spec.decision_summary,
        state_changes=spec.state_changes,
        error_message=spec.error_message,
        started_at=spec.started_at,
        completed_at=completed_at,
        duration_ms=duration_ms,
    )
    db.add(rec)
    db.flush()
    return rec
