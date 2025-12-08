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
    """
    Trim fields to fit ValidatorOutput schema limits.
    
    This function acts as a safety net to prevent Pydantic validation errors
    when the LLM generates fields that exceed the schema's max_length constraints.
    
    Schema limits (from src/schemas.py):
    - message: max_length=300
    - fix: max_length=300
    - code_snippet: max_length=300
    """
    sanitized = dict(payload)
    errors = payload.get("errors", []) or []
    sanitized_errors = []
    
    for error in errors[:10]:  # Cap at 10 errors
        # Truncate each field to schema limits
        message = str(error.get("message", ""))[:300]
        fix = str(error.get("fix", ""))[:300]
        code_snippet = error.get("code_snippet")
        
        sanitized_error = {
            "severity": error.get("severity", "error"),
            "file": error.get("file", "unknown"),
            "message": message,
            "fix": fix,
        }
        
        # Only include optional fields if they exist
        if error.get("line_number") is not None:
            sanitized_error["line_number"] = error.get("line_number")
        
        if code_snippet is not None:
            sanitized_error["code_snippet"] = str(code_snippet)[:300]
        
        sanitized_errors.append(sanitized_error)
    
    sanitized["errors"] = sanitized_errors
    sanitized["error_count"] = len(sanitized_errors)
    
    # Ensure summary exists and is truncated
    if "summary" in payload:
        sanitized["summary"] = str(payload.get("summary", ""))[:500]
    
    return sanitized

