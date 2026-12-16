"""Opt-in live test against a populated workspace and local tool-calling model."""

import json
import os
import re
from pathlib import Path

from pydantic import SecretStr
from sluice.core.config import Settings

from examples.ask import Local
from examples.workspace import Workspace
from integration.conftest import gateway_client
from server.app import create_app


async def test_live_evidence_through_sluice(settings: Settings, tmp_path: Path) -> None:
    local = Local(
        workspace=Workspace(
            project_id=int(os.environ["INSIGHTS_PROJECT"]),
            token=SecretStr(os.environ["INSIGHTS_TOKEN"]),
            port=int(os.getenv("INSIGHTS_PORT", "8789")),
        ),
        model_port=int(os.getenv("MODEL_PORT", "8000")),
        model=os.getenv("MODEL_NAME", "local"),
    )
    config = tmp_path / "config.yaml"
    config.write_text(f"""
agents: [{{name: default}}, {{name: insights}}]
database: {{postgres_url: $FLUME_TEST_DATABASE}}
deployment: {{mode: single_instance}}
extensions:
  model:
    name: {json.dumps(local.model)}
    base_url: http://127.0.0.1:{local.model_port}/v1
    api_key: local
  insights:
    project_id: {local.workspace.project_id}
    port: {local.workspace.port}
    token: $INSIGHTS_TOKEN
""")
    app = create_app(settings.model_copy(update={"app_config_path": str(config)}))
    async with local.workspace.client() as workspace, gateway_client(app) as client:
        body = {
            "platform_input": {"query": "排名第一的重复痛点是什么？结合当前页两条反馈，列出记录编号。"},
            "business_input": {},
        }
        response = await client.post("/api/runs/stream/insights", json=body)
        assert response.status_code == 200
        lines = response.text.splitlines()
        assert [line for line in lines if line.startswith("event: ")] == [
            "event: agent.started",
            "event: tool.called",
            "event: tool.result",
            "event: show_card",
            "event: message.delta",
            "event: message.completed",
            "event: agent.finished",
        ]
        data = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
        stored = await client.get(response.headers["content-location"])
        assert stored.status_code == 200
        output = stored.json()["output"]
        assert output["content"] == data[5]["output"]["content"] == data[4]["delta"]
        assert output["usage"]["model_calls"] == 2 and output["usage"]["tool_calls"] == 1
        card = output["effects"][0]["data"]["tool_result"]
        assert card == data[3]["tool_result"]
        raw = await workspace.get(f"/api/projects/{local.workspace.project_id}/issues")
        raw.raise_for_status()
        issues = raw.json()
        assert card["selected"] == issues["selected"]
        entries = {e["id"]: e for e in issues["entries"]}
        refs = set(map(int, re.findall(r"\[(\d+)\]", output["content"])))
        assert refs and refs <= {item["id"] for item in card["entries"]}
        for item in card["entries"]:
            original = entries[item["id"]]
            span = original["evidence"]["problem"]
            assert item["quote"] == original[span["field"]][span["start"] : span["end"]]
            assert item["summary"] == span["zh"] and item["url"] == original["url"]
            assert all(item[k] == span[k] for k in ("field", "start", "end"))
