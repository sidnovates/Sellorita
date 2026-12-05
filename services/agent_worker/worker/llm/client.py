"""A small client for OpenAI-compatible Chat Completions APIs (OpenRouter by default).

Why not a vendor SDK? Every agent needs the same three things, and they are clearer to
see in ~150 lines than behind an SDK:

1. **Transient-error retries.** 429 (rate limited), 5xx and timeouts are retried with
   exponential backoff, honouring `Retry-After`. Anything else (400 bad request, 401 bad
   key) fails at once: retrying cannot fix it.
2. **Structured output.** The caller passes a Pydantic model. Its JSON Schema is sent
   as `response_format` (providers that support it constrain decoding to the schema)
   *and* written into the system prompt (for providers that ignore `response_format`).
   The reply is then validated by Pydantic, which is the real guarantee. If validation
   fails, the exact error is sent back once as a "repair" turn: models fix their own
   output well when told precisely what was wrong.
3. **LLMOps usage.** Every call returns token counts and the cost in USD (OpenRouter
   reports it per request), summed over retries and repairs, for the `llm_usage` record.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Generic, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from common.logger import get_logger
from common.settings import Settings, get_settings
from worker.llm.prompts import Prompt

log = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
MAX_RETRY_AFTER_SECONDS = 30.0


class LLMError(Exception):
    """The request failed permanently (bad key, bad request, unknown model...)."""


class LLMTransientError(LLMError):
    """Rate-limited, overloaded or timed out, still after all attempts. Worth retrying
    later: the Celery task treats it like a database outage (retry the whole task)."""


class LLMOutputError(LLMError):
    """The model answered, but not with valid JSON for the schema, even after repair."""


@dataclass
class Usage:
    model: str
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0

    def add(self, raw: dict[str, Any] | None) -> None:
        raw = raw or {}
        self.calls += 1
        self.input_tokens += raw.get("prompt_tokens") or 0
        self.output_tokens += raw.get("completion_tokens") or 0
        details = raw.get("completion_tokens_details") or {}
        self.reasoning_tokens += details.get("reasoning_tokens") or 0
        self.cost_usd += float(raw.get("cost") or 0.0)

    def as_record(self) -> dict[str, Any]:
        """The shape agent_node expects under the USAGE key."""
        return {
            "prompt_version": self.prompt_version,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": round(self.cost_usd, 6),
        }


@dataclass
class LLMResult(Generic[T]):
    data: T
    usage: Usage
    raw_text: str = field(repr=False, default="")


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def extract_json(text: str) -> Any:
    """Parse the JSON object in a reply, tolerating ```json fences or text around it."""
    text = _FENCE.sub("", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end < start:
        raise ValueError("no JSON object found in the reply")
    return json.loads(text[start : end + 1])


class LLMClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings or get_settings()
        self._sleep = sleep  # injectable, so tests do not actually wait
        self._http = httpx.Client(
            base_url=self.settings.llm_base_url,
            timeout=self.settings.llm_timeout_seconds,
            transport=transport,
            headers={"Authorization": f"Bearer {self.settings.llm_api_key.get_secret_value()}"},
        )

    # --- Low level: one chat completion, with retries --------------------------------

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        attempts = max(1, self.settings.llm_max_attempts)
        for attempt in range(1, attempts + 1):
            try:
                response = self._http.post("/chat/completions", json=body)
            except httpx.TransportError as exc:  # timeouts, refused/reset connections
                error, retry_after = f"{type(exc).__name__}: {exc}", None
            else:
                payload = _json_or_none(response)
                # OpenRouter can also return HTTP 200 with an "error" object when the
                # upstream provider failed mid-request.
                api_error = (payload or {}).get("error")
                status = response.status_code
                if status == 200 and payload and not api_error:
                    return payload
                if api_error and status == 200:
                    status = int(api_error.get("code") or 502)
                message = (api_error or {}).get("message") or response.text[:300]
                error = f"HTTP {status}: {message}"
                if status not in RETRYABLE_STATUS:
                    raise LLMError(error)
                retry_after = _retry_after(response)

            if attempt == attempts:
                raise LLMTransientError(f"{error} (after {attempts} attempts)")
            delay = retry_after if retry_after is not None else 2.0 ** (attempt - 1)
            log.warning("llm_retry", attempt=attempt, delay_s=delay, error=error,
                        model=body.get("model"))  # fmt: skip
            self._sleep(delay)
        raise AssertionError("unreachable")

    # --- High level: prompt in, validated Pydantic object out --------------------------

    def structured(
        self,
        prompt: Prompt,
        output_model: type[T],
        *,
        model: str,
        variables: dict[str, Any],
    ) -> LLMResult[T]:
        schema = output_model.model_json_schema()
        system = (
            f"{prompt.system}\n\n"
            "Reply with exactly one JSON object and nothing else, matching this JSON "
            f"Schema:\n{json.dumps(schema)}"
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt.render(**variables)},
        ]
        body: dict[str, Any] = {
            "model": model,
            "temperature": self.settings.llm_temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": output_model.__name__, "schema": schema},
            },
            "reasoning": _reasoning(self.settings.llm_reasoning),
            "usage": {"include": True},  # ask OpenRouter to report the cost
        }
        usage = Usage(model=model, prompt_version=prompt.version)

        last_error = ""
        for turn in range(2):  # the first answer, then one repair attempt
            data = self.chat({**body, "messages": messages})
            usage.add(data.get("usage"))
            choice = (data.get("choices") or [{}])[0]
            text = (choice.get("message") or {}).get("content") or ""
            try:
                parsed = output_model.model_validate(extract_json(text))
            except (ValueError, ValidationError) as exc:
                last_error = _describe(exc)
                log.warning(
                    "llm_output_invalid",
                    prompt=prompt.name,
                    model=model,
                    turn=turn,
                    finish_reason=choice.get("finish_reason"),
                    error=last_error,
                )
                messages += [
                    {"role": "assistant", "content": text},
                    {
                        "role": "user",
                        "content": "Your reply was invalid:\n"
                        f"{last_error}\nReply again with only the corrected JSON object.",
                    },
                ]
                continue
            return LLMResult(data=parsed, usage=usage, raw_text=text)

        raise LLMOutputError(f"{prompt.name}/{prompt.version}: {last_error}")


def _reasoning(level: str) -> dict[str, Any]:
    return {"enabled": False} if level == "off" else {"effort": level}


def _json_or_none(response: httpx.Response) -> dict[str, Any] | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return min(float(response.headers["retry-after"]), MAX_RETRY_AFTER_SECONDS)
    except (KeyError, ValueError):
        return None


def _describe(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        # "caption: String should have at most 280 characters", one line per problem
        return "\n".join(
            f"{'.'.join(map(str, e['loc'])) or 'reply'}: {e['msg']}" for e in exc.errors()
        )
    return f"Not valid JSON: {exc}"


@lru_cache
def get_llm_client() -> LLMClient:
    """One client (one connection pool) per worker process."""
    return LLMClient()
