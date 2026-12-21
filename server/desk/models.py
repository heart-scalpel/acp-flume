"""The local HTTP, SQLite and generated TypeScript contracts."""

from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from acp_flume.acp import ACPAgent, AgentName, Selection

DEFAULT_PORT = 2028
MAX_REFERENCE_BYTES = 900_000
# The Web parses this section of a synthesis. Keep it aligned with web/src/points.ts.
POINTS_HEADING = "结论要点"
MAX_POINTS = 5
READY: dict[str, str | int] = {"service": "acp-flume", "version": 1}

type Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")]
type ProjectId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
type Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"\S")]
type Target = Literal["new"] | Id
type Destination = Literal["inline", "web"] | Target
type Status = Literal["running", "completed", "cancelled", "failed"]


def session_url(port: int, session_id: str) -> str:
    return f"http://127.0.0.1:{port}/#{session_id}"


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


type Strength = Literal["fast", "balanced", "deep"]
type ModelLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class ModelState(Contract):
    """Only values reported by ACP. Native defaults may not expose both selectors."""

    model: Selection | None
    model_name: ModelLabel | None
    reasoning_effort: Selection | None
    level: Strength | None


class Preset(ModelState):
    level: Strength
    model: Selection
    model_name: ModelLabel
    reasoning_effort: Selection


class HarnessCatalog(Contract):
    id: Id
    native: ModelState
    choices: list[Preset] = Field(max_length=3)
    locked: str | None


class SetLevel(Contract):
    catalog_id: Id | None
    previous: Strength | None
    level: Strength | None


class Agent(Contract):
    name: AgentName
    mode: str | None
    model: str | None
    isolated_mode: str | None = None
    preset: Preset | None = None

    @classmethod
    def from_spec(cls, name: str, spec: ACPAgent) -> Self:
        return cls(
            name=name, mode=spec.session_mode, model=spec.model, isolated_mode=spec.without_project().session_mode
        )


class Thread(Contract):
    id: Id
    title: Title


class Threads(Contract):
    items: list[Thread]
    cursor: str | None


class ProjectTask(Contract):
    """A reference to a local launch. The host alone holds its working directory."""

    id: Id
    thread: Id
    project: ProjectId


class Prompt(Contract):
    id: Id
    question: str = Field(min_length=1, max_length=8000, pattern=r"\S", repr=False)
    context: str = Field(default="", max_length=8000, repr=False)
    source_thread: Id | None = None
    project: ProjectId | None = None

    def project_task(self) -> ProjectTask | None:
        if self.project and self.source_thread:
            return ProjectTask(id=self.id, thread=self.source_thread, project=self.project)
        return None

    def check_project(self, previous: str | None) -> None:
        if self.project and previous and previous != self.project:
            raise Problem(409, "project_mismatch", "当前目录与原项目不同。请切回原目录或新开会话。")

    def interruption(self, fallback: str) -> str:
        if self.project:
            return "项目任务中断，可能已有改动。请先核对项目和原任务，避免重复执行。"
        return fallback

    @model_validator(mode="after")
    def valid_text(self) -> Self:
        if self.project and not self.source_thread:
            raise ValueError("A project task requires an originating Codex thread")
        if "\x00" in self.question + self.context or len(self.question) + len(self.context) > 15_000:
            raise ValueError("Invalid task or context")
        return self


class Ask(Prompt):
    agent: AgentName
    session_id: Id | None = None
    title: Title | None = None
    target: Destination | None = None

    @model_validator(mode="after")
    def valid_input(self) -> Self:
        if self.title and self.session_id:
            raise ValueError("Only new sessions accept a title")
        if self.target == "inline" and not self.source_thread:
            raise ValueError("An inline reply requires the originating Codex thread")
        return self


class Return(Contract):
    id: Id
    target: Target


class Delivery(Return):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    status: Literal["sending", "queued", "sent", "failed", "unknown"]
    thread: Thread | None = None
    error: str | None = None


class Exchange(Contract):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    session_id: Id
    request: Ask
    preset: Preset | None = None
    actual: ModelState | None = None
    destination: Destination
    created_at: int
    status: Status
    answer: str = Field(default="", max_length=128_000, repr=False)
    error: str | None = None
    received: bool = False
    deliveries: list[Delivery] = Field(default_factory=list)


class Summary(Contract):
    id: Id
    title: Title
    agent: AgentName
    origin: Id | None
    updated_at: int
    count: int
    status: Status


