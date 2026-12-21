"""Generate the web contract directly from the persisted and wire models."""

import json
from pathlib import Path

from .models import (
    Agent,
    Ask,
    Contract,
    Exchange,
    Failure,
    HarnessCatalog,
    HostCommand,
    Note,
    OpenTopic,
    Return,
    Session,
    SetArchive,
    SetLevel,
    Threads,
    Topic,
    Workspace,
)


class Api(Contract):
    workspace: Workspace
    archive: SetArchive
    agent: Agent
    catalog: HarnessCatalog
    level: SetLevel
    session: Session
    exchange: Exchange
    ask: Ask
    transfer: Return
    threads: Threads
    failure: Failure
    topic: Topic
    open_topic: OpenTopic
    note: Note
    host: HostCommand


if __name__ == "__main__":
    schema = Api.model_json_schema(mode="serialization")
    (Path(__file__).resolve().parents[2] / "web/src/contract.json").write_text(json.dumps(schema, ensure_ascii=False))
