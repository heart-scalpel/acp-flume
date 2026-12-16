from collections.abc import Mapping
from typing import Any

DEFAULT_PLATFORM_USER_ID = "default"
PLATFORM_USER_ID_MAX_LENGTH = 200
PLATFORM_MESSAGE_ID_MAX_LENGTH = 200


def resolve_platform_message_id(platform_input: Mapping[str, Any]) -> str | None:
    """Resolve the optional message identifier shared by Run persistence and tracing."""

    raw_message_id = platform_input.get("message_id")
    if not isinstance(raw_message_id, str):
        return None
    message_id = raw_message_id.strip()
    if not message_id or len(message_id) > PLATFORM_MESSAGE_ID_MAX_LENGTH:
        return None
    return message_id


def resolve_platform_user_id(platform_input: Mapping[str, Any]) -> str:
    """Resolve the optional shared platform user identity for an Agent execution."""

    raw_user_id = platform_input.get("user_id")
    if not isinstance(raw_user_id, str):
        return DEFAULT_PLATFORM_USER_ID
    user_id = raw_user_id.strip()
    if not user_id or not user_id.isascii() or len(user_id) > PLATFORM_USER_ID_MAX_LENGTH:
        return DEFAULT_PLATFORM_USER_ID
    return user_id


def resolve_platform_zone_id(platform_input: Mapping[str, Any]) -> str:
    """Resolve the optional IANA timezone identifier for an Agent execution."""

    raw_zone_id = platform_input.get("zone_id")
    if not isinstance(raw_zone_id, str):
        return ""
    zone_id = raw_zone_id.strip()
    if not zone_id or not zone_id.isascii():
        return ""
    return zone_id


def build_platform_observation_input(platform_input: Mapping[str, Any]) -> dict[str, str]:
    """Select the verbatim current-turn query for the Run root Observation."""

    raw_query = platform_input.get("query")
    if not isinstance(raw_query, str):
        return {}
    return {"query": raw_query}
