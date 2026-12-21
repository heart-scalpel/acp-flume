"""Single-writer local journal. Only final ACP answers enter the durable history."""

import fcntl
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from .models import Ask, Exchange, Preset, Problem, Session, SetArchive, Summary, Topic, TopicInfo

_SUMMARY = """
    SELECT s.id, s.title, s.agent, s.origin, t.updated_at,
           (SELECT COUNT(*) FROM turns WHERE session_id = s.id) AS count,
           json_extract(t.payload, '$.status') AS status
      FROM sessions s JOIN turns t ON t.rowid = (
        SELECT MAX(rowid) FROM turns WHERE session_id = s.id
      )
"""


def now() -> int:
    return time.time_ns() // 1_000_000


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.touch(mode=0o600, exist_ok=True)
        self._file = path.with_suffix(path.suffix + ".lock").open("ab")
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._file.close()
            raise RuntimeError("This Flume workspace is already open") from exc
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS archived_chats (
                kind TEXT NOT NULL CHECK(kind IN ('session', 'topic')), id TEXT NOT NULL, PRIMARY KEY(kind, id)
            );
            CREATE TABLE IF NOT EXISTS harness_defaults (
                agent TEXT PRIMARY KEY, preset TEXT NOT NULL CHECK(json_valid(preset))
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, agent TEXT NOT NULL, origin TEXT
            );
            CREATE TABLE IF NOT EXISTS turns (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                updated_at INTEGER NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload))
            );
            CREATE INDEX IF NOT EXISTS session_turns ON turns(session_id);
            CREATE TABLE IF NOT EXISTS topics (
                id TEXT PRIMARY KEY, payload TEXT NOT NULL CHECK(json_valid(payload))
            );
            CREATE UNIQUE INDEX IF NOT EXISTS topic_binding ON topics(json_extract(payload, '$.info.thread.id'));
        """)
        self._recover()

    def _recover(self) -> None:
        rows = self.db.execute("""
            SELECT payload FROM turns WHERE json_extract(payload, '$.status') = 'running'
            OR EXISTS(SELECT 1 FROM json_each(payload, '$.deliveries')
                      WHERE json_extract(value, '$.status') = 'sending')
        """).fetchall()
        for row in rows:
            turn = Exchange.model_validate_json(row["payload"])
            if turn.status == "running":
                detail = turn.request.interruption("服务中断，请重新发送。")
                self.save(turn.model_copy(update={"status": "failed", "error": detail}))
            else:
                deliveries = [
                    item.model_copy(update={"status": "unknown", "error": "服务中断，请先核对目标聊天。"})
                    if item.status == "sending"
                    else item
                    for item in turn.deliveries
                ]
                self.save(turn.model_copy(update={"deliveries": deliveries}))

    def close(self) -> None:
        self.db.close()
        self._file.close()

    def preset(self, agent: str) -> Preset | None:
        row = self.db.execute("SELECT preset FROM harness_defaults WHERE agent = ?", (agent,)).fetchone()
        return Preset.model_validate_json(row["preset"]) if row else None

    def set_preset(self, agent: str, preset: Preset | None) -> None:
        with self.db:
            if preset is None:
                self.db.execute("DELETE FROM harness_defaults WHERE agent = ?", (agent,))
            else:
                self.db.execute(
                    "INSERT INTO harness_defaults VALUES (?, ?) "
                    "ON CONFLICT(agent) DO UPDATE SET preset=excluded.preset",
                    (agent, preset.model_dump_json()),
                )

    def set_archive(self, request: SetArchive) -> None:
        # Only change visibility. Topic snapshots and running turns can be saved independently.
        with self.db:
            for item in request.items:
                lookup = (
                    "SELECT 1 FROM sessions WHERE id=?" if item.kind == "session" else "SELECT 1 FROM topics WHERE id=?"
                )
                if not self.db.execute(lookup, (item.id,)).fetchone():
                    raise Problem(404, "chat_missing", "部分会话不存在，请刷新后重试。")
                self.db.execute(
                    "INSERT INTO archived_chats VALUES (?, ?) ON CONFLICT DO NOTHING"
                    if request.archived
                    else "DELETE FROM archived_chats WHERE kind=? AND id=?",
                    (item.kind, item.id),
                )

    def topics(self, thread: str | None = None, *, archived: bool | None = None) -> list[TopicInfo]:
        query = "SELECT json_extract(payload, '$.info') AS info FROM topics"
        params: tuple[str | bool, ...] = ()
        if thread:
            query += " WHERE json_extract(payload,'$.info.origin')=? OR json_extract(payload,'$.info.thread.id')=?"
            params = (thread, thread)
        elif archived is not None:
            query += " WHERE EXISTS (SELECT 1 FROM archived_chats WHERE kind='topic' AND id=topics.id) = ?"
            params = (archived,)
        rows = self.db.execute(query + " ORDER BY json_extract(payload,'$.info.updated_at') DESC, rowid DESC", params)
        return [TopicInfo.model_validate_json(row["info"]) for row in rows]

    def topic(self, key: str) -> Topic | None:
        row = self.db.execute("SELECT payload FROM topics WHERE id = ?", (key,)).fetchone()
        return Topic.model_validate_json(row["payload"]) if row else None

    def save_topic(self, topic: Topic) -> None:
        topic.info.updated_at = now()
        current = topic.rounds[-1]
        topic.info.state = current.summary.status
        topic.info.preparation = None
        if current.summary.status == "collecting":
            if current.host and current.host.paused:
                topic.info.preparation = "paused"
            elif all(r.status not in ("waiting", "running") for p in current.posts for r in p.replies):
                topic.info.preparation = "ready"
        with self.db:
            self.db.execute(
                "INSERT INTO topics VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                (topic.info.id, topic.model_dump_json()),
            )

    def summaries(self, thread: str | None = None, *, archived: bool | None = None) -> list[Summary]:
        query = _SUMMARY
        params: tuple[str | bool, ...] = ()
        if thread:
            query += """
                WHERE s.origin = ? OR EXISTS (
                    SELECT 1 FROM turns u, json_each(u.payload, '$.deliveries') d
                     WHERE u.session_id = s.id
                       AND json_extract(d.value, '$.thread.id') = ?
                       AND json_extract(d.value, '$.status') IN ('sent','queued')
                )
            """
            params = (thread, thread)
        elif archived is not None:
            query += " WHERE EXISTS (SELECT 1 FROM archived_chats WHERE kind='session' AND id=s.id) = ?"
            params = (archived,)
        return [
            Summary.model_validate(dict(r))
            for r in self.db.execute(query + " ORDER BY t.updated_at DESC, t.rowid DESC", params)
        ]

    def info(self, session_id: str) -> Summary:
        row = self.db.execute(_SUMMARY + " WHERE s.id = ?", (session_id,)).fetchone()
        if row is None:
            raise Problem(404, "session_missing", "会话不存在，请重新选择。")
        return Summary.model_validate(dict(row))

    def session(self, session_id: str) -> Session:
        info = self.info(session_id)
        rows = self.db.execute("SELECT payload FROM turns WHERE session_id = ? ORDER BY rowid", (session_id,))
        return Session(info=info, turns=[Exchange.model_validate_json(r["payload"]) for r in rows])

    def recent(self, session_id: str) -> list[Exchange]:
        rows = self.db.execute(
            """SELECT payload FROM turns WHERE session_id = ? AND json_extract(payload, '$.status') = 'completed'
               ORDER BY rowid DESC LIMIT 8""",
            (session_id,),
        )
        return [Exchange.model_validate_json(row["payload"]) for row in rows]

    def find(self, request_id: str) -> Exchange | None:
        row = self.db.execute("SELECT payload FROM turns WHERE id = ?", (request_id,)).fetchone()
        return Exchange.model_validate_json(row["payload"]) if row else None

    def get(self, request_id: str) -> Exchange:
        if turn := self.find(request_id):
            return turn
        raise Problem(404, "turn_missing", "没有找到这一轮对话。")

    def start(self, ask: Ask) -> Exchange:
        session_id = ask.session_id or str(uuid4())
        origin = ask.source_thread
        if ask.session_id:
            info = self.info(session_id)
            if info.agent != ask.agent:
                raise Problem(409, "agent_mismatch", "请在新会话中切换助手。")
            if ask.source_thread and not any(s.id == session_id for s in self.summaries(ask.source_thread)):
                raise Problem(403, "wrong_thread", "此聊天尚未关联该 ACP 会话。")
            if info.status == "running":
                raise Problem(409, "busy", "会话正在回复，请等这一轮结束。")
            if ask.project:
                prior = self.db.execute(
                    """SELECT json_extract(payload, '$.request.project') AS project
                       FROM turns WHERE session_id = ? AND json_extract(payload, '$.request.project') IS NOT NULL
                       LIMIT 1""",
                    (session_id,),
                ).fetchone()
                if prior:
                    ask.check_project(prior["project"])
            origin = info.origin
        destination = ask.target or ("inline" if ask.source_thread else origin or "web")
        turn = Exchange(
            session_id=session_id,
            request=ask,
            destination=destination,
            created_at=now(),
            status="running",
            preset=self.preset(ask.agent),
        )
        with self.db:
            if not ask.session_id:
                title = ask.title or " ".join(ask.question.split())[:48]
                self.db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (session_id, title, ask.agent, origin))
            self.db.execute(
                "INSERT INTO turns VALUES (?, ?, ?, ?)", (ask.id, session_id, turn.created_at, turn.model_dump_json())
            )
        return turn

    def save(self, turn: Exchange) -> None:
        with self.db:
            self.db.execute(
                "UPDATE turns SET updated_at = ?, payload = ? WHERE id = ?",
                (now(), turn.model_dump_json(), turn.request.id),
            )
