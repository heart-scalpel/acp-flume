# acp-flume

一个可以嵌进 Python 服务的薄 agent harness。Flume 负责一次对话里的模型调用、工具边界和最终回答。LangChain 的 `create_agent` 编译 LangGraph 图。宿主提供模型、提示词、工具和身份，需要 HTTP、SSE、取消与回放时接 [Sluice](https://github.com/heart-scalpel/sluice)。

## 从一次调用开始

Python 3.12+。在仓库根目录执行 `uv sync --locked`。下面的例子使用 LangChain 自带的离线模型，能独立跑通整个流。

```python
import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel

from acp_flume import Harness, Result, TextDelta


async def main() -> None:
    agent = Harness(FakeListChatModel(responses=["找到两条反馈。"]))
    async for event in agent.astream("有多少反馈？"):
        if isinstance(event, TextDelta):
            print(event.delta, end="", flush=True)
        elif isinstance(event, Result):
            print("\n", event.usage)


asyncio.run(main())
```

在另一个 uv 项目里执行 `uv add /path/to/acp-flume` 即可安装。运行时只需要 LangChain、LangGraph 及 Pydantic。模型 SDK 和网关按宿主需要安装。要用业务数据实测，见 [consumer-insights 本地接入](examples/README.md)。

## 装配一次，复用同一张图

```python
from langchain.tools import ToolRuntime, tool
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver

from acp_flume import Card, Harness, Limits, Run, Turn
from acp_flume.tools import ask_clarification


@tool(response_format="content_and_artifact")
async def current_zone(runtime: ToolRuntime[Run]) -> tuple[str, Card]:
    """Read the current user's time zone."""
    zone = runtime.context.turn.zone_id or "unknown"
    return zone, Card(tool_type="timezone", tool_action="show", tool_result=zone)


def build(model: BaseChatModel) -> Harness:
    return Harness(
        model,
        system_prompt="需要时读取当前时区。关键信息不足时单独调用 ask_clarification。",
        tools=[current_zone, ask_clarification],
        limits=Limits(max_model_calls=5, max_tool_calls=4),
        namespace="calendar",
        checkpointer=InMemorySaver(),
    )


async def answer(agent: Harness) -> str:
    result = await agent.ainvoke(Turn(
        query="我在哪个时区？", session_id="s1", user_id="u1",
        zone_id="Asia/Shanghai", allowed_tools=frozenset({"current_zone"}),
    ))
    return result.content
```

- **身份和权限**由宿主填入 `Turn`。不要把客户端字典直接展开成 `Turn`。工具集默认全部可用，空的 `allowed_tools` 禁用全部工具。宿主仍需校验每次数据访问的权限。业务字段可以放进 `Turn` 子类，在工具里从 `runtime.context.turn` 读取。
- **会话记忆**默认关闭。传入 LangGraph checkpointer 时必须指定 `session_id`，线程键由 `namespace`、`user_id` 和 `session_id` 共同确定。共享存储时给不同应用或租户分配不同命名空间。时区不参与分区。宿主需串行处理同一会话，Sluice 自带这一约束。内存示例仅适合单进程开发。
- **中断恢复**会补齐上一轮缺失的工具回复，将结果标记为未知。Flume 不自动重试工具。写操作仍需使用业务幂等键并核实外部状态。异步工具应传递取消，在线程里运行的同步调用在超时后仍可能继续执行。
- **扩展**使用原生 `middleware=[...]`。按需加入 `TodoListMiddleware`、`SummarizationMiddleware`、`ModelRetryMiddleware` 或自定义 `AgentMiddleware`。Flume 的执行策略最靠近模型和工具。重试模型仍计入调用预算。宿主负责模型客户端与存储的生命周期。

## 流和结束语义

`ainvoke` 消费与 `astream` 相同的执行路径。每次成功恰好产生一个 `Result`，异常和取消向上抛出。提前退出流时使用 `contextlib.aclosing`。

| 事件 | 含义 | Sluice 映射 |
| --- | --- | --- |
| `TextDelta` | 按消息 ID 追加的临时文本 | `message.delta` |
| `ToolStarted` / `ToolFinished` | 调用 ID、工具名、是否成功 | `tool.called` / `tool.result` |
| `Card` | 工具明确选择公开的 JSON 数据 | `show_card` |
| `Result` | 单次回答快照，含正文、卡片、用量与停止原因 | `message.completed` 和供 supervisor 消费的唯一 final chunk |

使用 `Result.content` 替换临时文本。卡片已在流中显示时，按最终快照恢复即可，避免重复追加。工具参数和普通工具返回值不会自动进入展示事件。模型仍可能在回答里复述其输入。需要在展示前审核正文时，传 `stream_tokens=False`，在中间件返回前完成校验。进度和公开卡片仍然实时发送。需要保密的字段请在调用模型、保存检查点或开启追踪前移除。

默认每轮最多调用模型 8 次、工具 12 次，同一工具同参数最多执行 2 次。工具超时 30 秒，文本最多 16,000 字符。并行批次在执行前整体检查。直接返回的工具只能单独调用。模型超限、工具超限或重复时会在预算内留一次无工具回答机会。没有可用回答时抛出 `ModelError`。

`stop_reason` 取值为 `completed`、`direct`、`budget`、`repeat` 或 `length`。用量来自模型上报，缺报次数见 `usage.unmetered_calls`。可选 `max_tokens` 在模型返回后检查，达到阈值或缺报就停止新工具调用。单次生成或收尾仍可超出该阈值，请同时设置供应商输出上限。整轮超时由宿主的 `asyncio.timeout` 或 Sluice 控制。

## 接 Sluice

宿主环境安装 `sluice-gateway` 后再导入适配器。以下函数把上面装配好的 agent 接到已有网关配置的 `default` 路由。

```python
from sluice import create_app

from acp_flume import Harness
from acp_flume.sluice import agent_factory


def gateway(agent: Harness):
    return create_app(agent_factories={"default": agent_factory(agent)})
```

默认从 `platform_input.query` 读取问题，字段缺失时取 `business_input.query`。身份取自网关解析后的 `request.run`。应用需在可信边界确定身份，可通过 `agent_factory(agent, map_turn=...)` 提供同步映射。Sluice 会对无效用户 ID 回退到默认用户，多用户应用应避免共享匿名历史。网关把卡片保存在最终输出的 `effects` 中。Run 准入、超时、SSE 终态和回放仍由 Sluice 负责。

## 验证

| 命令 | 范围 |
| --- | --- |
| `make verify` | 严格类型、Ruff、构建、真实编译图和离线测试 |
| `make verify-sluice` | 适配器和集成测试类型检查、Sluice ASGI、临时 PostgreSQL 与 Redis、SSE 回放和取消 |
| `make verify-live` | 额外接通本地模型和有数据的洞察工作区，逐条核对引用，见[示例说明](examples/README.md) |

网关检查需要 Docker，默认用 `../sluice/packages/sluice`。可以传 `SLUICE=/path/to/sluice/packages/sluice`。临时服务绑定回环地址并在退出时清理，不使用业务数据库。
