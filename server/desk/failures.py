"""Translate known ACP failures without echoing remote diagnostics or inferring login state."""

from acp_flume.acp import ACPFailure
from acp_flume.activity import ACPTimeout

from .models import Problem, Prompt

_TIMEOUTS = {
    "queue": "排队超时，助手尚未开始执行。",
    "startup": "助手启动超时，尚未发送问题。",
    "idle": "等待助手进展超时，未收到完整回复。",
    "limit": "执行超时，已达到任务总时限。",
}

_FAILURES = {
    "auth": (401, "助手要求身份验证，请在对应 CLI 中检查登录。"),
    "permission": (403, "助手未获得操作权限，请核对授权记录。"),
    "network": (503, "助手报告网络连接失败，请检查网络。"),
    "disconnected": (502, "与本机助手的连接已中断，请检查 CLI 运行状态。"),
    "incomplete": (502, "未收到完整回复，助手未正常结束或输出超限。"),
}


def acp_problem(exc: Exception) -> Problem:
    if isinstance(exc, Problem):
        return exc
    if isinstance(exc, ACPTimeout):
        detail = _TIMEOUTS[exc.reason]
        if exc.slept:
            detail += " 期间检测到 Mac 休眠。"
        return Problem(504, f"acp_{exc.reason}_timeout", detail)
    if isinstance(exc, TimeoutError):
        return Problem(504, "acp_timeout", "等待助手超时，请核对任务状态。")
    if isinstance(exc, ACPFailure):
        status, message = _FAILURES[exc.reason]
        return Problem(status, f"acp_{exc.reason}", message)
    return Problem(502, "acp_failed", "助手调用失败，请核对配置和操作记录。")


def interruption(request: Prompt, problem: Problem) -> str:
    failure = problem.failure
    if request.project and (
        (failure.code.startswith("acp_") and failure.code not in {"acp_queue_timeout", "acp_startup_timeout"})
        or failure.code in {"bridge_lost", "bridge_timeout", "desktop_failed"}
    ):
        return f"{failure.message} 项目中可能已有改动，请先核对，避免重复执行。"
    return failure.message
