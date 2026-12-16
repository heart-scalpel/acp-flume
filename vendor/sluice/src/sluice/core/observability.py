import copy
import logging
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TraceEvent:
    """A provider-neutral point-in-time observation with explicit trace identity."""

    name: str
    trace_id: str
    user_id: str
    session_id: str
    output: dict[str, Any]
    metadata: dict[str, Any]


class RunEventGroup(Protocol):
    """One Run's public events.

    ``record`` may run outside the task that entered ``RunTelemetry.scope``. It
    must rely on the group's ``parent`` and the identity fields of the event, not
    on the current context, and must not modify ``event.output``.

    ``close`` must be idempotent and callable when nothing was recorded.
    """

    def record(self, event: TraceEvent) -> None: ...

    def close(self) -> None: ...


class RunTelemetry(Protocol):
    """Run observability injected by the host through ``RuntimeBundle.event_recorder``.

    Every method is called synchronously on the event loop, and ``record`` can
    run for every delta, so no call path may perform network I/O.

    ``scope`` must attach the Run root to the current context and use the given
    ``trace_id``.
    """

    @property
    def enabled(self) -> bool: ...

    def scope(
        self,
        *,
        name: str,
        trace_id: str,
        user_id: str,
        session_id: str,
        metadata: dict[str, Any],
        platform_observation_input: Mapping[str, Any] | None = None,
    ) -> AbstractContextManager[Any | None]: ...

    def group(self, name: str, *, parent: Any | None = None) -> RunEventGroup: ...

    def set_run_output(self, root: Any, *, output: Any) -> None:
        """Set the final output on the handle returned by scope for a telemetry-output route."""
        ...


@dataclass(slots=True)
class EventGroup:
    """One execution's events, grouped without changing the active SDK span."""

    client: Any | None
    name: str
    parent: Any | None = field(default=None, repr=False)
    _span: Any | None = field(default=None, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def record(self, event: TraceEvent) -> None:
        if self.client is None or self._closed:
            return

        from langfuse import propagate_attributes

        # Only business identity belongs on the trace; sequence/source stay on observations.
        identity = {key: event.metadata[key] for key in ("runId", "messageId") if key in event.metadata}
        with propagate_attributes(user_id=event.user_id, session_id=event.session_id, metadata=identity):
            if self._span is None:
                metadata = dict(identity)
                if "source" in event.metadata:
                    metadata["source"] = event.metadata["source"]
                if self.parent is not None:
                    self._span = self.parent.start_observation(name=self.name, as_type="span", metadata=metadata)
                else:
                    self._span = self.client.start_observation(
                        trace_context={"trace_id": event.trace_id},
                        name=self.name,
                        as_type="span",
                        metadata=metadata,
                    )
            # The span's public API sets the real parent without marking each event as a root.
            self._span.create_event(
                name=event.name,
                output=copy.deepcopy(event.output),
                metadata=dict(event.metadata),
            )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        span, self._span = self._span, None
        if span is not None:
            span.end()


@dataclass(frozen=True, slots=True)
class EventRecorder:
    """Share the process client; each supervisor owns and closes its own event group."""

    client: Any | None = None

    @property
    def enabled(self) -> bool:
        return self.client is not None

    @contextmanager
    def scope(
        self,
        *,
        name: str,
        trace_id: str,
        user_id: str,
        session_id: str,
        metadata: dict[str, Any],
        platform_observation_input: Mapping[str, Any] | None = None,
    ) -> Iterator[Any | None]:
        """Own one root and its task-local context; telemetry failures stay isolated."""
        stack = ExitStack()
        span = None
        try:
            if self.enabled:
                from langfuse import propagate_attributes

                observation_kwargs: dict[str, Any] = {
                    "name": name,
                    "as_type": "span",
                    "trace_context": {"trace_id": trace_id},
                    "metadata": metadata,
                }
                if platform_observation_input:
                    observation_kwargs["input"] = copy.deepcopy(dict(platform_observation_input))
                span = stack.enter_context(
                    self.client.start_as_current_observation(
                        **observation_kwargs,
                    )
                )
                stack.enter_context(
                    propagate_attributes(
                        trace_name=name,
                        user_id=user_id,
                        session_id=session_id,
                        metadata=metadata,
                    )
                )
        except Exception as exc:
            logger.warning("Failed to start Run observation (%s)", type(exc).__name__)
        try:
            yield span
        finally:
            try:
                # Close with no business exception: raw provider errors must not enter telemetry.
                stack.close()
            except Exception as exc:
                logger.warning("Failed to close Run observation (%s)", type(exc).__name__)

    def group(self, name: str, *, parent: Any | None = None) -> EventGroup:
        # Allocate no SDK observation until an event is successfully published.
        return EventGroup(client=self.client, name=name, parent=parent)

    def set_run_output(self, root: Any, *, output: Any) -> None:
        root.update(output=output)
