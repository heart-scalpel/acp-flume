"""One ACP session, one complete clustering job. Prompts cannot select a project or program."""

import argparse
import asyncio
import os
from collections.abc import Sequence
from typing import Never
from uuid import uuid4

from acp import (
    PROTOCOL_VERSION,
    Agent,
    Client,
    InitializeResponse,
    NewSessionResponse,
    PromptResponse,
    RequestError,
    run_agent,
    update_agent_message_text,
)
from acp.schema import TextContentBlock
from pydantic import SecretStr

from .cluster_job import Job, run


class ClusterAgent(Agent):
    def __init__(self, job: Job) -> None:
        self.job = job
        self.session: str | None = None
        self.task: asyncio.Task[str] | None = None

    def on_connect(self, conn: Client) -> None:
        self.client = conn

    async def initialize(self, protocol_version: int, *args: object, **kwargs: object) -> InitializeResponse:
        return InitializeResponse(protocol_version=PROTOCOL_VERSION)

    async def new_session(self, cwd: str, *args: object, **kwargs: object) -> NewSessionResponse:
        if self.session is not None:
            raise RequestError.invalid_request()
        self.session = uuid4().hex
        return NewSessionResponse(session_id=self.session)

    async def prompt(self, session_id: str, prompt: Sequence[object], **kwargs: object) -> PromptResponse:
        if session_id != self.session or self.task is not None:
            raise RequestError.invalid_request()
        if len(prompt) != 1 or not isinstance(prompt[0], TextContentBlock) or not prompt[0].text.strip():
            raise RequestError.invalid_params()
        self.task = asyncio.create_task(run(self.job))
        try:
            answer = await self.task
        except asyncio.CancelledError:
            return PromptResponse(stop_reason="cancelled")
        except Exception as exc:
            raise RequestError.internal_error({"kind": type(exc).__name__}) from None
        await self.client.session_update(session_id=session_id, update=update_agent_message_text(answer))
        return PromptResponse(stop_reason="end_turn")

    async def cancel(self, session_id: str, **kwargs: object) -> None:
        if self.task and self.session == session_id:
            self.task.cancel()

    async def _unsupported(self, *args: object, **kwargs: object) -> Never:
        raise RequestError.method_not_found("Unsupported ACP agent capability")

    load_session = list_sessions = set_session_mode = set_config_option = _unsupported
    authenticate = fork_session = resume_session = close_session = ext_method = ext_notification = _unsupported


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--threshold", type=float, default=0.64)
    args = parser.parse_args()
    job = Job(
        project_id=args.project,
        port=args.port,
        threshold=args.threshold,
        token=SecretStr(os.environ["INSIGHTS_TOKEN"]),
    )
    asyncio.run(run_agent(ClusterAgent(job), stdio_buffer_limit_bytes=1_048_576))
