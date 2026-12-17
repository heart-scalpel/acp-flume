# 本地消费者反馈示例

[通过 ACP 聚类](#通过-acp-聚类) 会重新计算整个项目的有效反馈分组。以下问答示例适合查看工作区已有分组的原句。

[insights.py](insights.py) 只读 `GET /api/projects/{id}/issues`。工作区决定项目、关键词、日期、分组和页码。模型只选择本页要阅读的样本数量，默认 5 条，上限 12 条。代码不创建项目、采集任务或写回分析。

## 本机运行

在 `acp-flume` 根目录执行 `uv sync --locked`。先确认本地洞察工作区已经运行，并且项目里有整理完成的痛点。

如果已有支持 Chat Completions 和指定工具调用的本地模型，直接使用它的端口和模型名。也可以在第一个终端运行以下命令，复用标准 Compose 安装的 Qwen3 4B。

```sh
./examples/local-qwen
```

脚本使用已有的 `consumer-insights:local` 镜像和 `consumer-insights_modelcache` 卷，默认监听 `127.0.0.1:8000`。可以设置 `INSIGHTS_IMAGE`、`INSIGHTS_MODEL_VOLUME` 和 `MODEL_PORT`。容器只读挂载权重，内存上限约 4.8 GiB，模型上下文 3,072 tokens。等待 Uvicorn 就绪，使用后按 Ctrl+C 结束。该服务只用于本机开发。

每次启动会从 PyPI 下载 `starlette-context`。若镜像缺少 `llama_cpp`，脚本还会从 GitHub Releases 和 PyPI 下载推理依赖，支持 Linux 下的 CPython 3.12（ARM64 和 x86_64）。所有下载均校验 SHA-256，包只安装到容器内的临时目录。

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

## 通过独立服务调用

在 acp-flume 根目录先运行 `make config`。按 [模型配置](../README.md#使用真实模型) 将默认回显换成支持指定工具调用的模型。打开 `config.yaml`，取消 `extensions.insights` 和 `agents` 中 `name: insights` 两处示例的注释。把 `project_id` 改成已授权的项目编号，默认工作区地址是 `127.0.0.1:8789`。

在 `.env` 中填写 `INSIGHTS_TOKEN`，或在启动 API 的终端中使用上文的 `export` 命令。项目编号由服务器配置决定，客户端只能提问。该路由会把选中的反馈样本发给所配置的模型，使用外部模型前请确认数据授权。

```sh
make doctor
make dev
```

在另一终端请求洞察路由，普通聊天仍走 `default`。

```sh
curl -fsSN http://127.0.0.1:2027/api/runs/stream/insights \
  -H 'Content-Type: application/json' \
  -H "traceparent: 00-$(openssl rand -hex 16)-$(openssl rand -hex 8)-01" \
  -d '{"platform_input":{"query":"排名第一的重复痛点是什么？结合当前页两条反馈，列出记录编号。"},"business_input":{}}'
```

`show_card` 给出原句和来源，`message.completed` 给出校验过引用编号的回答。这个示例使用独立的提示词和预算，每轮最多两次模型调用、一次工具调用。

## 嵌入服务

宿主维护一个带工作区认证的 `httpx.AsyncClient`，设置 `base_url` 和超时。在启动时调用 `researcher(model, client, project_id, selection=Selection(...))` 得到 `Harness`。用 `await agent.ainvoke(question)` 直接调用，或将 `agent_factory(agent)` 注册到 Sluice。每份配置绑定一个授权范围，宿主负责鉴权。不要用请求里的任意项目 ID 代替已授权项目。

[ask.py](ask.py) 给出本地客户端生命周期。[live_insights.py](../integration/live_insights.py) 用临时配置启动同一个服务入口。保持模型和工作区运行，在当前终端导出 `INSIGHTS_TOKEN` 与 `INSIGHTS_PROJECT`，再执行以下命令。

```sh
make verify-live
unset INSIGHTS_TOKEN
```

可用 `INSIGHTS_PORT`、`MODEL_PORT` 和 `MODEL_NAME` 覆盖联调默认值。验证会启动临时 PostgreSQL 与 Redis，通过仓库内的 Sluice 发起一次真实查询，再独立读取工作区比对原句、编号、区间和链接。请使用有数据且验证期间不在重新整理的项目。

## 通过 ACP 聚类

在仓库根目录执行 `make install`。本例使用 consumer-insights 的标准本机安装，要求 `consumer-insights:local` 镜像和 `consumer-insights_modelcache` 卷已存在，卷中已下载多语言 MiniLM 权重。项目需完成同步和整理。运行上文的 `./examples/local-qwen`，等待模型在端口 8000 就绪。

在另一个终端设置授权项目，然后运行完整验证。测试使用 [cluster.yaml](cluster.yaml)，单独启动临时 PostgreSQL 与 Redis，不需要先运行 `make dev`。

```sh
export INSIGHTS_TOKEN="$(../consumer-insights/scripts/compose token)"
export INSIGHTS_PROJECT=1
export INSIGHTS_PORT=8789
make verify-cluster
```

检查会经过 `/api/runs/stream/acp`，要求一次模型调用、一次成功的 `invoke_acp_agent`、可回放的 SSE 和一致的数据库结果。它会再次读取导出，逐条核对编号、原句、中文整理和链接。请使用至少能形成一组的项目。终端输出含 `report` 的 JSON，路径相对于仓库根目录。

要启动常驻 API，保留上述环境变量并运行以下命令。也可以将示例里的模型、预算、`acp_agents` 和路由合并到根目录的 `config.yaml`，随后直接运行 `make dev`。

```sh
SLUICE_APP_CONFIG_PATH=examples/cluster.yaml make dev
```

用另一个终端发起任务。

```sh
curl -fsSN http://127.0.0.1:2027/api/runs/stream/acp \
  -H 'Content-Type: application/json' \
  -H "traceparent: 00-$(openssl rand -hex 16)-$(openssl rand -hex 8)-01" \
  -d '{"platform_input":{"query":"请调用 cluster 对当前项目全部有效痛点做一次聚类，返回统计和报告位置。"},"business_input":{}}'
```

模型只负责委派。[cluster-agent](cluster-agent) 只做一件事，按服务端指定的项目、端口和阈值计算全量分组。提示词不能改变这些参数。向量容器禁用网络，只读挂载模型卷。不会写回工作区。SSE 与网关结果只包含统计、输入摘要和路径。原句和来源保存在本机 Git 忽略的 `.local/clusters/project-*/` 目录中。使用后在设置令牌的终端执行 `unset INSIGHTS_TOKEN`。

### 怎么看结果

- `total` 是项目可见反馈数。聚类输入 `eligible` 是工作区提取痛点并去重后的全部记录。使用 `/issues.csv` 跨页取数，与 `/issues` 核对总数，逐条验证原句确实来自标题或正文。同步未完成、整理失败或数据不完整时停止。示例在内存中计算两两相似度，超过 1,000 条有效记录时会显式报错。
- [聚类算法](clustering.py) 不读取已有的「痛点」标签。用多语言 MiniLM 分别向量化「具体困难」和「困难原句」，将两种余弦相似度按 65% 和 35% 加权。采用完全链接层次聚类，每组任意两条记录均需达到 `--threshold`，默认 0.64。提高阈值会更严格。语义相近仍可能包含不同诉求，需复核。
- `clusters` 只统计至少两条记录的候选组，`singletons` 是单列条数。`report.md` 按条数排序，每组选取组内平均相似度最高的真实记录作代表。`clusters.json` 保存全部成员和证据。相同内容的报告会复用同一目录。
