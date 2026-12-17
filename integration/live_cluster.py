"""Run local Qwen → Sluice/Flume → ACP → MiniLM and audit the result against the export."""

import asyncio
import csv
import io
import json
import os
import re
from pathlib import Path

import pytest
from pydantic import SecretStr
from sluice.core.config import Settings

from examples.workspace import Workspace
from integration.conftest import gateway_client
from server.app import create_app


async def test_live_clustering(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = Workspace(
        project_id=int(os.environ["INSIGHTS_PROJECT"]),
        port=int(os.getenv("INSIGHTS_PORT", "8789")),
        token=SecretStr(os.environ["INSIGHTS_TOKEN"]),
    )
    monkeypatch.setenv("INSIGHTS_PORT", str(workspace.port))
    monkeypatch.setenv("FLUME_DATABASE_URL", os.environ["FLUME_TEST_DATABASE"])
    app = create_app(settings.model_copy(update={"app_config_path": "examples/cluster.yaml"}))
    body = {
        "platform_input": {"query": "请调用 cluster 对当前项目全部有效痛点做一次聚类，返回统计和报告位置。"},
        "business_input": {},
    }
    async with gateway_client(app) as client:
        stream = await client.post("/api/runs/stream/acp", json=body)
        assert stream.status_code == 200
        if workspace.token.get_secret_value() in stream.text:
            pytest.fail("The workspace token leaked into the response")
        lines = stream.text.splitlines()
        assert [line for line in lines if line.startswith("event: ")] == [
            "event: agent.started",
            "event: tool.called",
            "event: tool.result",
            "event: message.delta",
            "event: message.completed",
            "event: agent.finished",
        ]
        data = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
        assert data[1]["tool_name"] == data[2]["tool_name"] == "invoke_acp_agent"
        assert data[1]["tool_call_id"] == data[2]["tool_call_id"] and data[2]["success"] is True
        stored = await client.get(stream.headers["content-location"])
        assert stored.status_code == 200 and stored.json()["status"] == "success"
        output = stored.json()["output"]
        assert output["content"] == data[3]["delta"] == data[4]["output"]["content"]
        assert output["usage"]["model_calls"] == output["usage"]["tool_calls"] == 1
        assert output["stop_reason"] == "direct"
        replay = await client.get(f"/api/runs/{stored.json()['run_id']}/stream")
        # Long-running agents may emit transport heartbeats. Only events are persisted.
        assert replay.status_code == 200 and replay.text == stream.text.replace(": heartbeat\n\n", "")

    summary = json.loads(output["content"])
    assert summary["project"] == workspace.project_id
    assert re.fullmatch(r"\.local/clusters/project-\d+-[a-f0-9]{16}/report\.md", summary["report"])
    path = Path(summary["report"])
    assert await asyncio.to_thread(path.is_file)
    report = json.loads(await asyncio.to_thread(path.with_name("clusters.json").read_text, encoding="utf-8"))
    assert report["summary"] == {k: v for k, v in summary.items() if k != "report"}
    assert len(report["clusters"]) == summary["clusters"] > 0
    assert len(report["singletons"]) == summary["singletons"]
    members = list(report["singletons"])
    for group in report["clusters"]:
        assert len(group["members"]) >= 2
        assert group["representative_id"] in {item["id"] for item in group["members"]}
        assert summary["threshold"] <= group["min_similarity"] <= 1
        members.extend(group["members"])

    # Independent read, without using the job's selection, parser or grouping code.
    async with workspace.client() as source:
        url = f"/api/projects/{workspace.project_id}/issues"
        issues = (await source.get(url)).raise_for_status().json()
        export = (await source.get(f"{url}.csv")).raise_for_status().content
    rows = list(csv.DictReader(io.StringIO(export.decode("utf-8-sig"), newline="")))
    by_id = {int(row["记录编号"]): row for row in rows}
    assert len(by_id) == len(rows) == len(members) == issues["count"] == summary["eligible"]
    assert summary["total"] == issues["collection"]["total"]
    assert {item["id"] for item in members} == by_id.keys()
    for item in members:
        row = by_id[item["id"]]
        assert item["quote"] in (row["困难原句"], row["困难原句"].removeprefix("'"))
        assert item["quote"] in row["原文标题"] or item["quote"] in row["原文正文"]
        assert item["summary"] in (row["具体困难"], row["具体困难"].removeprefix("'"))
        assert item["url"] == row["原文链接"]
        assert item["quote"] not in stream.text
    print(output["content"])
