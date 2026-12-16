"""The gate: priced by the cost of undo, not by model confidence.

Reversible work finishes without asking. Everything else (and anything unknown) is parked
for a human. An action type moves to `allow` only after a human chose to trust it.
"""
from __future__ import annotations

from .schema import Action

REVERSIBLE = frozenset({
    "research", "summarize", "classify", "draft", "draft_reply", "organize", "stage",
    "internal_note", "open_pr", "answer",
})


class Gate:
    def __init__(self, allow: list[str] | tuple[str, ...] = ()):
        self.allow = frozenset(allow)

    def needs_approval(self, action: Action) -> bool:
        return action.type not in REVERSIBLE and action.type not in self.allow
