"""Provider adapters over the official SDKs (anthropic, google-genai). Both are imported only
when a call is made, so commands that need no LLM start fast.

Keys come from the environment, never from kestrel.yaml:
  Claude: ANTHROPIC_API_KEY      Gemini: GEMINI_API_KEY (or GOOGLE_API_KEY)

Terms: both APIs are paid, per token, under the user's own account. Prompts carry profile facts
and posting text; nothing else (no email, phone or links) is sent. Checked against
anthropic 2.25 (messages.create, output_config.format json_schema) and google-genai 3.12
(models.generate_content, response_json_schema) on 2026-12-25.
"""

from __future__ import annotations

import json
import os
import time

from kestrel.llm.base import LLMError, NoProvider, Reply

# USD per million tokens (input, output). Published list prices change: override them in
# kestrel.yaml under llm.prices. Unknown models are logged with cost 0 and a doctor warning.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "gemini-3.6-flash": (0.75, 3.75),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-3.8-flash": (0.75, 3.75),
}

DEFAULT_MODELS = {
    "anthropic": {"cheap": "claude-haiku-5-5", "strong": "claude-sonnet-5-5", "judge": "claude-haiku-5-5"},
    "gemini": {"cheap": "gemini-3.5-flash-lite", "strong": "gemini-3.6-flash", "judge": "gemini-3.5-flash-lite"},
}

TIMEOUT_S = 120  # one call; a model that is down must not hang the run

KEY_ENV = {"anthropic": ("ANTHROPIC_API_KEY",), "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY")}


def has_key(provider: str) -> bool:
    return any(os.environ.get(v) for v in KEY_ENV.get(provider, ()))


def available() -> list[str]:
    return [p for p in ("anthropic", "gemini") if has_key(p)]


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, client=None):
        if client is None:
            if not has_key("anthropic"):
                raise NoProvider("ANTHROPIC_API_KEY is not set")
            import anthropic

            client = anthropic.Anthropic(max_retries=3, timeout=TIMEOUT_S)
        self.client = client

    def complete(self, model, system, user, schema, schema_name, max_tokens) -> Reply:
        import anthropic

        try:
            resp = self.client.messages.create(
                model=model, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.APIError as exc:
            raise LLMError(f"anthropic: {exc}") from exc
        if resp.stop_reason == "max_tokens":
            raise LLMError(f"anthropic: reply cut off at max_tokens={max_tokens}")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return Reply(text, resp.usage.input_tokens, resp.usage.output_tokens)


class GeminiProvider:
    name = "gemini"

    def __init__(self, client=None):
        if client is None:
            if not has_key("gemini"):
                raise NoProvider("GEMINI_API_KEY (or GOOGLE_API_KEY) is not set")
            from google import genai
            from google.genai import types

            client = genai.Client(http_options=types.HttpOptions(timeout=TIMEOUT_S * 1000))
        self.client = client

    def complete(self, model, system, user, schema, schema_name, max_tokens) -> Reply:
        import httpx
        from google.genai import errors, types

        config = types.GenerateContentConfig(
            system_instruction=system, temperature=0, max_output_tokens=max_tokens,
            response_mime_type="application/json", response_json_schema=schema)
        for attempt in range(2):  # one retry: transient errors and timeouts
            try:
                resp = self.client.models.generate_content(model=model, contents=user, config=config)
                break
            except (errors.APIError, httpx.HTTPError, OSError) as exc:  # the last two: timeouts, network
                transient = getattr(exc, "code", None) in (429, 500, 502, 503) or not isinstance(exc, errors.APIError)
                if transient and attempt == 0:
                    time.sleep(2)
                    continue
                raise LLMError(f"gemini: {exc}") from exc
        u = resp.usage_metadata
        out = (u.candidates_token_count or 0) + (u.thoughts_token_count or 0) if u else 0
        text = resp.text or ""
        if not text:
            reason = resp.candidates[0].finish_reason if resp.candidates else "no candidates"
            raise LLMError(f"gemini: empty reply ({reason})")
        return Reply(text, (u.prompt_token_count or 0) if u else 0, out)


class FakeProvider:
    """For tests and offline runs: answers with responder(packet-like kwargs) -> dict or str."""

    name = "fake"

    def __init__(self, responder):
        self.responder = responder
        self.calls: list[dict] = []

    def complete(self, model, system, user, schema, schema_name, max_tokens) -> Reply:
        call = {"model": model, "system": system, "user": user, "schema_name": schema_name}
        self.calls.append(call)
        out = self.responder(call)
        text = out if isinstance(out, str) else json.dumps(out)
        return Reply(text, len(system + user) // 4, len(text) // 4)


def make_provider(name: str):
    if name == "anthropic":
        return AnthropicProvider()
    if name == "gemini":
        return GeminiProvider()
    raise NoProvider(f"unknown provider '{name}' (use anthropic or gemini)")
