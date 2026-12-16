"""Plain data types shared by the board, the providers and the orchestrator."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

STATUSES = ("Todo", "Working", "Blocked", "Ready for Review", "Done")


@dataclass
class Event:
    """Something that wants work: a ticket, an issue, a human message."""

    ref: str
    text: str
    source: str  # tickets | issues | human | routine | ...
    at: datetime
    untrusted: bool = True


@dataclass
class Evidence:
    source: str
    text: str
    untrusted: bool = False
    retryable: bool = False  # a transient connector failure, not a fact


@dataclass
class Action:
    type: str
    target: str = ""
    params: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "Action":
        params = d.get("params") or {}
        return cls(str(d.get("type", "")), str(d.get("target", "")), params if isinstance(params, dict) else {})

    def to_dict(self) -> dict:
        return {"type": self.type, "target": self.target, "params": self.params}


@dataclass
class Usage:
    input: int = 0  # uncached prompt tokens
    cached: int = 0  # prompt tokens read from cache
    cache_write: int = 0  # prompt tokens written to cache
    output: int = 0
    cost: float = 0.0  # USD as reported by the provider (0 when the endpoint reports no price)


@dataclass
class LLMRequest:
    seat: str
    kind: str  # route | work | check | rule | sweep | standup | brief | receipt
    system: str
    user: str
    model: str = ""
    ref: str = ""
    tools: list[str] = field(default_factory=list)
    thinking: str = ""
    cwd: str = ""


@dataclass
class LLMResponse:
    text: str
    usage: Usage
    model: str = ""
