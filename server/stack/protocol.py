"""Bounded requests across the container boundary. Never forward arbitrary CLI or App Server calls."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from acp_flume.acp import MAX_PROMPT_CHARS, AgentName
from server.desk.models import (
    MAX_REFERENCE_BYTES,
    ChatTurn,
    Contract,
    Delivery,
    Exchange,
    Failure,
    HarnessCatalog,
    Id,
    ModelState,
    Preset,
    ProjectTask,
    Thread,
    Threads,
    Title,
    uid,
)
from server.desk.ports import Progress

LIMIT = 8 * 1024 * 1024
type Service = Literal["desk", "gateway"]
type Token = Annotated[str, StringConstraints(min_length=1, max_length=2048)]
type Question = Annotated[str, StringConstraints(min_length=1, max_length=16_000, pattern=r"\S")]


class Hello(Contract):
    version: Literal[2]
    service: Service
    config: str = Field(pattern=r"^[0-9a-f]{64}$")


class InspectModels(Contract):
    op: Literal["inspect_models"] = "inspect_models"
    agent: AgentName


class Review(Contract):
    task: ProjectTask | None = None
    preset: Preset | None = None
    op: Literal["review"] = "review"
    agent: AgentName
    session: Id
    question: Question
    cold: Question


class Discuss(Contract):
    task: ProjectTask | None = None
    preset: Preset | None = None
    op: Literal["discuss"] = "discuss"
    agent: AgentName
    text: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS, pattern=r"\S", repr=False)


class Direct(Contract):
    op: Literal["direct"] = "direct"
    agent: AgentName
    question: Question


class Search(Contract):
    op: Literal["search"] = "search"
    query: str = Field(max_length=100)
    cursor: Token | None


class Deliver(Contract):
    op: Literal["deliver"] = "deliver"
    exchange: Exchange
    delivery: Delivery
    origin: Id | None


class Session(Contract):
    channel: Id


class Open(Session):
    op: Literal["open"] = "open"


class Close(Session):
    op: Literal["close"] = "close"


class Create(Session):
    task: ProjectTask | None = None
    op: Literal["create"] = "create"
    title: Title
    origin: Id | None


class Bound(Session):
    thread: Id


class Rename(Bound):
    op: Literal["rename"] = "rename"
    title: Title


class Resume(Bound):
    op: Literal["resume"] = "resume"


class Inject(Bound):
    op: Literal["inject"] = "inject"
    text: str = Field(min_length=1, max_length=900_000, repr=False)


class Queue(Bound):
    op: Literal["queue"] = "queue"


class Enqueue(Bound):
    task: ProjectTask | None = None
    op: Literal["enqueue"] = "enqueue"
    key: Id
    text: str = Field(min_length=1, max_length=32_000, repr=False)
    references: str = Field(default="", max_length=MAX_REFERENCE_BYTES, repr=False)

    @field_validator("references")
    @classmethod
    def bounded_references(cls, value: str) -> str:
        if len(value.encode()) > MAX_REFERENCE_BYTES:
            raise ValueError("References exceed the queue payload limit")
        return value


class Start(Bound):
    op: Literal["start"] = "start"
    receipt: Token


class Delete(Bound):
    op: Literal["delete"] = "delete"
    receipt: Token


class Interrupt(Bound):
    op: Literal["interrupt"] = "interrupt"
    turn: Token


class History(Bound):
    op: Literal["history"] = "history"
    after: Token | None


class Cancel(Contract):
    op: Literal["cancel"] = "cancel"


type Operation = (
    InspectModels
    | Review
    | Discuss
    | Direct
    | Search
    | Deliver
    | Open
    | Close
    | Create
    | Rename
    | Resume
    | Inject
    | Queue
    | Enqueue
    | Start
    | Delete
    | Interrupt
    | History
    | Cancel
)


class Call(Contract):
    id: Id = Field(default_factory=uid)
    action: Operation = Field(discriminator="op")


type Output = HarnessCatalog | Thread | Threads | list[ChatTurn] | dict[str, str] | str | bool | None


class Done(Contract):
    kind: Literal["done"] = "done"
    value: Output


class Chunk(Contract):
    kind: Literal["chunk"] = "chunk"
    text: str = Field(max_length=128_000)


class Configured(Contract):
    kind: Literal["configured"] = "configured"
    actual: ModelState


class Recorded(Contract):
    kind: Literal["recorded"] = "recorded"
    thread: Thread
    status: Progress


class Error(Contract):
    kind: Literal["error"] = "error"
    status: int = Field(ge=400, le=599)
    failure: Failure


class Reply(Contract):
    id: Id
    body: Done | Chunk | Configured | Recorded | Error = Field(discriminator="kind")


def encode(message: Contract) -> bytes:
    line = message.model_dump_json().encode()
    if len(line) >= LIMIT:
        raise ValueError("Message exceeds bridge limit")
    return line + b"\n"
