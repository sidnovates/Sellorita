"""LLM client + prompt loader tests. No network: httpx.MockTransport plays the API."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from common.settings import Settings, get_settings
from worker.agents.creative import CreativeBriefOut, normalize_hashtag
from worker.agents.production import TweetOut
from worker.llm import LLMClient, LLMError, LLMOutputError, LLMTransientError, load_prompt
from worker.llm.client import extract_json
from worker.llm.prompts import available_versions


class Greeting(BaseModel):
    text: str


def completion(content: str, *, cost: float = 0.001, tokens=(100, 20)) -> dict:
    return {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": tokens[0],
            "completion_tokens": tokens[1],
            "completion_tokens_details": {"reasoning_tokens": 5},
            "cost": cost,
        },
    }


def make_client(responses: list, **settings) -> tuple[LLMClient, list[dict], list[float]]:
    """A client whose API answers with `responses` in order. Each item is a dict (HTTP
    200 JSON body), an httpx.Response, or an exception to raise."""
    requests: list[dict] = []
    sleeps: list[float] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append({"headers": request.headers, "body": json.loads(request.content)})
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, httpx.Response) else httpx.Response(200, json=item)

    cfg = Settings(_env_file=None, llm_api_key="sk-test", **settings)
    client = LLMClient(cfg, transport=httpx.MockTransport(handler), sleep=sleeps.append)
    return client, requests, sleeps


@pytest.fixture
def prompt():
    return load_prompt("copy_tweet", "v1")


def ask(client, prompt, model=Greeting):
    return client.structured(
        prompt,
        model,
        model="nvidia/nemotron-3-ultra-550b-a55b",
        variables={
            "shop_name": "Chai Corner",
            "tone": "warm",
            "creative_brief": "{}",
            "revision_notes": "",
        },  # fmt: skip
    )


# --- Prompts --------------------------------------------------------------------------------


def test_every_agent_prompt_parses_with_both_sections():
    for name in ("creative_director", "copy_tweet"):
        p = load_prompt(name)
        assert p.version == available_versions(name)[-1]
        assert p.system and "$" in p.user_template


def test_prompt_version_can_be_pinned_from_env(monkeypatch):
    monkeypatch.setenv("PROMPT_VERSIONS", '{"copy_tweet": "v1"}')
    get_settings.cache_clear()
    try:
        assert load_prompt("copy_tweet").version == "v1"
        monkeypatch.setenv("PROMPT_VERSIONS", '{"copy_tweet": "v99"}')
        get_settings.cache_clear()
        with pytest.raises(FileNotFoundError):
            load_prompt("copy_tweet")
    finally:
        monkeypatch.delenv("PROMPT_VERSIONS")
        get_settings.cache_clear()


def test_missing_prompt_variable_fails_loudly(prompt):
    with pytest.raises(KeyError, match="creative_brief"):
        prompt.render(shop_name="x", tone="y", revision_notes="")


# --- Client: happy path and request shape ---------------------------------------------------


def test_structured_call_returns_validated_object_and_usage(prompt):
    client, requests, _ = make_client([completion('{"text": "hi"}', cost=0.0012)])
    result = ask(client, prompt)

    assert result.data == Greeting(text="hi")
    assert result.usage.as_record() == {
        "prompt_version": "v1",
        "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "input_tokens": 100,
        "output_tokens": 20,
        "reasoning_tokens": 5,
        "cost_usd": 0.0012,
    }
    sent = requests[0]
    assert sent["headers"]["authorization"] == "Bearer sk-test"
    body = sent["body"]
    assert body["model"] == "nvidia/nemotron-3-ultra-550b-a55b"
    assert body["response_format"]["json_schema"]["schema"]["required"] == ["text"]
    assert body["reasoning"] == {"effort": "low"}
    assert body["usage"] == {"include": True}
    system, user = body["messages"]
    assert "JSON Schema" in system["content"] and "Chai Corner" in user["content"]


def test_reasoning_can_be_switched_off(prompt):
    client, requests, _ = make_client([completion('{"text": "hi"}')], llm_reasoning="off")
    ask(client, prompt)
    assert requests[0]["body"]["reasoning"] == {"enabled": False}


@pytest.mark.parametrize(
    "reply",
    ['```json\n{"text": "hi"}\n```', 'Sure! Here it is: {"text": "hi"} Hope that helps.'],
)
def test_json_is_extracted_from_fences_and_chatter(reply):
    assert extract_json(reply) == {"text": "hi"}


# --- Client: retries -------------------------------------------------------------------------


def test_rate_limit_is_retried_with_retry_after(prompt):
    client, requests, sleeps = make_client(
        [
            httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"message": "slow"}}),
            httpx.ConnectTimeout("timed out"),
            completion('{"text": "hi"}'),
        ]
    )
    assert ask(client, prompt).data.text == "hi"
    assert len(requests) == 3
    assert sleeps == [7.0, 2.0]  # Retry-After honoured, then exponential backoff


def test_provider_error_inside_http_200_is_retried(prompt):
    client, _, _ = make_client(
        [{"error": {"code": 502, "message": "upstream died"}}, completion('{"text": "hi"}')]
    )
    assert ask(client, prompt).data.text == "hi"


def test_client_errors_are_not_retried(prompt):
    client, requests, _ = make_client([httpx.Response(401, json={"error": {"message": "bad key"}})])
    with pytest.raises(LLMError, match="401: bad key") as info:
        ask(client, prompt)
    assert not isinstance(info.value, LLMTransientError)
    assert len(requests) == 1


def test_outage_after_all_attempts_is_transient(prompt):
    client, requests, _ = make_client([httpx.Response(503, text="overloaded")] * 3)
    with pytest.raises(LLMTransientError, match="after 3 attempts"):
        ask(client, prompt)
    assert len(requests) == 3


# --- Client: validation + repair -------------------------------------------------------------


def test_invalid_output_gets_one_repair_turn_with_the_error(prompt):
    client, requests, _ = make_client(
        [completion('{"txt": "oops"}', cost=0.001), completion('{"text": "fixed"}', cost=0.002)]
    )
    result = ask(client, prompt)

    assert result.data.text == "fixed"
    assert result.usage.calls == 2 and result.usage.cost_usd == pytest.approx(0.003)
    repair = requests[1]["body"]["messages"]
    assert repair[-2] == {"role": "assistant", "content": '{"txt": "oops"}'}
    assert "text: Field required" in repair[-1]["content"]


def test_still_invalid_after_repair_raises_output_error(prompt):
    client, _, _ = make_client([completion("no json here"), completion("still none")])
    with pytest.raises(LLMOutputError, match="copy_tweet/v1"):
        ask(client, prompt)


# --- Output models ----------------------------------------------------------------------------


def test_hashtags_are_normalized():
    assert normalize_hashtag(" chai lovers ") == "#chailovers"
    assert normalize_hashtag("##Diwali") == "#Diwali"


def test_tweet_must_fit_280_including_hashtags():
    TweetOut(text="a" * 270, hashtags=["#ab"])  # 270 + 1 + 3 = 274
    with pytest.raises(ValidationError, match="shorten by at least 6"):
        TweetOut(text="a" * 270, hashtags=["#abcdefghijklmn"])  # 270 + 1 + 15 = 286


def test_brief_schema_limits_hashtag_count():
    with pytest.raises(ValidationError):
        CreativeBriefOut(hook="Hi there", script="a / b / c ok", caption="x" * 30,
                         hashtags=["#one"], cta="Visit", theme="warm")  # fmt: skip