class Session(Contract):
    info: Summary
    turns: list[Exchange]


class Failure(Contract):
    code: str
    message: str


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.failure = Failure(code=code, message=message)


def uid() -> str:
    return str(uuid4())


def topic_url(port: int, key: str) -> str:
    return f"http://127.0.0.1:{port}/#topic/{key}"


class OpenTopic(Prompt):
    members: Annotated[list[AgentName], Field(min_length=2, max_length=6)]
    title: Title | None = None
    hosted: bool = False

    @model_validator(mode="after")
    def distinct_members(self) -> Self:
        if len(set(self.members)) != len(self.members) or {"all", "codex", "none", "reviewers"}.intersection(
            self.members
        ):
            raise ValueError("Choose different ACP reviewers. Codex owns the synthesis.")
        return self


class Note(Prompt):
    to: AgentName
    epoch: int = Field(ge=1)
    change: bool = False
    hosted: bool = False

    @model_validator(mode="after")
    def valid_invitation(self) -> Self:
        if self.hosted and self.to != "all":
            raise ValueError("Only a new round can request a new host plan")
        return self


class HostCommand(Contract):
    id: Id
    epoch: int = Field(ge=1)
    source_thread: Id | None = None
    action: Literal["start", "pause", "resume"]


class Record(Contract):
    model_config = ConfigDict(frozen=False, validate_assignment=True, json_schema_serialization_defaults_required=True)


type SyncState = Literal["pending", "injecting", "injected", "attached", "failed", "unknown", "skipped"]
type DispatchState = Literal[
    "collecting", "pending", "sending", "queued", "running", "completed", "failed", "unknown", "superseded", "empty"
]


class Bundle(Contract):
    """IDs of the public records attached to one queued prompt, and the digest of that prompt."""

    questions: list[Id]
    replies: list[Id]
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class Dispatch(Record):
    id: Id = Field(default_factory=uid)
    status: DispatchState = "pending"
    receipt: str | None = None
    turn_id: str | None = None
    error: str | None = None
    bundle: Bundle | None = None


class Reply(Record):
    id: Id = Field(default_factory=uid)
    agent: AgentName
    preset: Preset | None = None
    actual: ModelState | None = None
    status: Literal["waiting", "running", "completed", "failed", "cancelled"] = "waiting"
    sync: SyncState = "pending"
    text: str = Field(default="", max_length=128_000, repr=False)
    error: str | None = None
    updated_at: int


class Reading(Contract):
    """References into the public log, never another copy of participants' messages."""

    included: list[str]
    omitted: list[str]
    scope: Id
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    characters: int = Field(ge=1)
    prepared_at: int


class Post(Record):
    request: Note
    created_at: int
    replies: list[Reply]
    dispatch: Dispatch | None = None
    notice: SyncState = "skipped"
    reading: Reading | None = None
    stage: int = Field(default=0, ge=0, le=2)


class Hosting(Record):
    paused: bool = False
    commands: list[HostCommand] = Field(default_factory=list)


class Round(Record):
    posts: list[Post]
    brief: SyncState = "pending"
    summary: Dispatch = Field(default_factory=lambda: Dispatch(status="collecting"))
    host: Hosting | None = None


class ChatTurn(Contract):
    id: str
    client_id: str | None
    question: str = Field(repr=False)
    answer: str = Field(repr=False)
    status: Literal["running", "completed", "failed", "interrupted"]
    created_at: int
    completed_at: int | None


class TopicInfo(Record):
    id: Id
    title: Title
    members: list[AgentName]
    origin: Id | None
    thread: Thread | None = None
    binding: Literal["pending", "creating", "ready", "failed", "unknown"] = "pending"
    state: DispatchState = "collecting"
    preparation: Literal["paused", "ready"] | None = None
    updated_at: int
    error: str | None = None


class Topic(Record):
    info: TopicInfo
    rounds: list[Round]
    dialogue: list[ChatTurn] = Field(default_factory=list)
    sync_error: str | None = None
    waiting: str | None = None


class HistoryRef(Contract):
    kind: Literal["session", "topic"]
    id: Id


class SetArchive(Contract):
    items: list[HistoryRef] = Field(min_length=1)
    archived: bool


class Workspace(Contract):
    agents: list[Agent]
    sessions: list[Summary]
    topics: list[TopicInfo]
