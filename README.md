# acp-flume

Flume 用 LangChain 的 `create_agent` 编译 LangGraph 图，负责一轮对话里的模型调用、工具边界和最终回答。仓库自带 [Sluice wheel](vendor/)，提供 HTTP、SSE、取消、持久化和回放。也可以[只安装 Python 库](#作为-python-库使用)。

## 在 Codex 和 Web 之间协作

[本机工作台](http://127.0.0.1:2028/) 把 Codex 聊天、ACP 会话和每一轮回复的去向放在一起。可以留在当前 Codex 聊天，委托 Claude Code、agy 或独立的 Codex ACP 在实际项目中改代码、运行测试、查证或评审，在 Web 查看结果。工作台直接连接本机配置的 ACP 程序，用 SQLite 保存会话，无需启动 Sluice 网关、Docker 或调度模型。

### 新机器快速启动

在 macOS 或 Linux 上准备 Git、Make、OpenSSL、Python 3.12+、uv、Node.js 22.12+ 和 npm。在这台机器上安装并登录 Codex、Claude Code 和 Antigravity CLI，确保 `claude` 和 `agy` 在 PATH 中。Codex 需要支持 App Server 的静默注入和队列接口。

```sh
git clone git@github.com:heart-scalpel/acp-flume.git
cd acp-flume
make quickstart
```

打开 [Vennsay 讨论区](http://127.0.0.1:2028/#topic/new)，或在新 Codex 聊天中输入「用 $acp-flume 请 Claude 和 agy 一起评审这个方案」。以后运行 `make web` 即可。只想装好后从 Codex 按需启动，可以把最后一步换成 `make setup`。

快速启动会检查 Codex 接口、安装 ACP 适配器、校验配置、构建 Web，并将仓库内的 [Codex 技能](skills/acp-flume/SKILL.md) 链接到 `~/.agents/skills/acp-flume`。请保留仓库目录，技能会从这里运行。已有的其他同名技能不会被覆盖。每台机器独立保存登录信息、配置和讨论历史。

首次安装或仍在使用未修改的 echo 示例时，使用 [直连模板](examples/cli.yaml) 生成 `config.yaml`。已自定义的配置会保留。程序只在本机 `.env` 补充缺少的 CLI 路径。若未检测到正确版本，可在 `.env` 中指定 `FLUME_CODEX_PATH`、`FLUME_CLAUDE_PATH` 的绝对路径。只有部分助手时，按[本机 CLI](#使用本机-cli) 手动配置，再运行 `make install-skill` 和 `make web`。

如果技能已经启动服务，`make web` 会复用它。前台运行时按 Ctrl+C 停止。后台服务写入 `.local/desk/server.log`，可以用 `lsof -nP -iTCP:2028 -sTCP:LISTEN` 查找进程，确认对应 `python -m server.desk` 后发送 SIGTERM。更改配置后需重启工作台。

### 用 Docker Compose 启动整套服务

想把工作台和网关放进容器时，按上面准备好本机 CLI 和开发工具，再安装 Docker 和 [Compose 2.30 或更新版本](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/)。在仓库根目录用 `make docker-up` 替换 `make quickstart`。

```sh
make docker-up
make docker-ps
```

一条命令会安装适配器和 Codex 技能，构建镜像，启动 [Compose 服务](compose.stack.yaml) 和本机连接程序。首次需要下载依赖。网关等数据库和缓存就绪后自动迁移专用 PostgreSQL。命令会等到两个 HTTP 接口与本机连接都就绪，再打印地址。

| 组件 | 入口与用途 |
| --- | --- |
| `desk` | [实时讨论](http://127.0.0.1:2028/#topic/new) 和 [就绪检查](http://127.0.0.1:2028/api/ready)，SQLite 保存在 `workspace` 卷 |
| `gateway` | [Sluice API](http://127.0.0.1:2027/docs) 和 [就绪检查](http://127.0.0.1:2027/ready)，沿用启用的 ACP 直连路由 |
| `postgres`、`redis` | 网关的运行记录和流式消息，只连内部网络，不向宿主机发布端口 |
| 本机 CLI 连接程序 | 复用本机 Codex、Claude Code、agy 的登录与桌面聊天，通过 [Compose exec](https://docs.docker.com/reference/cli/docker/compose/exec/) 的标准输入输出连接两个容器 |

工作台和网关只[发布到本机回环地址](https://docs.docker.com/engine/network/port-publishing/)。默认工作台端口被其他服务占用时，首次启动会尝试 [21228](http://127.0.0.1:21228/#topic/new)，以启动输出为准。需要自定端口时运行 `make docker-up DESK_PORT=21228 UVICORN_PORT=21227`。已安装的技能自动使用本次启动的工作台。两个工作台并存时，访问旧记录可显式指定 `~/.agents/skills/acp-flume/scripts/flume --port 2028 sessions`。

- Compose 模式使用 [ACP 直连模板](examples/cli.yaml) 和本机开发配置。网关路径示例为 `/api/runs/stream/claude`。需要自定义调度模型时可按下文单独启动网关。
- 镜像不带本机 `.env`、`config.yaml`、登录目录和聊天记录。容器不挂载用户目录或 Docker 套接字。CLI 仍在本机以当前用户身份运行，参与讨论的助手可能调用远端模型。请只在可信的本机使用，保持回环端口绑定。
- 容器的数据卷和原生工作台的 `.local/desk` 分开。请保留本机 `.env` 和 `.local/stack/bindings`，后者只记录这套工作台创建的 Codex 聊天编号。切换部署方式不会自动迁移历史。
- 运行 `make docker-down` 停止容器和本机连接程序，保留三个数据卷。重启电脑或更新代码后运行 `make docker-up`。单独运行 `docker compose up` 使用的是开发环境的数据库配置。连接异常时检查 `make docker-ps`、`.local/stack/worker.log` 与 `docker compose -f compose.stack.yaml logs --tail=50 desk gateway`。已发出但缺少回执的操作请先核对目标聊天，连接恢复后不会自动重发。
- 改动 `FLUME_CODEX_PATH`、`CODEX_HOME` 或助手配置后，在任务空闲时再次运行 `make docker-up`。即使只在当前终端设置变量，连接程序也会按生效配置重新启动。切换登录目录后，原目录中的聊天可能暂时不可用。
- `make verify-compose` 会另建临时 Compose 项目，用本机 Codex CLI、隔离的用户目录、离线模型和测试 ACP 进程验证取消、双向插话、静默写入、单次综合、重启恢复和 CLI 切换。结束时仅删除这次测试的资源。

### 从 Codex 委托项目任务

在当前 Codex 聊天说「用 $acp-flume 让 Claude 修复这个问题并跑测试，再请 agy 验证结果」。技能从调用目录启动对应 CLI，并把同一绝对目录交给 ACP 会话。请在要操作的项目里运行技能。可以直接调用 `ask codex` 让独立的 Codex ACP 接手任务，无需新开桌面聊天。

直连模板的项目任务沿用各自的原生权限，模型和推理强度默认跟随 CLI。工作台中的「助手强度」会保存你为各助手选择的模型与思考深度组合。项目说明、技能、MCP 和工具由各 CLI 按自身配置加载。Flume 传递调用方的 `PATH`、`VIRTUAL_ENV`、`CONDA_PREFIX`，保留本机 CLI 的配置目录及显式设置的 `env`。不会复制整个终端环境、桌面聊天权限或全部环境密钥。服务端显式配置优先。

- `ask`、`discuss` 和点名的 `post` 默认使用项目。单人结果含本机 `directory` 及 `activity`，包括助手报告的模式与工具调用数。调用数不能证明任务成功，仍需核对文件、命令和输出。续聊应使用原项目目录。同一目录的 ACP 任务串行执行，其他桌面进程仍可同时修改文件。
- 需要原生授权时，前台返回 `awaiting_permission`。在发起聊天用 `pending` 或 `pending 请求UUID` 核对待决操作，选择 `approve 权限UUID` 或 `reject 权限UUID`。决定仅对该操作生效，不会选择永久允许。180 秒未响应则拒绝或取消。单人任务用 `wait 轮次UUID` 继续等待，可用 `cancel 轮次UUID` 停止。多人任务用 `topic 讨论UUID` 查看进度。取消不会撤销已有的改动。
- Web 追问、网关、自动互评和 `--isolated` 不会获得项目 ACP 会话。它们使用临时目录和 `isolated` 配置。综合和回传只提供材料，不授权重复执行。绑定聊天由桌面端持有时，按桌面端提示处理权限。已存在的 Codex 聊天保留原来的权限设置。
- 技能通过仅本机用户可访问的 Unix 套接字登记项目和处理授权。Compose 与 Web 仅收到项目标识，不能通过请求指定任意工作目录、命令或环境。模型回答可能主动包含路径和内容，工作台会照常保存这些回答。只在可信项目中使用。

更新后运行 `make docker-up` 或在本机版运行 `make setup` 并重启。完全未修改的上一版直连模板会自动升级。自定义 `config.yaml` 保持原样，如需使用原生权限，请对照 [直连模板](examples/cli.yaml) 将仅针对临时目录的 `session_mode` 和额外沙箱参数移入 `isolated`。

### 实时讨论

在 [Vennsay](http://127.0.0.1:2028/#new) 的「新会话」里写下问题。选一位助手单独对话，默认只在 Web 查看回复，点「回传到 Codex」可另选去向。点「只问 Codex」会取消其他选择。选两到六位评审时，各自回答后由 Codex 总结。需要互评时，发送前勾选「互评两轮」。点「…」可补充上下文、设置讨论标题。

桌面左栏和手机首页的「最近会话」将单人会话与多人讨论按最近活动时间混排。点击标题即可切换，手机上点「全部」展开更早的记录。按 ⌘ K / Ctrl K 可以按标题、助手名或会话 ID 搜索。

点「最近会话」旁的「管理」，勾选单人会话或多人讨论，点「归档」。也可以先搜索，再全选匹配项。归档后，最近列表和默认搜索会隐藏这些会话，原链接仍可用，正在运行的任务会继续。要放回列表，在「管理」里切到「已归档」，勾选后点「恢复」。

也可以在任意 Codex 聊天说「用 $acp-flume 请 Claude 和 agy 实时讨论刚才的方案，只发目标和约束」。每个议题立即绑定一个新 Codex 聊天。发起聊天保留私有上下文，可继续使用。**讨论区和绑定聊天属于同一公开范围**，其中的用户发言、简报、附件、助手原文和 Codex 最终回答可供全体讨论成员阅读。

| 想做的事 | 操作与结果 |
| --- | --- |
| 看总结 | 在多人讨论顶部点「总结」，按轮次看结论、依据、分歧和改判原因。点引文直达对应发言，点「回到总结」或按 Esc 返回。点「在讨论中查看」可回到讨论中的综合位置 |
| 看原文 | Web 实时显示原文。能直接写入时，Flume 用 `thread/inject_items` 静默同步。桌面端占用聊天时，待同步原文随下一条发给 Codex 的提问或综合一起送达。两种方式都不会逐条唤醒 Codex |
| 补充信息 | Web 默认「仅发布」，无人需要回复。可在输入框旁的「…」选择「更新共同要求」，已开始的回答沿用原来依据，之后的邀请带入新要求 |
| 插话 | 在绑定聊天直接发言，或在 Web 选 Codex。Codex 的回答同步到 Web。其他成员在下次被点名时读到，不会被自动唤醒 |
| 请 agy 回应 Claude | 可选中 Claude 的一句原话，点「请 Antigravity 回应」，确认引文后发送。也可在输入框开头输入 `@agy `。只调用 agy，问题与回复仍然公开。原文里的 @ 不会触发调用 |
| 交给 Codex 主持 | 明确开启后，Codex 根据公开发言提问两次，每次邀请本议题的评审分别回应，结束后综合一次。随时暂停或继续，已发出的请求可以完成。默认不开启 |
| 更新要求并重评 | 点输入框左侧接收人，选择「新一轮」并写明新要求。未完成的旧评审停止，沿用绑定聊天和公开历史。新一轮需要重新委托主持 |

Codex 提取最影响判断的几条结论，逐条说明依据和证据缺口。有分歧时列出各方原话，改判时写清原判断、触发改变的证据和新判断。点引文可看上下文，用「上一处原话」「下一处原话」对照同一结论下的发言。

「讨论」页的「标出引文」开关（窄屏上为「引文」）默认开启。总结引用的原话会标成黄色，点原话可查看对应结论。点击引文跳转时，当前这句会加深底色并加下划线。关掉开关后，跳转时仍会临时标出当前这句。

判断来自 Codex。高亮只表示在本轮对应成员的发言中找到了引文，不能证明结论成立。旧总结里的「已核实」显示为普通「结论」，引文缺失或无法唯一定位时显示「未核实」。原始回复保持不变。总结后新增的回复可从总结页直接打开，不自动改写原总结或再次调用模型。

每次点名时，工作台读取已同步的公开原文，按时间顺序组装一次输入。同批助手共用这份记录，分别在新的 ACP 会话中回答。点回复旁的「…」可查看「回答依据」，其中列出带入的原文和因容量限制未带入的记录，可核对当次输入，无法证明模型理解了每句话。每次公开评审输入最多 96,000 字符，包含邀请和身份提示。空间紧张时优先保留最近的共同要求、综合和各方最近发言，按整条取舍。历史原文保留在 Web。旧版回复没有这份记录。

讨论直接调用受邀助手，不预查额度。助手报错或超时后，工作台保留失败原因，本轮后续互评和「全体助手」追问都会跳过它。仍可手动点名单独重试。新一轮重新邀请全部成员。

委托主持后，若只剩一位助手，Codex 会继续追问它。若无人可继续，互评提前结束。每轮等所有已发出的评审完成或失败，只要有一份成功，就用 `thread/queue/add` 提交一次综合，保留中途缺席者此前的有效回复。没有成功回复时不触发综合。综合提交后的定向追问只追加原文。普通插话不会自动启动新一轮。Web 分别显示排队、执行与最终完成状态。

工作台通过本机 Codex App Server 读写绑定聊天。保持聊天打开即可。桌面端持有写入权时，Flume 将本轮尚未同步的共同简报、公开发言和完整回复随 Web 插话、主持提问或综合一起排队，不打断正在进行的回答。仅发布或综合后的助手追问本身不会触发 Codex，原文等下次投递或恢复静默写入时再同步。入队不代表送达。核对聊天中的请求编号和正文摘要后才标为「已随消息送达 Codex」，收到最终答复才标为「已综合」。若附件超过 900,000 字节，Flume 会提示改用静默写入，保留原文。建聊或写入回执丢失时，请先核对绑定聊天。工作台按请求编号核对已排队的任务，不会盲目重建聊天或重发结果未知的消息。

新聊天设置标题后才会显示「打开 Codex」。如果中途关停，工作台会用已记录的聊天编号检查能否继续。当 Web 提示找不到尚未写入的空聊天时，请先确认 Codex 登录目录，再点「重新核对」。只有再次确认原聊天不存在且从未尝试写入内容时，才会新建聊天。未拿到聊天编号或静默写入结果未知时，不会自动重建或重发。

### 助手强度

桌面点左栏下方的助手，手机点顶部「强度」。每个助手独立保存一个默认值，Web 和连接到同一工作台的 Codex 技能共用。选档只影响下一次 ACP 调用。正在执行的任务、已有回复和绑定的 Codex 聊天（含主持与综合）不受影响。网关和独立 `server.cli` 仍按自己的配置运行。

| 档位 | Codex | Antigravity |
| --- | --- | --- |
| L1 快速 | GPT-6 Luna · low | Gemini Hydrogen · low |
| L2 均衡 | GPT-6.2 Sol · medium | Gemini Carbon · medium |
| L3 深度 | GPT-6.3 Astra · ultra | Gemini Neon · xhigh |

- 「原生」沿用 CLI 与现有配置。Claude 只用原生 Opus，显示助手回报的思考深度，其他档位置灰。助手返回 `default` 时显示「原生默认」。
- 工作台用不发送问题的临时会话检查组合。每一档都按助手返回的模型和思考深度确认，未确认的组合不可选。实际调用前再次校验，配置失效时停止发送，重新选档或恢复原生即可。档位方便在同一助手内选择，不代表跨助手性能排名。
- 侧栏显示下次调用的默认配置。每条新回复单独显示本次会话回报的配置，旧回复缺少回报时不补填。切档会在下次调用时为该单人会话重建 ACP 进程，并带入最近的成功问答。

### 任务保活与超时

macOS 上，Claude、agy 和 Codex 在获得执行名额后共用本机进程的一条 `caffeinate -i` 保活请求，最后一个任务结束、失败或取消后释放。保活不阻止屏幕熄灭，无法保证合盖、主动睡眠或断电后任务继续运行。排队、模型检测、会话缓存和网页心跳都不会单独申请保活。其他系统沿用自身电源策略。

Flume 发起的 Codex 综合和点名回复共用这条保活请求。收到队列回执后，只有在绑定聊天中核对到请求编号和原文匹配、回合正在运行时才申请。回合结束或跟踪连接关闭时释放。Flume 向新建聊天回传时也会在首轮执行期间申请，不接管已有聊天中的其他回合。

[直连模板](examples/cli.yaml)为每个任务设置以下时限。计时使用单调时钟，在 Mac 上只计算系统清醒的时间。

- 工作台单独计算排队时间，最多 10 分钟。开始执行后，连续 10 分钟没有进展即超时。当前会话的有效文字、思考片段、工具执行进度或授权交互会重新计时。思考内容不进入回答和日志。单次授权仍在 180 秒后失效。
- `extensions.limits.tool_timeout` 限制单次执行总时长，含启动时间，默认模板为 30 分钟。网关整轮最多 30 分 30 秒。自定义配置继续使用原有上限。独立使用 Python ACP 工具时，默认上限为进展时限的三倍。
- 工作台分别提示排队或执行超时、明确的网络故障、授权失败和身份验证错误。超时时若检测到 Mac 曾休眠，提示会注明。中断后请先核对项目和原任务，Flume 不会自动重跑。

在 Mac 上可用 `pmset -g assertions` 核对本机连接程序对应的 `PreventUserIdleSystemSleep`，通过进程编号区分其他应用的保活请求。

### 单人会话

在 Codex 里说「用 $acp-flume 请 Claude 比较刚才的两个方案，只发送目标、约束和已验证的事实。回来后告诉我你采纳哪些建议」。Codex 从当前对话提炼资料，工作台不拉取整段 Codex 聊天。Web 可以展开每一轮的「已附上下文」，也能单独编辑下一轮的背景。

| 发起方式 | 默认去向 |
| --- | --- |
| Codex 中调用技能 | 直接将答案返回给发起聊天中的 Codex，由它接着答复。后台模式将答案排入发起聊天 |
| Web 中继续 Codex 发起的会话 | 排入最初的发起聊天。可在发送前更改回传位置，切换页面不影响已提交的任务 |
| Web 中独立新建会话 | 仅在 Web。可以选择已有 Codex 聊天，也可以为下一轮新建聊天 |
| 点击单条回复旁的「回传」 | 将该轮问题、完整回复、助手名和本机 ACP 会话链接发往指定聊天，无需重新调用助手。不会另附上下文字段，回复本身可能引用它 |

回传通过 [Codex App Server](https://learn.chatgpt.com/docs/app-server) 的标准输入输出完成。已有聊天用 `thread/queue/add`，状态「已排队」表示 Codex 已确认入队，可能需要打开目标聊天才会处理。新聊天用 `thread/start` 和 `turn/start`。项目任务显式指定 `ask --target new` 时沿用发起目录和 Codex 原生设置，普通回传新建只读聊天。「已发送」表示 Codex 接受了首轮，完成情况以目标聊天为准。点击回执可以直接打开对应聊天。如果连接中断，请先核对队列。系统会保留原答复，避免将同一条消息自动重发或改投。已有聊天的队列接口依赖 Codex 实验性 API，可用 `make verify-codex` 检查兼容性。

### 技能命令

从 Codex 的命令环境运行，`CODEX_THREAD_ID` 标识当前聊天。第一行是问题，其余行是选取的上下文。问题和背景各不超过 8,000 字，合计上限 15,000 字。

```sh
flume="$HOME/.agents/skills/acp-flume/scripts/flume"
"$flume" ask agy --title '回传策略评审' <<'END'
请指出最需要验证的一条故障路径。
同一条回复可能在浏览器断线后再次提交。已经为每轮生成独立的请求编号。
END
"$flume" sessions
```

- `discuss claude agy --title 讨论标题` 使用相同的标准输入格式，提交后返回 Web 讨论链接和新聊天的绑定情况。可用 `sessions` 查看当前聊天关联的讨论。加 `--host` 委托 Codex 在独立评审后继续主持两次互评。
- `topic 讨论UUID` 查看本轮进度和答复，加 `--history` 读取完整公开记录。`post 讨论UUID` 默认仅发布，加 `--change` 表示更新共同要求。用 `--to agy` 定向追问、`--to reviewers` 本轮点名所有评审、`--to codex` 向绑定聊天插话或 `--to all` 发起新一轮。新一轮也可加 `--host`。
- 用 `host start 讨论UUID` 委托已有讨论，若已综合则在原聊天开启后续轮次。用 `host pause 讨论UUID` 暂停后续自动邀请与综合，`host resume 讨论UUID` 继续。绑定聊天中可省略上述讨论 UUID。
- `ask agy --session 会话UUID` 继续追问，`read 会话UUID` 默认只取最近一轮，可用 `--limit 3` 调整到最近几轮（最多 8 轮）。读取结果省略原始上下文字段。目标聊天只读回它收到的或自己提出的问答。每个聊天只列出它发起或成功接收过回传的会话。
- `threads --search 关键词` 查找目标，给 `ask` 添加 `--target 聊天UUID` 或 `--target new` 指定去向。`deliver 会话UUID 轮次UUID 目标` 回传已完成的回复。
- `--background` 提交后直接返回会话链接和轮次编号。`--request-id UUID` 可用于网络重试，同一编号不能改写问题或目标。

工作台仅供可信的本机单用户使用。不要将端口暴露给局域网或反向代理。所选助手可能调用远端模型，请先移除凭据和无关材料。会话、问题、选定的上下文、最终回答和回执以明文保存在原生工作台的 `.local/desk/sessions.sqlite3` 或 Compose 工作台的数据卷，未完成的流式片段不进入历史。单人会话复用原生 ACP 进程，空闲 10 分钟、进程回收或重启后，用本会话最近至多 8 轮成功问答的摘录恢复上下文，历史摘录上限 12,000 字。多人讨论使用上面的公开记录规则。

`make verify-web` 运行本地接口测试、前端类型检查、lint、构建和 Chrome 端到端测试，需要本机安装 Chrome。`make verify-codex` 在临时目录中用已安装的 Codex CLI 和本地测试模型核对建聊、静默注入、双向插话、写入权交接与单次综合。两者都不会向个人 Codex 聊天发送测试内容。

## 独立启动

需要 Python 3.12+、uv、Make、OpenSSL 和带 Compose 的 Docker。首次启动会安装依赖并拉取 PostgreSQL 16 和 Redis 7 镜像。无需克隆其他仓库或填写模型密钥。

```sh
make dev
```

这个命令会补齐根目录缺少的 `config.yaml` 和 `.env`，启动两个本机容器，迁移专用数据库，再以前台热重载方式启动 API。等到 `Application startup complete`，在另一个终端运行以下命令。

```sh
curl -fsS http://127.0.0.1:2027/ready
make demo
```

就绪时返回 `{"status":"ready"}`。默认的 `echo` 模型只回显输入，回答以 `[echo]` 开头。你会看到 `agent.started`、`message.delta`、`message.completed` 和 `agent.finished`。整个请求会经过真实的 Flume 图、Sluice、PostgreSQL 和 Redis。

本机 [API 文档](http://127.0.0.1:2027/docs) 可查看接口。调用 `/stream` 和 `/wait` 要带 W3C `traceparent` 请求头。`make demo` 每次都会生成一个。直接调用示例如下。

```sh
curl -fsSN http://127.0.0.1:2027/api/runs/stream/default \
  -H 'Content-Type: application/json' \
  -H "traceparent: 00-$(openssl rand -hex 16)-$(openssl rand -hex 8)-01" \
  -d '{"platform_input":{"query":"用一句话介绍自己。"},"business_input":{}}'
```

在第一个终端按 Ctrl+C 退出 API，再执行 `make stop` 停止容器。数据卷会保留。开发环境默认关闭平台鉴权，三个端口都只绑定 `127.0.0.1`。

## 配置和代码入口

| 想做什么 | 从哪里看 |
| --- | --- |
| 调模型、提示词和每轮预算 | [config.example.yaml](config.example.yaml) 的 `extensions` |
| 注册 ACP 工具、跑完整的反馈聚类 | [可运行配置](examples/cluster.yaml) 和 [验证步骤](examples/README.md#通过-acp-聚类) |
| 调用 Codex、Claude 或 Google Antigravity | [CLI 配置](examples/cli.yaml) 和 [本机使用说明](#使用本机-cli) |
| 查看账号支持的模型和推理强度 | [选择模型和推理强度](#选择模型和推理强度) |
| 改路由名、并发或整轮超时 | 同一文件的 `agents`，对外路径用 `route`，默认等于 `name` |
| 改 API、PostgreSQL 和 Redis 端口，填写密钥 | [.env.example](.env.example)，默认端口依次为 2027、15432、16379 |
| 看启动时怎样创建模型、复用图、释放连接 | [server/app.py](server/app.py) 和 [server/config.py](server/config.py) |
| 看一次调用与网关事件如何对应 | [harness.py](src/acp_flume/harness.py) 和 [sluice.py](src/acp_flume/sluice.py) |
| 看数据库、迁移和流式网关 | [compose.yaml](compose.yaml) 和 [Sluice 上游源码](https://github.com/heart-scalpel/sluice/tree/2c8d21aaa8ad76fa0a5dbd5d0b786752030642bc/packages/sluice/src/sluice) |

`make config` 只生成缺少的文件。首次生成 `.env` 时会随机创建数据库密码。两个本地文件都被 Git 忽略。已有数据卷使用初始化时的密码，请保留对应的 `.env`。环境变量优先于文件，YAML 里的 `$NAME` 引用整个变量值。修改后用 `make doctor` 做离线检查，再重启 API。

### 可选的调度模型

只用 Codex、Claude 或 agy 时，直接按[本机 CLI](#使用本机-cli) 配置即可。以下设置用于启用 `default`、`acp` 和 `insights` 等需要调度模型的路由。

把 `config.yaml` 里 `extensions` 下的 `model: echo` 替换为下面的 `model` 块，保留同级的提示词和预算。这里以本机 OpenAI 兼容的 Chat Completions 服务为例。

```yaml
  model:
    name: local
    base_url: http://127.0.0.1:8000/v1
    api_key: $FLUME_MODEL_API_KEY
    temperature: 0
    timeout_seconds: 120
```

使用其他服务时替换模型名和地址，把密钥写在 `.env` 的 `FLUME_MODEL_API_KEY`。模型超时针对单次请求，路由的 `timeout_seconds` 覆盖整轮。开发模式下的 `/ready` 检查网关和存储，模型连通性用 `make demo` 验证。

需要引用一页消费者反馈时，按 [本地洞察示例](examples/README.md#通过独立服务调用) 启用 `insights` 路由。要对整个项目做聚类，使用下方的 ACP 工具。两个示例均需要显式启用。

### 接入 ACP 工具

在 `extensions.acp_agents` 以名字注册 Agent Client Protocol 程序。要让模型选择工具，在 `extensions.model` 配置支持工具调用的模型。[配置模板](config.example.yaml) 包含可取消注释的示例。每项设置 `command`、字符串数组 `args`、`description`、`env` 和 `timeout_seconds`。相对命令从服务启动目录解析。网关程序在临时目录中运行，文件参数请用绝对路径。密钥用 `env` 里的 `$NAME` 引用。

| 路由 | 行为 |
| --- | --- |
| `default` | 模型按需调用 `invoke_acp_agent(agent, prompt)`，工具结果可以进入下一轮模型输入 |
| `acp` | 在 `agents` 里另加 `name: acp` 后启用。模型选择一个已注册的 agent 并整理任务，直接返回子进程结果。缺少调用、未知 agent、超时或半截回复都会失败 |
| 与 ACP agent 同名的路由 | 在 `agents` 里显式声明，例如 `name: agy`。将原始问题直接交给指定 CLI，跳过调度模型。保留名称为 `default`、`acp`、`insights` |

模型只看到工具描述和可选名称。命令、参数和环境由服务端绑定。只注册可信的本地程序，临时目录不提供系统级隔离。Sluice 路由和单次 CLI 调用每次新建进程与会话，拒绝交互授权。项目任务可以使用各助手自带的文件和终端工具，授权在发起聊天处理。仅收集当前会话的文本答复，成功时要求 `end_turn`。服务限制由 `limits.max_tool_chars` 和 128,000 字符上限中较小者决定，超限直接失败。

运行 `make doctor` 验证配置，再重启服务。ACP 的 `timeout_seconds` 是无进展时限。请为 `limits.tool_timeout` 留出续期空间，并让路由超时和 `runtime.max_timeout_seconds` 覆盖工具与模型调用。`acp` 和同名直连路由都需要 `max_tool_calls >= 1`。`acp` 还需要 `max_model_calls >= 2` 预留收尾预算，成功时只调用一次调度模型。

在其他 Python 项目中用 `uv add '/path/to/acp-flume[acp]'` 安装可选依赖。从 `acp_flume.acp` 导入 `ACPAgent` 和 `build_invoke_acp_agent_tool`，把返回的工具放进现有 `Harness` 的 `tools` 即可。完整的直接返回装配见 [server/delegation.py](server/delegation.py)。

### 使用本机 CLI

先运行 `make config`。以 [examples/cli.yaml](examples/cli.yaml) 为模板配置根目录 `config.yaml`。只保留本机已登录的 CLI 和 `agents` 中的同名路由，`default_agent` 需指向其中一个。若三者都已就绪，也可以用 `export SLUICE_APP_CONFIG_PATH=examples/cli.yaml` 直接切换到完整示例。

直连示例只提供 `codex`、`claude`、`agy`，无需配置 `extensions.model` 或 `FLUME_MODEL_API_KEY`。已有混合配置可保留调度模型及其路由。

- **Google Antigravity** 使用原生 `agy acp`。先在终端用 `agy acp --help` 确认可用。默认从 `PATH` 查找 `agy`，也可将 `command` 设为绝对路径。只用它时无需安装 Node.js 适配器。
- **Codex 和 Claude** 需要 `make install-acp`。该命令使用 npm 将 [Codex 适配器](https://github.com/agentclientprotocol/codex-acp) 和 [Claude 适配器](https://github.com/agentclientprotocol/claude-agent-acp) 装入 Git 忽略的 `.local/acp`。在 `.env` 里将 `FLUME_CODEX_PATH`、`FLUME_CLAUDE_PATH` 分别设为对应 CLI 的绝对路径，可用 `type -a codex claude` 定位。

直接指定 agent 时，命令将原始提示词交给该 agent，无需启动调度模型、API、数据库或 Redis。

```sh
make doctor
uv run --locked --env-file .env -m server.cli codex '只回复 CODEX_READY'
uv run --locked --env-file .env -m server.cli claude '只回复 CLAUDE_READY'
uv run --locked --env-file .env -m server.cli agy '只回复 AGY_READY'
```

**通过网关直连**时，运行 `make dev`。请求路径末尾使用 `agy`、`codex` 或 `claude`。服务端绑定目标、模型和推理强度，请求正文无法覆盖。成功时 `usage` 记录 0 次调度模型调用和 1 次工具调用，CLI 内部的模型用量由服务商单独记录。

```sh
curl -fsSN http://127.0.0.1:2027/api/runs/stream/agy \
  -H 'Content-Type: application/json' \
  -H "traceparent: 00-$(openssl rand -hex 16)-$(openssl rand -hex 8)-01" \
  -d '{"platform_input":{"query":"只回复 AGY_READY"},"business_input":{}}'
```

通过 `server.cli` 或网关调用时，直连示例为每次调用新建临时目录，通过 `isolated.session_mode` 让 Codex 进入 `read-only`，Claude 和 Antigravity 进入 `plan`。Antigravity 的 `isolated.args` 额外启用终端沙箱。Codex 技能的项目任务使用外层配置，未指定 `session_mode` 时保留 CLI 原生模式。CLI 仍会使用本机账号和服务商配置，任务可能发送到远程模型，请勿传入未授权的数据。

### 选择模型和推理强度

从项目根目录查询 CLI 的 [ACP 会话选项](https://agentclientprotocol.com/protocol/v1/session-config-options)。每次查询新建临时会话，读取当前账号的可用值，不发送提示词。查询时忽略 YAML 里已指定的模型和强度，模型下架后也能重新查询。

```sh
uv run --locked --env-file .env -m server.cli codex --list-models
uv run --locked --env-file .env -m server.cli claude --list-models
uv run --locked --env-file .env -m server.cli agy --list-models
```

结果中 `model.current` 是 CLI 当前模型。`model.options` 的键是模型 ID，值是显示名。推理强度会随模型变化，选定模型后用 `--model` 预览它的 `reasoning_effort.options`。以下 ID 仅为示例，请以实际返回为准。

```sh
uv run --locked --env-file .env -m server.cli agy --list-models --model gemini-4-carbon
```

将两组选项的**键**写入 `config.yaml` 对应的 `extensions.acp_agents.<名称>`。三个 CLI 都使用相同的字段。以下两行替换 `agy` 下的同名字段。

```yaml
      model: "gemini-4-carbon"
      reasoning_effort: "medium"
```

省略任一字段或填 `null` 会沿用 CLI 的对应默认值。`make doctor` 只检查本地配置，修改后需重启网关。每次执行时 Flume 先确认权限模式，再选择模型，按返回的新列表设置强度。选项不可用或之前的设置被重置时，Flume 会在发送任务前停止。Python 宿主可用 `await list_models(spec, model=...)` 查询，函数和 `ACPAgent` 都在 `acp_flume.acp`。

### 连接已有 PostgreSQL 和 Redis

在 `.env` 指定 `FLUME_DATABASE_URL` 与 `SLUICE_STREAM_BRIDGE_REDIS_URL`。确认数据库后按需执行 `make migrate`，再用 `make start` 启动 API。这个入口不启动容器，也不执行迁移。`make dev` 只会自动迁移与本地 Compose 配置匹配的数据库。

## 作为 Python 库使用

在仓库根目录执行 `make install`。下面的例子使用 LangChain 自带的离线模型，运行时无需 Docker。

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

在另一个 uv 项目里执行 `uv add /path/to/acp-flume` 即可安装。库的直接依赖只有 LangChain、LangGraph 及 Pydantic。模型 SDK 和网关由宿主按需安装。仓库自身通过 `server` 依赖组引入这些服务端组件。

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

服务端通过 `uv.lock` 安装 [vendor/](vendor/) 下的 `sluice-gateway` wheel，构建自 [Sluice 2c8d21a](https://github.com/heart-scalpel/sluice/commit/2c8d21aaa8ad76fa0a5dbd5d0b786752030642bc)，包含 Alembic 迁移、Redis Lua 脚本和 MIT 许可证。

其他宿主环境安装 `sluice-gateway` 后再导入适配器。以下函数把上面装配好的 agent 接到已有网关配置的 `default` 路由。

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
| `make verify-sluice` | 服务和适配器类型检查、默认配置、临时 PostgreSQL 与 Redis、SSE 回放、取消、连接释放 |
| `make verify-live` | 额外接通本地模型和有数据的洞察工作区，逐条核对引用，见[示例说明](examples/README.md) |
| `make verify-cluster` | 经过真实模型、网关与 ACP 子进程做全量痛点聚类，独立核对每条记录、落库结果和 SSE 回放 |

网关检查需要 Docker，使用与本机启动相同的 Sluice wheel。临时服务绑定回环地址并在退出时清理，不使用业务数据库。
