"""Google Cloud Logging-compatible structured JSON logging, trace correlation, and secret redaction."""
from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from app.config import get_settings

request_id_var: ContextVar[str] = ContextVar("request_id", default="")
incident_id_var: ContextVar[int | None] = ContextVar("incident_id", default=None)

_SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_\-]{10,}"),
    re.compile(r"AQ\.[0-9A-Za-z_\-\.]{10,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-\._~\+\/]+=*"),
    re.compile(r"(?i)((?:api_)?key=)[^\s&\"']+"),
)


def redact_secrets(text: str) -> str:
    """Strip known API key patterns and bearer credentials before logging or persistence."""
    cleaned = text
    cleaned = _SECRET_PATTERNS[0].sub("[REDACTED_KEY]", cleaned)
    cleaned = _SECRET_PATTERNS[1].sub("[REDACTED_KEY]", cleaned)
    cleaned = _SECRET_PATTERNS[2].sub(r"\1[REDACTED_TOKEN]", cleaned)
    cleaned = _SECRET_PATTERNS[3].sub(r"\1[REDACTED_KEY]", cleaned)
    return cleaned


class CloudLoggingJsonFormatter(logging.Formatter):
    """Formats records in Google Cloud Logging structured JSON schema."""

    _LEVEL_TO_SEVERITY = {
        logging.DEBUG: "DEBUG",
        logging.INFO: "INFO",
        logging.WARNING: "WARNING",
        logging.ERROR: "ERROR",
        logging.CRITICAL: "CRITICAL",
    }

    def __init__(self, project_id: str = "") -> None:
        super().__init__()
        self._project_id = project_id.strip()

    def format(self, record: logging.LogRecord) -> str:
        req_id = getattr(record, "request_id", None) or request_id_var.get()
        inc_id = getattr(record, "incident_id", None)
        if inc_id is None:
            inc_id = incident_id_var.get()

        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "severity": self._LEVEL_TO_SEVERITY.get(record.levelno, "INFO"),
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }
        if req_id:
            payload["request_id"] = req_id
            if self._project_id:
                payload["logging.googleapis.com/trace"] = f"projects/{self._project_id}/traces/{req_id}"
        if inc_id is not None:
            payload["incident_id"] = inc_id

        extra_data = getattr(record, "structured_data", None)
        if isinstance(extra_data, dict):
            payload["jsonPayload"] = {
                k: redact_secrets(str(v)) if isinstance(v, str) else v for k, v in extra_data.items()
            }
        http_req = getattr(record, "http_request", None)
        if isinstance(http_req, dict):
            payload["httpRequest"] = http_req

        return json.dumps(payload, default=str)


def configure_structured_logging() -> logging.Logger:
    """Configure the reliefgrid root logger once and return it."""
    settings = get_settings()
    logger = logging.getLogger("reliefgrid")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.StreamHandler()
        if settings.google_cloud_logging_format:
            handler.setFormatter(CloudLoggingJsonFormatter(settings.google_cloud_project))
        else:
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        logger.addHandler(handler)
    logger.propagate = False
    return logger


def log_operational_event(
    event: str,
    *,
    severity: int = logging.INFO,
    incident_id: int | None = None,
    **fields: Any,
) -> None:
    """Emit a structured operational log entry cleanly with optional Cloud Logging context."""
    logger = logging.getLogger("reliefgrid")
    if not logger.handlers:
        configure_structured_logging()
    logger.log(
        severity,
        event,
        extra={"incident_id": incident_id, "structured_data": fields} if fields else {"incident_id": incident_id},
    )
