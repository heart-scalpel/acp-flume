"""The workspace offers a few explicit model/effort pairs, never arbitrary ACP options."""

import asyncio
import logging
import re

from acp_flume.acp import ACPAgent, ACPSelector, probe_presets

from .failures import acp_problem
from .models import HarnessCatalog, ModelState, Preset, Problem, Strength, uid

logger = logging.getLogger(__name__)

# Product presets, not performance measurements. Both IDs must be confirmed
# together by the live adapter before a pair can be offered or used.
_PAIRS: dict[str, dict[Strength, tuple[str, str]]] = {
    "codex": {
        "fast": ("gpt-6-luna", "low"),
        "balanced": ("gpt-6.2-sol", "medium"),
        "deep": ("gpt-6.3-astra", "ultra"),
    },
    "agy": {
        "fast": ("gemini-4-hydrogen", "low"),
        "balanced": ("gemini-4-carbon", "medium"),
        "deep": ("gemini-4-neon", "xhigh"),
    },
}
_CLAUDE = "仅接入 Opus，沿用原生思考深度。"


def _check_opus(agent: str, model: str | None) -> None:
    if agent == "claude" and model and not re.search(r"(^|[/_-])opus($|[-_.\[])", model, re.IGNORECASE):
        raise Problem(409, "opus_required", "Claude 仅接入 Opus，当前模型不符。请检查 Claude 原生配置。")


def configure(agent: str, spec: ACPAgent, preset: Preset | None) -> ACPAgent:
    if preset is None:
        _check_opus(agent, spec.model)
        return spec
    if _PAIRS.get(agent, {}).get(preset.level) != (preset.model, preset.reasoning_effort):
        raise Problem(409, "level_unavailable", "该档位已不可用，请重新选择或恢复原生。")
    return spec.model_copy(update={"model": preset.model, "reasoning_effort": preset.reasoning_effort})


def reported(agent: str, selectors: dict[str, ACPSelector]) -> ModelState:
    model = selectors.get("model")
    effort = selectors.get("reasoning_effort")
    pair = (model.current if model else None, effort.current if effort else None)
    label = (model.options.get(model.current) or model.current) if model else None
    level = next((key for key, values in _PAIRS.get(agent, {}).items() if values == pair), None)
    return ModelState(
        model=pair[0],
        model_name=label,
        reasoning_effort=pair[1],
        level=level,
    )


def confirm(agent: str, actual: ModelState, preset: Preset | None) -> None:
    _check_opus(agent, actual.model)
    if preset and (actual.model, actual.reasoning_effort) != (preset.model, preset.reasoning_effort):
        raise Problem(409, "level_unconfirmed", "助手未确认该档位，未发送问题。请重新选择或恢复原生。")


async def inspect_levels(agent: str, spec: ACPAgent) -> HarnessCatalog:
    pairs = _PAIRS.get(agent, {})
    try:
        async with asyncio.timeout(40):
            native, snapshots = await probe_presets(configure(agent, spec, None), list(pairs.values()))
        current = reported(agent, native)
        _check_opus(agent, current.model)
        choices = []
        for options in snapshots:
            state = reported(agent, options)
            if state.level:
                choices.append(Preset.model_validate(state.model_dump()))
        return HarnessCatalog(id=uid(), native=current, choices=choices, locked=_CLAUDE if agent == "claude" else None)
    except Problem:
        raise
    except Exception as exc:
        problem = acp_problem(exc)
        logger.warning("ACP catalog agent=%s failure=%s", agent, problem.failure.code)
        if problem.failure.code == "acp_failed":
            raise Problem(503, "probe_failed", "暂时无法读取模型与思考深度，请核对配置后重试。") from None
        raise problem from None
