import re
from uuid import uuid4

SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
_SESSION_ID_RE = re.compile(SESSION_ID_PATTERN)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def new_id(prefix: str) -> str:
    """Return a compact opaque identifier with a human-readable resource prefix."""

    return f"{prefix}_{uuid4().hex}"


def new_run_id() -> str:
    return new_id("run")


def new_session_id() -> str:
    return new_id("session")


def new_request_id() -> str:
    return new_id("request")


def validate_session_id(session_id: str) -> str:
    """Validate a caller-provided conversation identifier."""

    if _SESSION_ID_RE.fullmatch(session_id) is None:
        raise ValueError("session_id must contain only A-Z, a-z, 0-9, _ or - and be at most 64 characters")
    return session_id


def resolve_session_id(session_id: str | None) -> str:
    return new_session_id() if session_id is None else validate_session_id(session_id)


def resolve_request_id(request_id: str | None) -> str:
    if request_id is None:
        return new_request_id()
    if _REQUEST_ID_RE.fullmatch(request_id) is None:
        raise ValueError("X-Request-Id must contain 1-128 safe ASCII characters")
    return request_id


def new_message_id() -> str:
    return new_id("message")
