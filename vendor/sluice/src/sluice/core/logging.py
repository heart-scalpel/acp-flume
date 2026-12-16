import logging
import traceback


class _SuccessfulHealthProbeFilter(logging.Filter):
    """Suppress only successful Uvicorn access logs for health probes."""

    def filter(self, record: logging.LogRecord) -> bool:
        arguments = record.args
        if not isinstance(arguments, tuple) or len(arguments) < 5:
            return True

        _client, method, path, _http_version, status_code = arguments[:5]
        probe_path = str(path).partition("?")[0].rstrip("/") or "/"
        try:
            successful = 200 <= int(status_code) < 300
        except (TypeError, ValueError):
            return True
        return not (
            str(method).upper() in {"GET", "HEAD"}
            and probe_path in {"/health", "/ready"}
            and successful
        )


def format_exception_stack(error: BaseException) -> str:
    """Keep exception-chain locations without messages, source lines or locals.

    Raw exceptions must not reach log handlers via exc_info: their messages and
    attached data may contain provider credentials.
    """

    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )

    lines: list[str] = []
    for exc in reversed(chain):
        if lines:
            lines.append("The above exception preceded the following exception:")
        lines.append("Traceback (most recent call last):")
        for frame, lineno in traceback.walk_tb(exc.__traceback__):
            code = frame.f_code
            lines.append(f"  File {code.co_filename!r}, line {lineno}, in {code.co_name}")
        lines.append(f"{type(exc).__name__} (exception message omitted)")
    return "\n".join(lines)


def configure_logging(level: int | str = logging.INFO) -> None:
    resolved_level = _resolve_level(level)
    logging.basicConfig(
        level=resolved_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # Uvicorn may have installed handlers before application lifespan starts,
    # making basicConfig a no-op; application loggers still inherit this level.
    logging.getLogger().setLevel(resolved_level)
    _install_health_probe_filter()


def set_log_level(level: int | str) -> None:
    """Change the process-wide application log threshold without replacing handlers."""
    logging.getLogger().setLevel(_resolve_level(level))


def _resolve_level(level: int | str) -> int:
    resolved_level = logging.getLevelName(level.upper()) if isinstance(level, str) else level
    if not isinstance(resolved_level, int):
        raise ValueError(f"Unknown log level: {level}")
    return resolved_level


def _install_health_probe_filter() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _SuccessfulHealthProbeFilter) for item in access_logger.filters):
        access_logger.addFilter(_SuccessfulHealthProbeFilter())
