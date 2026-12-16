from enum import StrEnum


class EventType(StrEnum):
    """Stable public events. SDK-native event names must not cross the API boundary."""

    AGENT_STARTED = "agent.started"
    AGENT_UPDATED = "agent.updated"
    MESSAGE_DELTA = "message.delta"
    MESSAGE_RICH_TEXT = "message.rich_text"
    MESSAGE_COMPLETED = "message.completed"  # Display snapshot; not a terminal Run state.
    TOOL_CALLED = "tool.called"
    TOOL_RESULT = "tool.result"
    HANDOFF_COMPLETED = "handoff.completed"
    GUARDRAIL_TRIGGERED = "guardrail.triggered"
    RETRACT = "retract"
    APPEND_DISCLAIMER = "append_disclaimer"
    SHOW_CARD = "show_card"
    AGENT_FINISHED = "agent.finished"
    RUN_FAILED = "run.failed"
    RUN_INTERRUPTED = "run.interrupted"
