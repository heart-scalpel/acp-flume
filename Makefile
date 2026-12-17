.PHONY: help config install install-acp doctor dev demo start migrate stop verify typecheck lint build test

RUN = uv run --locked --env-file .env
API = $(RUN) uvicorn server.app:create_app --factory --host 127.0.0.1 --timeout-graceful-shutdown 15
COMPOSE = docker compose -f compose.yaml

help:
	@echo 'make config        生成缺少的 config.yaml 和 .env，保留已有内容'
	@echo 'make install       安装锁定的开发环境和本地 Sluice'
	@echo 'make install-acp   将 Codex 和 Claude 的可选适配器装入 .local/acp'
	@echo 'make doctor        校验配置，不连接外部服务'
	@echo 'make dev           启动本机 PostgreSQL、Redis，迁移并运行热重载 API'
	@echo 'make demo          向本机 default 路由发送一个问题，查看 SSE 原文'
	@echo 'make stop          停止本机数据库和缓存，保留数据卷'
	@echo 'make migrate       显式迁移配置指定的 PostgreSQL'
	@echo 'make start         连接已有服务启动 API，跳过迁移'
	@echo 'make verify        类型、格式、构建与单元测试'
	@echo 'make verify-sluice 网关集成测试，使用临时 PostgreSQL 和 Redis'
	@echo 'make verify-live   用本机模型和已授权的洞察项目核对证据'
	@echo 'make verify-cluster 通过 ACP 对本机项目的全部有效反馈聚类并核对报告'

config: config.yaml .env

config.yaml:
	cp config.example.yaml "$@"

.env:
	@set -e; umask 077; password=$$(openssl rand -hex 24); \
		sed "s/^FLUME_POSTGRES_PASSWORD=$$/FLUME_POSTGRES_PASSWORD=$$password/" .env.example > "$@"
	@echo '已创建 .env'

install:
	uv sync --locked

install-acp:
	@mkdir -p .local/acp
	npm install --prefix .local/acp --ignore-scripts --omit=optional --no-audit --no-fund --save-exact \
		@agentclientprotocol/codex-acp@2.16.1 @agentclientprotocol/claude-agent-acp@0.118.1

doctor: config
	$(RUN) python -m server.check

dev: config
	$(RUN) python -m server.check --local
	$(COMPOSE) up -d --wait --wait-timeout 60
	$(RUN) sluice-migrate upgrade
	$(API) --reload --reload-dir server --reload-dir src --reload-dir examples

demo: config
	@echo '{"platform_input":{"query":"用一句话介绍自己。"},"business_input":{}}' | \
		$(RUN) sh -c 'curl -fsSN --noproxy "*" -H "Content-Type: application/json" \
		-H "traceparent: 00-$$(openssl rand -hex 16)-$$(openssl rand -hex 8)-01" \
		--data-binary @- "http://127.0.0.1:$$UVICORN_PORT/api/runs/stream/default"'

stop:
	$(COMPOSE) down

migrate: config
	$(RUN) sluice-migrate upgrade

start: doctor
	$(API)

verify: typecheck lint build test

typecheck:
	uv run --locked mypy $(filter-out src/acp_flume/sluice.py,$(wildcard src/acp_flume/*.py)) tests examples

lint:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

build:
	uv build --no-sources

test:
	uv run --locked pytest

.PHONY: verify-sluice
verify-sluice:
	uv run --locked python -m mypy --follow-untyped-imports src/acp_flume/sluice.py server integration
	uv run --locked integration/run-sluice

.PHONY: verify-live
verify-live:
	uv run --locked integration/run-sluice integration/live_insights.py

.PHONY: verify-cluster
verify-cluster:
	uv run --locked integration/run-sluice integration/live_cluster.py -s
