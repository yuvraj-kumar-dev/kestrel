"""kestrel's own LLM layer: one gateway over Claude and Gemini (official SDKs), with
structured output, validation and re-ask, a response cache, a call log and a budget. With no key (or
llm.provider: agent) every task is queued for the coding agent driving kestrel instead (llm/tasks.py)."""

from kestrel.llm.base import BudgetExceeded, LLMError, NeedsAgent, NoProvider, Reply, TaskPacket, output_schema
from kestrel.llm.gateway import Gateway, LLMSettings, cost_report
from kestrel.llm.providers import FakeProvider
from kestrel.llm.tasks import AGENT

__all__ = ["AGENT", "BudgetExceeded", "FakeProvider", "Gateway", "LLMError", "LLMSettings", "NeedsAgent", "NoProvider",
           "Reply", "TaskPacket", "cost_report", "output_schema"]
