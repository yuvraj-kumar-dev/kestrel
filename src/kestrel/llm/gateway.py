"""The one door to an LLM. Every call has a prompt name and version, an output schema, a cache
key and a log row (docs/STAGE2_READINESS.md 5.1, Part 7 rule 2).

    gw = Gateway.from_workspace(ws, store)
    packet = gw.packet("jd_extract", JobRequirements, purpose="extract", job_id=..., posting=...)
    reqs = gw.run(packet, JobRequirements)

- Output is validated against the Pydantic model. An invalid reply is re-asked with the error,
  at most twice, then the call fails (LLMError).
- Cache: (model, prompt version, rendered prompt, schema) -> output. A re-run costs nothing.
- Budget: llm.max_usd_per_run and llm.max_usd_per_day stop the run cleanly (BudgetExceeded).
- Agent mode (llm.provider: agent, or auto with no API key): a cache miss queues the task for the
  coding agent and raises NeedsAgent (llm/tasks.py). The agent's answer lands in the same cache.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from kestrel.llm import tasks as agent_tasks
from kestrel.llm.base import BudgetExceeded, LLMError, NeedsAgent, NoProvider, Provider, TaskPacket, output_schema
from kestrel.llm.prompts import load_prompt
from kestrel.llm.providers import DEFAULT_MODELS, PRICES, available, make_provider

T = TypeVar("T", bound=BaseModel)
MAX_REASKS = 2


@dataclass
class LLMSettings:
    provider: str = "auto"  # auto | agent | api | anthropic | gemini
    models: dict[str, dict[str, str]] = field(default_factory=dict)
    max_usd_per_run: float = 0.50
    max_usd_per_day: float = 2.00
    prices: dict[str, list[float]] = field(default_factory=dict)

    @classmethod
    def from_config(cls, config: dict) -> LLMSettings:
        raw = (config or {}).get("llm") or {}
        return cls(
            provider=str(os.environ.get("KESTREL_LLM_PROVIDER") or raw.get("provider") or "auto").lower(),
            models={p: dict(v or {}) for p, v in (raw.get("models") or {}).items()},
            max_usd_per_run=float(raw.get("max_usd_per_run", 0.50)),
            max_usd_per_day=float(raw.get("max_usd_per_day", 2.00)),
            prices={m: list(v) for m, v in (raw.get("prices") or {}).items()},
        )

    def resolve_provider(self) -> str:
        """auto: the coding agent running kestrel if there is one, else an API key, else the agent.
        api: whichever key is set. agent / anthropic / gemini: exactly that. (`kestrel use` sets it.)"""
        if self.provider not in ("auto", "api"):
            return self.provider
        if self.provider == "auto" and agent_tasks.detect_agent():
            return agent_tasks.AGENT
        keys = available()
        if keys:
            return keys[0]
        if self.provider == "api":
            raise NoProvider("llm.provider is api but no key is set: set ANTHROPIC_API_KEY or GEMINI_API_KEY, "
                             "or switch to your coding agent with `kestrel use agent`")
        return agent_tasks.AGENT

    def model(self, provider: str, tier: str) -> str:
        if provider == agent_tasks.AGENT:
            return agent_tasks.AGENT
        chosen = {**DEFAULT_MODELS.get(provider, {}), **self.models.get(provider, {})}
        if tier not in chosen:
            raise LLMError(f"no {tier} model configured for {provider}")
        return chosen[tier]

    def price(self, model: str) -> tuple[float, float] | None:
        if model in self.prices:
            return tuple(self.prices[model])  # type: ignore[return-value]
        return PRICES.get(model)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Gateway:
    def __init__(self, settings: LLMSettings, db, provider: Provider | None = None, provider_name: str | None = None):
        self.settings = settings
        self.db = db  # sqlite3 connection (Store.db)
        self._provider = provider
        self._provider_name = provider_name or (provider.name if provider else None)
        self.run_id = uuid.uuid4().hex[:12]
        self.spent = 0.0
        self.calls = 0
        self.cache_hits = 0
        self.waiting: list[str] = []  # agent mode: ids of tasks queued this run

    @classmethod
    def from_workspace(cls, ws, store, provider: Provider | None = None) -> Gateway:
        return cls(LLMSettings.from_config(ws.config), store.db, provider)

    @property
    def provider_name(self) -> str:
        if not self._provider_name:
            self._provider_name = self.settings.resolve_provider()
        return self._provider_name

    @property
    def agent_mode(self) -> bool:
        return self._provider is None and self.provider_name == agent_tasks.AGENT

    @property
    def provider(self) -> Provider:
        if self._provider is None:
            self._provider = make_provider(self.provider_name)
        return self._provider

    def packet(self, prompt_name: str, out: type[BaseModel], purpose: str, job_id: str | None = None,
               max_tokens: int = 4000, **variables) -> TaskPacket:
        p = load_prompt(prompt_name)
        return TaskPacket(purpose=purpose, prompt_name=p.name, prompt_version=p.version, tier=p.tier,
                          system=p.render_system(**variables), user=p.render_user(**variables),
                          schema_name=out.__name__, schema=output_schema(out), job_id=job_id, max_tokens=max_tokens)

    def model_for(self, packet: TaskPacket) -> str:
        if self._provider is not None and self._provider_name == "fake":
            return f"fake-{packet.tier}"
        if self.agent_mode:
            return agent_tasks.AGENT
        return self.settings.model(self.provider_name, packet.tier)

    # ---- budget ----------------------------------------------------------------------------

    def spent_today(self) -> float:
        day = datetime.now(UTC).date().isoformat()
        row = self.db.execute("SELECT coalesce(sum(cost_usd), 0) FROM llm_calls WHERE at >= ?", (day,)).fetchone()
        return float(row[0])

    def _check_budget(self):
        if self.spent >= self.settings.max_usd_per_run:
            raise BudgetExceeded(f"run budget reached: ${self.spent:.4f} of llm.max_usd_per_run "
                                 f"${self.settings.max_usd_per_run:.2f}")
        today = self.spent_today()
        if today >= self.settings.max_usd_per_day:
            raise BudgetExceeded(f"daily budget reached: ${today:.4f} of llm.max_usd_per_day "
                                 f"${self.settings.max_usd_per_day:.2f}")

    def cost(self, model: str, input_tokens: int, output_tokens: int) -> float:
        price = self.settings.price(model)
        if not price:
            return 0.0
        return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000

    # ---- the call --------------------------------------------------------------------------

    def run(self, packet: TaskPacket, out: type[T]) -> T:
        model = self.model_for(packet)
        key = packet.key(model)
        hit = self.db.execute("SELECT output_json FROM llm_cache WHERE key = ?", (key,)).fetchone()
        error = ""
        if hit:
            try:
                result = out.model_validate_json(hit[0])
                self.cache_hits += 1
                self._log(packet, model, cached=True)
                return result
            except ValidationError as exc:  # schema changed since: ask again
                error = str(exc)[:1500]
        if self.agent_mode:
            if hit:
                self.db.execute("DELETE FROM llm_cache WHERE key = ?", (key,))
            tid = agent_tasks.queue(self.db, packet, key, error)
            if tid not in self.waiting:
                self.waiting.append(tid)
            raise NeedsAgent(tid, packet)
        self._check_budget()
        user, attempts, in_tok, out_tok, started = packet.user, 0, 0, 0, time.perf_counter()
        while attempts <= MAX_REASKS:
            attempts += 1
            try:
                reply = self.provider.complete(model, packet.system, user, packet.schema, packet.schema_name,
                                               packet.max_tokens)
            except LLMError as exc:
                self._log(packet, model, attempts=attempts, in_tok=in_tok, out_tok=out_tok, ok=False,
                          error=str(exc), started=started)
                raise
            in_tok += reply.input_tokens
            out_tok += reply.output_tokens
            try:
                result = out.model_validate(json.loads(reply.text))
            except (ValueError, ValidationError) as exc:
                error = str(exc)[:1500]
                user = (packet.user + "\n\n<previous_reply>\n" + reply.text[:4000] + "\n</previous_reply>\n"
                        "That reply did not match the required JSON schema:\n" + error +
                        "\nReply again with JSON that matches the schema exactly.")
                continue
            self._log(packet, model, attempts=attempts, in_tok=in_tok, out_tok=out_tok, started=started)
            self.db.execute("INSERT OR REPLACE INTO llm_cache (key, model, schema_name, prompt_version, output_json,"
                            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                            (key, model, packet.schema_name, packet.prompt_version, result.model_dump_json(), _now()))
            self.db.commit()
            return result
        self._log(packet, model, attempts=attempts, in_tok=in_tok, out_tok=out_tok, ok=False,
                  error="invalid output: " + error, started=started)
        raise LLMError(f"{packet.prompt_name}: output still invalid after {MAX_REASKS} re-asks: {error[:300]}")

    def _log(self, packet: TaskPacket, model: str, cached: bool = False, attempts: int = 1, in_tok: int = 0,
             out_tok: int = 0, ok: bool = True, error: str = "", started: float | None = None) -> float:
        cost = 0.0 if cached else self.cost(model, in_tok, out_tok)
        self.spent += cost
        self.calls += 0 if cached else 1
        latency = int((time.perf_counter() - started) * 1000) if started else 0
        self.db.execute(
            "INSERT INTO llm_calls (at, run_id, provider, model, tier, purpose, job_id, prompt_name, prompt_version,"
            " prompt_hash, input_tokens, output_tokens, cost_usd, latency_ms, cached, attempts, ok, error)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_now(), self.run_id, self._provider_name, model, packet.tier, packet.purpose, packet.job_id,
             packet.prompt_name, packet.prompt_version, packet.prompt_hash, in_tok, out_tok, cost, latency,
             int(cached), attempts, int(ok), error or None))
        self.db.commit()
        return cost


def cost_report(db, days: int = 30) -> dict:
    """Totals for `kestrel cost`."""
    since = datetime.now(UTC).timestamp() - days * 86400
    since_iso = datetime.fromtimestamp(since, UTC).isoformat(timespec="seconds")
    rows = db.execute(
        "SELECT purpose, model, count(*) AS calls, sum(cached) AS cached, sum(input_tokens) AS input_tokens,"
        " sum(output_tokens) AS output_tokens, sum(cost_usd) AS cost, sum(1 - ok) AS failed,"
        " count(DISTINCT job_id) AS jobs FROM llm_calls WHERE at >= ? GROUP BY purpose, model ORDER BY cost DESC",
        (since_iso,)).fetchall()
    total = sum(r["cost"] or 0 for r in rows)
    unpriced = [r["model"] for r in rows if (r["input_tokens"] or 0) and not (r["cost"] or 0)]
    return {"rows": [dict(r) for r in rows], "total": total, "unpriced": sorted(set(unpriced))}
