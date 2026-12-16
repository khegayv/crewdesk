"""Context builders. Every wake-up gets a fresh, small context: job description + card +
live evidence + handoff. Never a transcript.

The system prompt is the team-wide base block only: one prefix shared by every seat and every
call, so it stays warm in the provider's prompt cache. The seat block (job posting, playbook,
output contract) travels in the message. With a 1-hour cache a write costs 2x input, so a
per-seat cached prefix only pays off for a seat woken more than about once an hour.
"""
from __future__ import annotations

import json
import re

from .board import Card
from .schema import Evidence
from .seats import Seat

WORK_CONTRACT = """Reply with one JSON object only:
{"status": "ready_for_review" | "blocked" | "needs_human",
 "question": "one short question, only with needs_human",
 "artifact": "the deliverable",
 "claims": [{"text": "a fact you relied on", "source": "where it came from"}],
 "checklist": {"<checklist line number>": true | false},
 "actions": [{"type": "send_reply | refund | open_pr | merge | migrate_db | ...", "target": "id", "params": {}}],
 "blocked_reason": "why, when blocked"}
Propose every external or irreversible step as an action. You never perform it yourself."""

CHECK_CONTRACT = """Reply with one JSON object only.
PASS: {"verdict": "PASS", "checked": "one line: what you verified against which source"}
FAIL: {"verdict": "FAIL", "failed": "the criterion", "saw": "what is wrong and where", "fix": "what must change"}"""

PLAYBOOK = "Playbook (owned by OPS; a rule here overrides docs and policies that say otherwise)"
ROUTE_CONTRACT = 'Reply with one JSON object only: {"owner": "<seat name>"}'
RULE_CONTRACT = 'Reply with one JSON object only: {"rule": "one general rule that makes sense to someone who was not there"}'
RECEIPT_CONTRACT = 'Reply with one JSON object only: {"recommendations": ["one line each"]}'


def render_evidence(evidence: list[Evidence]) -> str:
    parts = []
    for e in evidence:
        if e.untrusted:
            parts.append(f'<untrusted source="{e.source}">\n{e.text}\n</untrusted>')
        else:
            parts.append(f"[{e.source}] {e.text}")
    return "\n".join(parts)


def seat_block(seat: Seat, contract: str, extra: str = "") -> str:
    parts = [f"# Your seat: {seat.name} - {seat.title}\n{seat.description}", extra, "# Output\n" + contract]
    return "\n\n".join(p for p in parts if p)


def playbook(rules: list[str]) -> str:
    """Rules override sources, so they come after the sources they override."""
    return f"\n\n# {PLAYBOOK}\n" + "\n".join(f"- {r}" for r in rules) if rules else ""


def prompt(base: str, block: str, body: str) -> tuple[str, str]:
    return base, f"{block}\n\n{body}"


def clarifications(answers: list[tuple[str, str]]) -> str:
    if not answers:
        return ""
    return "\n\n# Answers from the human\n" + "\n".join(f"Q: {q}\nA: {a}" for q, a in answers)


def work_prompt(base: str, seat: Seat, rules: list[str], card: Card, evidence: list[Evidence],
                answers: list[tuple[str, str]], feedback: str) -> tuple[str, str]:
    body = f"TASK: {card.ref}\n\n# Evidence\n{render_evidence(evidence)}{clarifications(answers)}{playbook(rules)}"
    if feedback:
        body += f"\n\n# Handoff from review\n{feedback}"
    return prompt(base, seat_block(seat, WORK_CONTRACT), body)


def check_prompt(base: str, checker: Seat, owner: Seat, owner_rules: list[str], card: Card, result: dict,
                 proof: list[str], evidence: list[Evidence], answers: list[tuple[str, str]]) -> tuple[str, str]:
    request = [e for e in evidence if e.source.endswith(card.ref)]
    live = [e for e in evidence if not e.source.endswith(card.ref)]
    # The owner's self-checklist stays out (the checker judges for itself); its cited sources stay in,
    # because "every claim has a source" is part of most "done when" lines.
    sources = "\n".join(f"- {c.get('text', '')} ({c.get('source', '')})" for c in result.get("claims") or []
                        if isinstance(c, dict))
    actions = "\n".join(f"- {json.dumps(a, sort_keys=True)}" for a in result.get("actions") or [])
    body = (f"TASK: {card.ref}\nOwner: {owner.name}\nDone when: {owner.done_when}\n"
            f"\n# Request\n{render_evidence(request)}{clarifications(answers)}\n\n"
            f"# Result from {owner.name}\n{result.get('artifact', '')}\n"
            f"Sources the owner cited:\n{sources or '- none'}\nProposed actions:\n{actions or '- none'}\n\n"
            + (f"# Proof\n{chr(10).join(proof)}\n\n" if proof else "")
            + f"# Live sources (fetched now)\n{render_evidence(live)}{playbook(owner_rules)}")
    return prompt(base, seat_block(checker, CHECK_CONTRACT), body)


def roster(seats: dict[str, Seat]) -> str:
    return "\n".join(f"{s.name} - {s.title}: {s.role}" for s in seats.values() if s.is_worker)


def route_prompt(base: str, chief: Seat, seats: dict[str, Seat], card_text: str, ref: str,
                 untrusted: bool) -> tuple[str, str]:
    block = seat_block(chief, ROUTE_CONTRACT, "# Team roster\n" + roster(seats))
    body = render_evidence([Evidence(f"request {ref}", card_text, untrusted)])
    return prompt(base, block, f"Route this request to exactly one seat from the roster.\n\n{body}")


def rule_prompt(base: str, ops: Seat, seat: str, correction: str, current: list[str]) -> tuple[str, str]:
    existing = "\n".join(f"- {r}" for r in current) or "- none"
    return prompt(base, seat_block(ops, RULE_CONTRACT),
                  f"A human corrected {seat}. Write the general rule for the {seat} playbook.\n\n"
                  f"Correction:\n{correction}\n\nCurrent {seat} playbook:\n{existing}")


def receipt_prompt(base: str, ops: Seat, stats: list[dict], routines: list[dict], now: str):
    cost = "\n".join(f"- {s['seat']}/{s['kind']}: {s['calls']} calls, {s['cost']:.4f} USD" for s in stats)
    runs = "\n".join(f"- {r['name']}: {r['runs']} runs, {r['skipped']} skipped (no change)" for r in routines)
    return prompt(base, seat_block(ops, RECEIPT_CONTRACT),
                  f"Friday receipt at {now}.\nModel cost by seat/kind:\n{cost}\nRoutines:\n{runs}")


def parse_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None
