# 用本地反馈回答一个问题

[insights.py](insights.py) 只读 `GET /api/projects/{id}/issues`。工作区决定项目、关键词、日期、分组和页码。模型只选择本页要阅读的样本数量，默认 5 条，上限 12 条。代码不创建项目、采集任务或写回分析。

## 本机运行

在 `acp-flume` 根目录执行 `uv sync --locked`。先确认本地洞察工作区已经运行，并且项目里有整理完成的痛点。

如果已有支持 Chat Completions 和指定工具调用的本地模型，直接使用它的端口和模型名。也可以在第一个终端运行以下命令，复用标准 Compose 安装的 Qwen3 4B。

```sh
./examples/local-qwen
```

脚本使用已有的 `consumer-insights:local` 镜像和 `consumer-insights_modelcache` 卷，默认监听 `127.0.0.1:8000`。可以设置 `INSIGHTS_IMAGE`、`INSIGHTS_MODEL_VOLUME` 和 `MODEL_PORT`。容器只读挂载权重，每次启动从 PyPI 安装校验过哈希的 `starlette-context` 到临时目录。容器内存上限约 4.8 GiB，模型上下文 3,072 tokens。等待 Uvicorn 就绪，使用后按 Ctrl+C 结束。该服务只用于本机开发。

第二个终端执行以下命令。把项目编号换成自己工作区的值。令牌通过环境传给客户端，命令不会打印令牌。

```sh
export INSIGHTS_TOKEN="$(../consumer-insights/scripts/compose token)"
export INSIGHTS_PROJECT=1
uv run --locked python -m examples.ask --project "$INSIGHTS_PROJECT" \
    '排名第一的重复痛点是什么？结合当前页两条反馈，列出记录编号。'
```

命令输出 JSON。正文见 `content`，证据在 `cards[0].tool_result.entries`。每条包含记录编号、渠道、原句、中文整理、来源链接以及原文字段和区间 `[start, end)`。数据来自本地工作区，可能含个人信息。

- 用 `--issue '完整分组名'`、`--page 2`、`--q '关键词'`、`--recent` 切换数据范围。第 2 页及以后请同时指定分组。上游对不存在的分组或页码会回退，此例会将不匹配的结果视为无可引用原句。
- 工作区默认端口 8789，模型默认端口 8000、名称 `local`。可传 `--workspace-port`、`--model-port` 和 `--model`。接口都固定在回环地址。
- 若本地模型上下文不足，缩小筛选范围或请求更少的样本。空结果不再调用模型。缺少引用或引用本次样本以外的编号会触发 `ModelError`，正文不会提前输出。
- 编号校验只能确认引用落在本次样本中。请对照原句核实模型归纳，尤其注意聚合组“单条反馈”和待处理、失败记录。分组列表最多展示前 10 组。

## 嵌入服务

宿主维护一个带工作区认证的 `httpx.AsyncClient`，设置 `base_url` 和超时。在启动时调用 `researcher(model, client, project_id, selection=Selection(...))` 得到 `Harness`。用 `await agent.ainvoke(question)` 直接调用，或将 `agent_factory(agent)` 注册到 Sluice。每份配置绑定一个授权范围，宿主负责鉴权。不要用请求里的任意项目 ID 代替已授权项目。

[ask.py](ask.py) 给出本地客户端生命周期。[live_insights.py](../integration/live_insights.py) 把同一套装配接到 Sluice。保持本机两个服务运行，使用上面的环境变量执行以下命令。

```sh
make verify-live
unset INSIGHTS_TOKEN
```

可用 `INSIGHTS_PORT`、`MODEL_PORT`、`MODEL_NAME` 和 `SLUICE` 覆盖联调默认值。验证会启动临时 PostgreSQL 与 Redis，通过 Sluice 的 ASGI 路由发起一次真实查询，再独立读取工作区比对原句、编号、区间和链接。请使用有数据且验证期间不在重新整理的项目。
