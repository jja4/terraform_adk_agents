"""Shared helper utilities for message parsing across validation agents."""
from typing import Any, Dict, Optional, Callable, TypeVar

T = TypeVar("T")

def safe_parse_output(raw: Optional[Any], parser: Callable[[Any], T]) -> Optional[T]:
    """Safely parses an agent output using a provided parser function."""
    if raw is None:
        return None
    try:
        return parser(raw)
    except Exception:
        return None


def sanitize_validator_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Trim fields to fit ValidatorOutput schema limits (now extended for detail)."""
    sanitized = dict(payload)
    errors = payload.get("errors", []) or []
    sanitized_errors = []
    
    for error in errors[:10]:
        sanitized_errors.append({
            "severity": error.get("severity", "error"),
            "file": error.get("file", "unknown"),
            "message": str(error.get("message", "")),#[:MESSAGE_LIMIT],
            "fix": str(error.get("fix", "")),#[:MESSAGE_LIMIT],
        })
    sanitized["errors"] = sanitized_errors
    # sanitized["summary"] = str(payload.get("summary", ""))
    sanitized["error_count"] = len(sanitized_errors)
    return sanitized
