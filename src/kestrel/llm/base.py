"""Shared types for the LLM layer: errors, provider replies, task packets and schemas."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Protocol

from pydantic import BaseModel


class LLMError(Exception):
    """An LLM task could not be completed (no key, provider error, invalid output)."""


class NoProvider(LLMError):
    pass


class BudgetExceeded(LLMError):
    pass


class NeedsAgent(Exception):  # noqa: N818 - not an LLMError on purpose: `except LLMError` must not swallow it
    """Agent mode: the task is queued for the agent driving kestrel (`kestrel tasks`); run the command again
    once it is answered. Raised instead of calling an API when llm.provider is `agent` (or there is no key)."""

    def __init__(self, task_id: str, packet: TaskPacket):
        super().__init__(f"task {task_id} ({packet.prompt_name}) is waiting for an agent")
        self.task_id = task_id
        self.packet = packet


@dataclass
class Reply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class Provider(Protocol):
    name: str

    def complete(self, model: str, system: str, user: str, schema: dict, schema_name: str,
                 max_tokens: int) -> Reply: ...


@dataclass
class TaskPacket:
    """One LLM task, independent of who answers it: an API provider today, an agent driving
    kestrel over MCP later (the agent gets the packet and posts back JSON matching `schema`)."""

    purpose: str
    prompt_name: str
    prompt_version: int
    tier: str  # cheap | strong | judge
    system: str
    user: str
    schema_name: str
    schema: dict
    job_id: str | None = None
    max_tokens: int = 4000
    meta: dict = field(default_factory=dict)

    def key(self, model: str) -> str:
        """Cache key: same model, prompt version, rendered prompt and schema -> same answer."""
        blob = json.dumps([model, self.prompt_name, self.prompt_version, self.schema_name, self.system,
                           self.user, self.schema], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    @property
    def prompt_hash(self) -> str:
        return hashlib.sha256((self.system + "\0" + self.user).encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        return asdict(self)


_DROP = {"title", "default", "examples"}


def output_schema(model: type[BaseModel]) -> dict:
    """The JSON schema both providers accept: $refs inlined, no defaults or titles, closed objects."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node):
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = defs[node["$ref"].rsplit("/", 1)[-1]]
            return walk(copy.deepcopy(target))
        out = {k: walk(v) for k, v in node.items() if k not in _DROP}
        if out.get("type") == "object" or "properties" in out:
            out.setdefault("type", "object")
            out["additionalProperties"] = False
            # Every property is listed as required, as strict structured output expects;
            # optional ones are nullable or have a default in the Pydantic model.
            out["required"] = list(out.get("properties", {}))
        return out

    return walk(raw)
