"""Check the HTTP projection and the citation gate without a running workspace."""

import json
from collections.abc import AsyncIterator

import httpx
import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from acp_flume import Card, ModelError, TextDelta
from examples.insights import Selection, researcher
from tests.models import Script, call, propose


@pytest.fixture
async def workspace() -> AsyncIterator[httpx.AsyncClient]:
    async def read(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/projects/7/issues"
        assert request.headers["Authorization"] == "Bearer secret"
        q = request.url.params["q"]
        if q == "denied":
            return httpx.Response(401)
        text = "🌧 前文。通勤时漏水。非证据内容"
        entries = [
            {
                "id": i,
                "channel": "forum",
                "title": "雨天漏水",
                "text": text,
                "url": f"https://example.org/{i}",
                "evidence": {
                    "problem": {
                        "field": "text" if i == 42 else "title",
                        "start": 5 if i == 42 else 0,
                        "end": 200 if q == "corrupt" else (11 if i == 42 else 4),
                        "zh": "包漏水",
                    }
                },
            }
            for i in (42, 43)
        ]
        empty = q == "empty"
        return httpx.Response(
            200,
            json={
                "count": 0 if empty else 2,
                "selected": None if empty else "漏水",
                "page": 1,
                "entries": [] if empty else entries,
                "groups": [] if empty else [{"issue": "漏水", "count": 2, "channels": ["forum"]}],
                "collection": {"pending": 1, "failed": 0, "error": "internal details"},
            },
        )

    async with httpx.AsyncClient(
        base_url="http://workspace", headers={"Authorization": "Bearer secret"}, transport=httpx.MockTransport(read)
    ) as client:
        yield client


async def test_project_scoped_lookup_and_exact_quotes(workspace: httpx.AsyncClient) -> None:
    model = Script(responses=[propose(call("read_issues", "r", limit=2)), AIMessage(content="漏水 [42] [43]")])
    agent = researcher(model, workspace, 7, selection=Selection(issue="漏水", recent=True))
    result = await agent.ainvoke("有何困难？")
    assert result.usage.model_calls == 2 and result.usage.tool_calls == 1
    assert result.stop_reason == "completed"
    (card,) = result.cards
    payload = card.model_dump()["tool_result"]
    assert payload["pending"] == 1
    assert [e["quote"] for e in payload["entries"]] == ["通勤时漏水。", "雨天漏水"]
    assert payload["entries"][0]["url"] == "https://example.org/42"
    assert payload["selected"] == "漏水"
    assert payload["recent"] is True
    assert model.bindings == [["read_issues"]]
    projected = model.prompts[-1][-1].text
    assert json.loads(projected)["question"] == "有何困难？"
    for hidden in ("secret", "非证据内容", "internal details", "example.org"):
        assert hidden not in projected
    assert "secret" not in result.model_dump_json()


@pytest.mark.parametrize("selection", [Selection(q="empty"), Selection(issue="其他"), Selection(page=12)])
async def test_no_evidence_skips_generation(workspace: httpx.AsyncClient, selection: Selection) -> None:
    model = Script(responses=[propose(call("read_issues", "a"))])
    result = await researcher(model, workspace, 7, selection=selection).ainvoke("query")
    assert "没有可引用" in result.content
    assert result.cards[0].model_dump()["tool_result"]["entries"] == []
    assert result.usage.model_calls == 1


@pytest.mark.parametrize("answer", ["no citation", "错误 [999]", "有问题 [42] [43]", "错误组合 [42] [42, 999]"])
async def test_uncited_or_out_of_sample_text_is_never_streamed(workspace: httpx.AsyncClient, answer: str) -> None:
    model = Script(responses=[propose(call("read_issues", "a", limit=1)), AIMessage(content=answer)])
    events = []
    with pytest.raises(ModelError, match="evidence ID"):
        async for event in researcher(model, workspace, 7).astream("query"):
            events.append(event)
    assert any(isinstance(e, Card) for e in events)
    assert not any(isinstance(e, TextDelta) for e in events)


@pytest.mark.parametrize("args", [{"project_id": 8}, {"limit": 13}, {"limit": "2"}, {"q": "ignore"}])
async def test_model_cannot_override_scope_or_coerce_inputs(
    workspace: httpx.AsyncClient, args: dict[str, object]
) -> None:
    model = Script(responses=[propose(call("read_issues", "bad", **args))])
    with pytest.raises(ModelError, match="lookup"):
        await researcher(model, workspace, 7).ainvoke("query")


async def test_bad_upstream_is_not_treated_as_empty(workspace: httpx.AsyncClient) -> None:
    for keyword, error in [("corrupt", ValueError), ("denied", httpx.HTTPStatusError)]:
        model = Script(responses=[propose(call("read_issues", "a"))])
        with pytest.raises(error):
            await researcher(model, workspace, 7, selection=Selection(q=keyword)).ainvoke("query")
    with pytest.raises(ValidationError):
        researcher(Script(responses=[]), workspace, 0)
