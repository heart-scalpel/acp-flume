"""Cluster every eligible feedback record from a consumer-insights CSV export."""

import csv
import heapq
import io
from itertools import combinations
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, PositiveInt, StringConstraints, model_validator

from .workspace import Workspace

# The example keeps a pairwise matrix in memory. Refuse oversized projects before exporting.
MAX_RECORDS = 1000
type Text = Annotated[str, StringConstraints(pattern=r"\S", max_length=16_000)]
type Score = Annotated[float, Field(ge=-1, le=1)]


class _Schema(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False, frozen=True, hide_input_in_errors=True)


class Collection(_Schema):
    total: int = Field(ge=0)
    pending: int = Field(ge=0)
    failed: int = Field(ge=0)
    syncing: bool


class Selection(_Schema):
    count: int = Field(ge=0, le=MAX_RECORDS)
    collection: Collection

    @model_validator(mode="after")
    def ready(self) -> "Selection":
        state = self.collection
        if state.syncing or state.pending or state.failed or self.count > state.total:
            raise ValueError("Project is incomplete or still changing")
        return self


class Evidence(_Schema):
    id: PositiveInt
    summary: Text
    quote: Text
    channel: Text
    url: HttpUrl


def _plain(value: str) -> str:
    # Undo only the formula guard applied by consumer-insights.csv_lines.
    if value.startswith("'") and value[1:].lstrip().startswith(tuple("=+-@＝＋－＠")):
        return value[1:]
    return value


def parse_export(content: bytes, expected: int) -> list[Evidence]:
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    columns = {"记录编号", "具体困难", "困难原句", "原文标题", "原文正文", "原文链接", "渠道"}
    header = reader.fieldnames or []
    if not columns.issubset(header) or len(header) != len(set(header)):
        raise ValueError("Missing or duplicate export columns")
    records: dict[int, Evidence] = {}
    for row in reader:
        if len(row) != len(header) or None in row.values():
            raise ValueError("Malformed export row")
        key = row["记录编号"]
        if not (key.isascii() and key.isdigit()) or int(key) in records:
            raise ValueError("Missing, invalid or duplicate feedback ID")
        item = Evidence(
            id=int(key),
            summary=_plain(row["具体困难"]),
            quote=_plain(row["困难原句"]),
            channel=_plain(row["渠道"]),
            url=HttpUrl(row["原文链接"]),
        )
        if item.quote not in _plain(row["原文标题"]) and item.quote not in _plain(row["原文正文"]):
            raise ValueError(f"Unverified evidence for record {item.id}")
        records[item.id] = item
    if len(records) != expected:
        raise ValueError("Export count differs from the issue selection")
    return sorted(records.values(), key=lambda item: item.id)


async def fetch(workspace: Workspace) -> tuple[Selection, list[Evidence]]:
    path = f"/api/projects/{workspace.project_id}/issues"
    async with workspace.client() as client:
        status = (await client.get(path)).raise_for_status()
        selection = Selection.model_validate_json(status.content)
        export = (await client.get(f"{path}.csv")).raise_for_status()
    return selection, parse_export(export.content, selection.count)


class Similarities(_Schema):
    model: Text
    scores: list[list[Score]]

    @model_validator(mode="after")
    def check_matrix(self) -> "Similarities":
        scores = self.scores
        if any(len(row) != len(scores) or row[i] != 1 for i, row in enumerate(scores)):
            raise ValueError("Expected a square matrix with unit diagonal")
        if any(scores[i][j] != scores[j][i] for i, j in combinations(range(len(scores)), 2)):
            raise ValueError("Expected symmetric cosine scores")
        return self


class Group(_Schema):
    representative_id: PositiveInt
    min_similarity: Score
    members: list[Evidence]


def cluster(records: list[Evidence], matrix: Similarities, threshold: float) -> list[Group]:
    """Complete linkage. A new group must pass the threshold for every cross-pair."""
    scores = matrix.scores
    if len(scores) != len(records) or not 0 < threshold <= 1:
        raise ValueError("Invalid matrix size or similarity threshold")
    active = {i: [i] for i in range(len(records))}
    queue = [(-scores[i][j], i, j) for i, j in combinations(active, 2) if scores[i][j] >= threshold]
    heapq.heapify(queue)
    next_id = len(records)
    while queue:
        _, a, b = heapq.heappop(queue)
        if a not in active or b not in active:
            continue
        merged = sorted(active.pop(a) + active.pop(b))
        for other, members in active.items():
            score = min(scores[i][j] for i in merged for j in members)
            if score >= threshold:
                heapq.heappush(queue, (-score, other, next_id))
        active[next_id] = merged
        next_id += 1

    groups = []
    for indices in sorted(active.values(), key=lambda group: (-len(group), group[0])):
        center = max(indices, key=lambda i: sum(scores[i][j] for j in indices))
        groups.append(
            Group(
                representative_id=records[center].id,
                min_similarity=min(scores[i][j] for i in indices for j in indices),
                members=[records[i] for i in indices],
            )
        )
    return groups
