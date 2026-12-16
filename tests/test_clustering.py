"""Synthetic evidence only. integration/live_cluster.py checks every real row."""

import csv
import io
import json
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from examples.cluster_job import Job, embed, save
from examples.clustering import Collection, Evidence, Selection, Similarities, cluster, parse_export


def export(*ids: int, quote: str = "goes\noffline", label: str = "existing") -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(["记录编号", "痛点", "具体困难", "困难原句", "原文标题", "原文正文", "原文链接", "渠道"])
    for key in ids:
        writer.writerow(
            [key, label, f"连接失败 {key}", quote, "'- lost", "App goes\noffline", f"https://example.org/{key}", "应用"]
        )
    return buffer.getvalue().encode("utf-8-sig")


def selection(count: int) -> Selection:
    return Selection(count=count, collection=Collection(total=count + 10, pending=0, failed=0, syncing=False))


def test_sort_by_id_and_ignore_upstream_grouping() -> None:
    records = parse_export(export(3, 1, 2), 3)
    assert records == parse_export(export(2, 3, 1, label="other"), 3)
    assert records[0].id == 1 and records[0].quote == "goes\noffline"
    assert parse_export(export(7, quote="'- lost"), 1)[0].quote == "- lost"
    assert parse_export(export(), 0) == []


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (export(1, 2), 3),
        (export(1, 1), 2),
        (export(1, quote="invented"), 1),
        (export(1, quote=" "), 1),
        (export(0), 1),
        (export(1).replace(b"https://", b"file://"), 1),
        (export(1).replace("原文标题".encode(), "原文正文".encode()), 1),
        (export(1) + b"2,short\n", 2),
        (b"", 0),
    ],
)
def test_reject_changed_or_untraceable_evidence(data: bytes, expected: int) -> None:
    with pytest.raises(ValueError):
        parse_export(data, expected)


@pytest.mark.parametrize(
    "update",
    [{"pending": 1}, {"syncing": True}, {"failed": 1}, {"total": 0}, {"pending": "0"}],
)
def test_refuse_partial_results(update: dict[str, object]) -> None:
    value = selection(1).model_dump()
    value["collection"].update(update)
    with pytest.raises(ValidationError):
        Selection.model_validate(value)


@pytest.mark.parametrize(
    "scores",
    [[[1, 0]], [[0.9]], [[1, 0.9], [0.8, 1]], [[1, 1.1], [1.1, 1]], [[float("nan")]]],
)
def test_reject_malformed_similarity_matrices(scores: list[list[float]]) -> None:
    with pytest.raises(ValidationError):
        Similarities(model="test", scores=scores)


@pytest.fixture
def records() -> list[Evidence]:
    return parse_export(export(4, 3, 2, 1), 4)


@pytest.fixture
def matrix() -> Similarities:
    return Similarities(
        model="test",
        scores=[
            [1, 0.9, 0.7, 0.1],
            [0.9, 1, 0.8, 0.2],
            [0.7, 0.8, 1, 0.6],
            [0.1, 0.2, 0.6, 1],
        ],
    )


def test_complete_linkage_prevents_chaining_and_picks_a_medoid(records: list[Evidence], matrix: Similarities) -> None:
    groups = cluster(records, matrix, 0.6)
    assert [g.members for g in groups] == [records[:3], [records[3]]]
    assert groups[0].representative_id == 2 and groups[0].min_similarity == 0.7
    assert cluster(records, matrix, 0.9)[0].representative_id == 1
    assert all(len(g.members) == 1 for g in cluster(records, matrix, 0.91))
    with pytest.raises(ValueError):
        cluster(records[:-1], matrix, 0.5)


def test_report_is_private_complete_and_reusable(tmp_path: Path, records: list[Evidence], matrix: Similarities) -> None:
    job = Job(project_id=7, token=SecretStr("test-only-secret"), threshold=0.6)
    summary = save(job, selection(4), records, matrix, tmp_path)
    assert summary == save(job, selection(4), records, matrix, tmp_path)
    assert all(r.quote not in summary and r.summary not in summary for r in records)
    result = json.loads(summary)
    assert (result["eligible"], result["clusters"], result["singletons"]) == (4, 1, 1)
    folder = tmp_path / Path(result["report"]).parent.name
    assert list(tmp_path.iterdir()) == [folder]
    assert folder.stat().st_mode & 0o077 == 0
    for path in folder.iterdir():
        assert "test-only-secret" not in path.read_text() and path.stat().st_mode & 0o077 == 0
    details = json.loads((folder / "clusters.json").read_text())
    assert [r["id"] for r in details["clusters"][0]["members"]] == [1, 2, 3]
    assert details["singletons"][0]["id"] == 4


async def test_empty_selection_does_not_start_an_embedding_process() -> None:
    assert cluster([], await embed([]), 0.6) == []
