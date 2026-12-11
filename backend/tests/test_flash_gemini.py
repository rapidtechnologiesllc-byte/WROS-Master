"""#689: Flash plans and parses on Gemini when Claude is not configured, retries a busy or slow Gemini, falls back to a
second model, and only then drops to rules. Gemini is faked; nothing leaves the machine."""
import json
from types import SimpleNamespace

import pytest
import requests

from app.core.config import settings
from app.services.flash_brain import llm
from app.services.flash_brain.llm import BrainUnavailable, GeminiBrain, ToolDefinition


def answer(status=200, parts=None, finish="STOP"):
    body = {"candidates": [{"content": {"role": "model", "parts": parts or []}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}
    return SimpleNamespace(status_code=status, json=lambda: body, text="" if status == 200 else "high demand")


class FakeGemini:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "body": json})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def brain(post, models=("gemini-flash-latest", "gemini-flash-lite-latest"), attempts=2):
    return GeminiBrain(api_key="k", models=models, timeout_s=5, max_tool_rounds=3, attempts=attempts,
                       backoff_s=0, post=post, sleep=lambda s: None, log_writer=lambda row: None)


SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}


def test_json_comes_back_from_gemini_with_the_key_in_a_header():
    post = FakeGemini(answer(parts=[{"text": '{"title": "Guidewire Developer"}'}]))
    data = brain(post).extract_json(purpose="parse", system="s", user="a job", schema=SCHEMA, tenant_id=1)
    assert data == {"title": "Guidewire Developer"}
    call = post.calls[0]
    assert call["url"].endswith("/gemini-flash-latest:generateContent") and "key=" not in call["url"]
    assert call["headers"]["x-goog-api-key"] == "k"
    assert call["body"]["generationConfig"]["responseJsonSchema"] == SCHEMA


def test_a_busy_model_is_retried_then_the_fallback_model_answers():
    post = FakeGemini(answer(503), requests.Timeout("slow"), answer(parts=[{"text": '{"title": "x"}'}]))
    b = brain(post)
    assert b.extract_json(purpose="parse", system="s", user="u", schema=SCHEMA, tenant_id=1) == {"title": "x"}
    assert [c["url"].rsplit("/", 1)[1] for c in post.calls] == [
        "gemini-flash-latest:generateContent", "gemini-flash-latest:generateContent",
        "gemini-flash-lite-latest:generateContent"]
    assert b.model == "gemini-flash-lite-latest"


def test_every_model_down_raises_so_flash_falls_back_to_rules():
    post = FakeGemini(answer(503), answer(503), answer(503), answer(503))
    with pytest.raises(BrainUnavailable, match="Gemini did not answer"):
        brain(post).extract_json(purpose="parse", system="s", user="u", schema=SCHEMA, tenant_id=1)
    assert len(post.calls) == 4


def test_a_bad_request_is_not_retried():
    post = FakeGemini(answer(400))
    with pytest.raises(BrainUnavailable, match="HTTP 400"):
        brain(post).extract_json(purpose="parse", system="s", user="u", schema=SCHEMA, tenant_id=1)
    assert len(post.calls) == 1


def test_the_planner_calls_tools_and_answers():
    post = FakeGemini(
        answer(parts=[{"functionCall": {"name": "count_open_jobs", "args": {"bu": "PRISM"}}, "thoughtSignature": "sig"}]),
        answer(parts=[{"text": "PRISM has 4 open jobs."}]))
    tool = ToolDefinition("count_open_jobs", "Count open jobs", {"type": "object", "properties": {"bu": {"type": "string"}},
                                                                 "required": ["bu"]})
    ran = []
    result = brain(post).run_tools(system="s", history=[{"role": "assistant", "content": "Hi"}],
                                   user_message="how many open jobs in PRISM?", tools=[tool],
                                   execute=lambda name, args: ran.append((name, args)) or {"count": 4}, tenant_id=1)
    assert result.text == "PRISM has 4 open jobs." and ran == [("count_open_jobs", {"bu": "PRISM"})]
    second = post.calls[1]["body"]["contents"]
    assert second[0]["role"] == "model"  # the earlier assistant turn
    assert second[-2]["parts"][0]["thoughtSignature"] == "sig"  # the model's own call is sent back as is
    assert second[-1]["parts"][0]["functionResponse"] == {"name": "count_open_jobs", "response": {"count": 4}}


def test_a_safety_stop_is_a_refusal():
    post = FakeGemini(answer(parts=[], finish="SAFETY"))
    result = brain(post).run_tools(system="s", history=[], user_message="u", tools=[], execute=lambda n, a: {},
                                   tenant_id=1)
    assert result.refused is True


def test_with_only_a_gemini_key_flash_runs_on_gemini(monkeypatch):
    monkeypatch.setattr(settings, "FLASH_AGENT_ENABLED", True)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "FLASH_SMALL_LLM_BASE_URL", "")
    monkeypatch.setenv("GEMINI_API_KEY", "real-looking-key")
    brains = llm.get_brains()
    assert isinstance(brains.large, GeminiBrain) and brains.small is brains.large
    assert brains.status() == "full" and brains.offline_note() is None


def test_with_no_key_at_all_the_heads_up_says_so(monkeypatch):
    monkeypatch.setattr(settings, "FLASH_AGENT_ENABLED", True)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "FLASH_SMALL_LLM_BASE_URL", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert llm.get_brains().offline_note().startswith(
        "Heads-up: my planning brain is offline because neither ANTHROPIC_API_KEY nor GEMINI_API_KEY is set")
