"""Log the token usage of every LLM call from its finished OpenTelemetry span.

The embedding service registers ``UsageLogSpanProcessor`` on its own
TracerProvider; the Gateway never installs it. Only standard usage attributes
are read (OpenInference ``llm.token_count.*`` and OTel GenAI ``gen_ai.usage.*``),
so any instrumented Agent framework is covered. A span without usage, or any
failure while reading one, drops that line silently: usage logging must never
affect tracing or the Run.
"""

import logging
from collections.abc import Mapping
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor

logger = logging.getLogger(__name__)

# Log field -> candidate span attributes, OpenInference first, then OTel GenAI.
_TOKEN_FIELDS = (
    ("input", ("llm.token_count.prompt", "gen_ai.usage.input_tokens")),
    ("output", ("llm.token_count.completion", "gen_ai.usage.output_tokens")),
    ("total", ("llm.token_count.total",)),
    ("cache_read", ("llm.token_count.prompt_details.cache_read", "gen_ai.usage.cache_read.input_tokens")),
    ("cache_write", ("llm.token_count.prompt_details.cache_write", "gen_ai.usage.cache_creation.input_tokens")),
    ("reasoning", ("llm.token_count.completion_details.reasoning", "gen_ai.usage.details.reasoning_tokens")),
)
_MODEL_ATTRIBUTES = ("llm.model_name", "gen_ai.response.model", "gen_ai.request.model")
# Set directly by some services; Langfuse propagates the Gateway's runId as trace metadata.
_RUN_ID_ATTRIBUTES = ("run.id", "langfuse.trace.metadata.runId")
_MISSING = "-"


def _first(attributes: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    return next((attributes[key] for key in keys if key in attributes), None)


class UsageLogSpanProcessor(SpanProcessor):
    """Write one ``LLM usage`` info line per span that reports token usage.

    One line per call keeps the usage of timed-out, cancelled and failed Runs;
    sum by ``run_id`` or ``trace_id`` downstream for Run totals.
    """

    def on_end(self, span: ReadableSpan) -> None:
        try:
            attributes = span.attributes or {}
            tokens = {name: _first(attributes, keys) for name, keys in _TOKEN_FIELDS}
            if all(value is None for value in tokens.values()):
                return
            # Absent counts stay "-": the provider did not report them, which is not zero.
            rendered = " ".join(f"{name}={_MISSING if value is None else value}" for name, value in tokens.items())
            logger.info(
                "LLM usage model=%s %s run_id=%s trace_id=%032x span_id=%016x",
                _first(attributes, _MODEL_ATTRIBUTES) or _MISSING,
                rendered,
                _first(attributes, _RUN_ID_ATTRIBUTES) or _MISSING,
                span.context.trace_id,
                span.context.span_id,
            )
        except Exception:
            return
