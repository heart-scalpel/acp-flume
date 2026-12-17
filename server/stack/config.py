"""Export only public route metadata. Keep commands, credentials and paths on the host."""

import hashlib
import json
import os
from typing import Annotated

from pydantic import Field
from sluice import load_app_config
from sluice.core.config import get_settings

from acp_flume.acp import AgentName
from server.config import Options
from server.desk.models import Agent, Contract

from .protocol import Hello, Service

type Port = Annotated[int, Field(ge=1024, le=65535)]


class Route(Contract):
    agent: Agent
    route: AgentName
    timeout: float = Field(gt=0, allow_inf_nan=False)
    concurrency: int = Field(ge=1)


class PublicConfig(Contract):
    port: Port
    default: AgentName
    routes: list[Route] = Field(min_length=1)

    def hello(self, service: Service) -> Hello:
        digest = hashlib.sha256(self.model_dump_json().encode()).hexdigest()
        return Hello(version=1, config=digest, service=service)

    def sluice(self) -> str:
        agents = [
            dict(name=r.agent.name, route=r.route, timeout_seconds=r.timeout, max_concurrency=r.concurrency)
            for r in self.routes
        ]
        return json.dumps(
            {
                "config_version": 1,
                "default_agent": self.default,
                "agents": agents,
                "database": {"postgres_url": "$FLUME_DATABASE_URL"},
                "deployment": {"mode": "single_instance"},
                "logging": {"level": "INFO"},
            }
        )

    @classmethod
    def read(cls) -> "PublicConfig":
        return cls.model_validate_json(os.environ["FLUME_STACK_SPEC"])


def local_config(port: int) -> tuple[Options, PublicConfig]:
    settings = get_settings()
    config = load_app_config(settings.app_config_path)
    opts = Options.parse(config, settings)
    if opts.model is not None or not settings.is_development or settings.platform_auth_mode != "disabled":
        raise ValueError("Docker 工作台使用本机开发模式及 ACP 直连配置，参见 examples/cli.yaml。")
    routes = []
    for item in config.agents:
        if item.enabled:
            spec = opts.acp_agents[item.name]
            routes.append(
                Route(
                    agent=Agent(name=item.name, mode=spec.session_mode, model=spec.model),
                    route=item.effective_route,
                    timeout=item.timeout_seconds or config.runtime.default_timeout_seconds,
                    concurrency=item.max_concurrency or 1,
                )
            )
    enabled = {r.agent.name: opts.acp_agents[r.agent.name] for r in routes}
    if config.default_agent not in enabled:
        raise ValueError("请将 default_agent 指向启用的 ACP 助手。")
    public = PublicConfig(port=port, default=config.default_agent, routes=routes)
    return opts.model_copy(update={"acp_agents": enabled}), public
