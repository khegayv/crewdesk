"""The orchestrator: front door, board, clock, gate, memory.

    CHIEF       routes (script first), never builds
    OPS         sweep, standup, playbook, Friday receipt; never does the work
    CHECKER     own context, passes only work that comes with proof
    SPECIALIST  one domain, its own fetchers and checklist
    MISC        everything without an owner

Each wake-up is one model call with a fresh card-sized context; state lives on the board.
"""
from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .board import Board, Card, ts
from .connectors import load_fetchers
from .context import check_prompt, parse_json, receipt_prompt, route_prompt, rule_prompt, work_prompt
from .gate import Gate
from .providers import ProviderError
from .router import keyword_route
from .schema import Action, Event, Evidence, LLMRequest
from .seats import Seat, load_base, load_seats

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
RETRYABLE = "retryable:"
QUESTION = "question:"


@dataclass
class Routine:
    name: str
    seat: str
    kind: str  # sweep | audit | standup | brief | receipt
    every_minutes: int = 0
    at: str = ""  # HH:MM, once a day at the first tick at or after it
    days: list[str] = field(default_factory=lambda: list(DAYS))
    precheck: str = ""  # board | repo_head | needs_human; empty = always run
    fetch: list[str] = field(default_factory=list)
    review: bool = True
    verify: bool = True
    text: str = ""

    def due(self, now: datetime, last_run: datetime | None) -> bool:
        if DAYS[now.weekday()] not in self.days:
            return False
        if self.every_minutes:
            return last_run is None or now - last_run >= timedelta(minutes=self.every_minutes)
        if now.strftime("%H:%M") < self.at:
            return False
        return last_run is None or last_run.date() < now.date() or last_run.strftime("%H:%M") < self.at


class Team:
    def __init__(self, root: Path, provider, connectors, board: Board, config: dict | None = None):
        self.root = Path(root)
        cfg = config if config is not None else tomllib.loads((self.root / "team.toml").read_text("utf-8"))
        t = cfg.get("team", {})
        self.seats: dict[str, Seat] = load_seats(self.root / "seats")
        self.base = load_base(self.root / "seats")
        self.chief = t.get("chief", "CHIEF")
        self.ops = t.get("ops", "OPS")
        self.checker = t.get("checker", "CHECKER")
        self.default_owner = t.get("default_owner", "MISC")
        self.max_failures = int(t.get("max_failures", 2))
        self.max_questions = int(t.get("max_questions", 2))
        self.approval_ttl = timedelta(minutes=int(t.get("approval_ttl_minutes", 10)))
        self.default_model = t.get("default_model", "anthropic/claude-opus-5-5")
        self.gate = Gate(cfg.get("gate", {}).get("allow", []))
        self.fetchers = load_fetchers(cfg.get("fetchers", {}))
        self.routines = [Routine(**r) for r in cfg.get("routines", [])]
        self.provider = provider
        self.connectors = connectors
        self.board = board
        self.now = datetime.now().replace(second=0, microsecond=0)

    # ------------------------------------------------------------------ intake
    def submit(self, ev: Event) -> Card:
        """A ticket, an issue or a human message enters through the front door."""
        owner = self._route(ev)
        return self.board.add_card(ev.ref, ev.text, ev.source, owner, self.seats[owner].rung, ev.at, ev.untrusted)

    def correct(self, ref: str, seat: str, text: str) -> str:
        """A human correction becomes a general playbook rule (OPS writes it, the story is dropped)."""
        ops = self.seats[self.ops]
        system, user = rule_prompt(self.base, ops, seat, text, self.board.playbook(seat))
        try:
            res = self._call(ops, "rule", system, user, ref) or {}
        except ProviderError as e:
            res = {}
            self.board.notify(self.now, self.ops, f"Could not write the {seat} rule from {ref} ({e}); send it again")
        rule = str(res.get("rule", "")).strip()
        if rule:
            self.board.add_rule(seat, rule, ref, self.now)
            self.board.notify(self.now, self.ops, f"Playbook {seat}: added rule: {rule}")
        return rule

    def _route(self, ev: Event) -> str:
        for seat in self.seats.values():
            if ev.source in seat.sources:
                return seat.name
        workers = [s for s in self.seats.values() if s.is_worker]
        owner = keyword_route(ev.text, workers, self.default_owner)
        if owner:
            return owner
        chief = self.seats[self.chief]
        system, user = route_prompt(self.base, chief, self.seats, ev.text, ev.ref, ev.untrusted)
        try:
            res = self._call(chief, "route", system, user, ev.ref) or {}
        except ProviderError:
            res = {}  # the default owner takes it rather than losing the request
        owner = str(res.get("owner", "")).strip().upper()
        return owner if owner in self.seats and self.seats[owner].is_worker else self.default_owner

    # ------------------------------------------------------------------- clock
    def tick(self, now: datetime | None = None) -> None:
        self.now = (now or datetime.now()).replace(second=0, microsecond=0)
        self._expire_approvals()
        self._run_routines()
        self.process()

    def process(self) -> None:
        while todo := self.board.cards(status="Todo"):
            for card in todo:
                self._run_card(card)

    # -------------------------------------------------------------- the work
    def _call(self, seat: Seat, kind: str, system: str, user: str, ref: str) -> dict | None:
        req = LLMRequest(seat=seat.name, kind=kind, system=system, user=user, ref=ref,
                         model=seat.model or self.default_model, tools=list(seat.tools), thinking=seat.thinking)
        resp = self.provider.complete(req)
        self.board.log_usage(self.now, seat.name, kind, ref, resp.model, resp.usage)
        return parse_json(resp.text)

    def _fetch(self, names: list[str], card: Card, seat: Seat) -> list[Evidence]:
        out: list[Evidence] = []
        for name in names:
            if name == "now":
                out.append(Evidence("clock", f"Now: {self.now:%Y-%m-%d %H:%M} ({DAYS[self.now.weekday()]})"))
            elif name == "event":
                out.append(Evidence(f"{card.source} {card.ref}", card.text, card.untrusted))
            else:
                out.extend(self.fetchers[name].run(self.connectors, card.text))
        return out

    def _run_card(self, card: Card, routine: Routine | None = None) -> None:
        self.board.update(card.ref, status="Working", updated=self.now)
        try:
            self._work_loop(card, routine)
        except ProviderError as e:  # transport/gateway trouble is transient: the sweep retries the card
            self._block(card, f"{RETRYABLE} model call failed: {e}", notify=False)

    def _work_loop(self, card: Card, routine: Routine | None) -> None:
        seat = self.seats[card.owner]
        fetch = routine.fetch if routine and routine.fetch else seat.fetch
        verify = seat.verify if not routine or routine.verify else ""
        review = (not routine or routine.review) and not (verify and seat.review == "verify")
        feedback, failures = card.feedback, 0
        while True:
            evidence = self._fetch(fetch, card, seat)
            transient = [e for e in evidence if e.retryable]
            if transient:
                return self._block(card, f"{RETRYABLE} {transient[0].text}", notify=False)
            answers = self.board.human_answers(card.ref)
            system, user = work_prompt(self.base, seat, self.board.playbook(seat.name), card, evidence, answers,
                                       feedback)
            self.board.update(card.ref, attempts=card.attempts + failures + 1)
            res = self._call(seat, "work", system, user, card.ref)
            if res is None:
                return self._block(card, "model output was not valid JSON")
            if res.get("status") == "blocked":
                return self._block(card, str(res.get("blocked_reason") or "blocked by owner"))
            if res.get("status") == "needs_human":
                question = str(res.get("question") or res.get("blocked_reason") or "").strip()
                if len(answers) >= self.max_questions:  # more questions will not help
                    return self._block(card, f"asked {len(answers) + 1} questions without resolving it: {question}")
                return self._ask(card, question)
            proof: list[str] = []
            if verify:
                ok, out = getattr(self.connectors, verify)(str(res.get("artifact", "")))
                proof.append(out)
                if not ok:
                    failures += 1
                    if failures >= self.max_failures:
                        return self._block(card, f"verify failed {failures}x: {out}")
                    feedback = f"FAILED: verify\nSAW: {out}\nFIX: change the patch until verify passes"
                    self.board.add_handoff(card.ref, "verify", seat.name, "make verify pass", out, at=self.now)
                    continue
            if review:
                verdict = self._review(card, seat, res, proof, fetch)
                if verdict.get("verdict") != "PASS":
                    failures += 1
                    block = (f"FAILED: {verdict.get('failed', '')}\nSAW: {verdict.get('saw', '')}\n"
                             f"FIX: {verdict.get('fix', '')}")
                    self.board.add_handoff(card.ref, self.checker, seat.name, "fix review findings", block,
                                           at=self.now)
                    if failures >= self.max_failures:
                        return self._block(card, f"failed review {failures}x: {verdict.get('failed', '')}")
                    feedback = block
                    continue
            return self._finish(card, seat, res)

    def _review(self, card: Card, owner: Seat, res: dict, proof: list[str], fetch: list[str]) -> dict:
        checker = self.seats[self.checker]
        evidence = self._fetch(fetch, card, owner)  # live, re-fetched in the checker's own context
        system, user = check_prompt(self.base, checker, owner, self.board.playbook(owner.name), card, res, proof,
                                    evidence, self.board.human_answers(card.ref))
        return self._call(checker, "check", system, user, card.ref) or {"verdict": "FAIL", "failed": "no verdict"}

    def _finish(self, card: Card, seat: Seat, res: dict) -> None:
        artifact = str(res.get("artifact", ""))
        parked = 0
        for raw in res.get("actions") or []:
            if not isinstance(raw, dict) or not raw.get("type"):
                continue
            action = Action.from_dict(raw)
            if self.gate.needs_approval(action):
                self.board.add_approval(card.ref, action, card.background, self.now)
                parked += 1
            else:
                self._execute(card.ref, action)
        self.board.update(card.ref, status="Ready for Review" if parked else "Done", artifact=artifact,
                          result_json=json.dumps(res, ensure_ascii=False, sort_keys=True), feedback="",
                          blocked_reason="", updated=self.now)
        if card.source == "human":
            self.board.notify(self.now, seat.name, f"{card.ref} done:\n{artifact}")
        if parked and not card.background:
            self.board.notify(self.now, self.chief, f"{card.ref}: {parked} action(s) waiting for your approval")

    def _block(self, card: Card, reason: str, notify: bool = True) -> None:
        self.board.update(card.ref, status="Blocked", blocked_reason=reason, updated=self.now)
        if notify:
            self.board.notify(self.now, self.chief, f"BLOCKED {card.ref} ({card.owner}): {reason}")

    # ------------------------------------------------------- questions to the human
    def _ask(self, card: Card, question: str) -> None:
        """Not a failure: the request leaves open something only the human can decide."""
        question = question or "the owner needs a decision but did not say which"
        self.board.update(card.ref, status="Blocked", blocked_reason=f"{QUESTION} {question}", updated=self.now)
        self.board.notify(self.now, self.chief, f"QUESTION {card.ref} ({card.owner}): {question}")

    def pending_questions(self) -> list[tuple[str, str]]:
        return [(c.ref, c.blocked_reason[len(QUESTION):].strip()) for c in self.board.cards(status="Blocked")
                if c.blocked_reason.startswith(QUESTION)]

    def answer(self, ref: str, text: str) -> bool:
        """The human's answer goes back to the owner (and later to the checker) as part of the request."""
        card = self.board.get(ref)
        if not card or card.status != "Blocked" or not card.blocked_reason.startswith(QUESTION):
            return False
        question = card.blocked_reason[len(QUESTION):].strip()
        self.board.add_handoff(ref, "human", card.owner, question, decisions=text, at=self.now)
        self.board.update(ref, status="Todo", blocked_reason="", updated=self.now)
        return True

    def _execute(self, ref: str, action: Action) -> None:
        result = self.connectors.execute(action.to_dict(), ref)
        self.board.add_executed(ref, action, self.now, str(result))

    # --------------------------------------------------------------- the gate
    def pending_approvals(self) -> list[dict]:
        return self.board.approvals("pending")

    def decide(self, approval_id: int, approve: bool) -> bool:
        ap = self.board.approval(approval_id)
        if not ap or ap["status"] != "pending":
            return False
        if approve:
            self._execute(ap["ref"], Action.from_dict(ap["action"]))
        self.board.set_approval(approval_id, "approved" if approve else "rejected", self.now)
        card = self.board.get(ap["ref"])
        if card and card.status == "Ready for Review" and not self.board.approvals("pending", ref=card.ref):
            self.board.update(card.ref, status="Done", updated=self.now)
        return True

    def _expire_approvals(self) -> None:
        for ap in self.board.approvals("pending"):
            if ap["background"] and self.now - ap["requested"] >= self.approval_ttl:
                self.board.set_approval(ap["id"], "expired", self.now)
                a = ap["action"]
                self.board.update(ap["ref"], status="Blocked", updated=self.now,
                                  blocked_reason=f"approval expired: {a['type']} {a['target']} (stopped at draft)")

    # -------------------------------------------------------------- routines
    def _run_routines(self) -> None:
        for r in self.routines:
            state = self.board.routine_state(r.name)
            if not r.due(self.now, state["last_run"]):
                continue
            if r.precheck:
                fp = self._precheck(r.precheck)
                if fp is None or fp == state["fingerprint"]:
                    self.board.routine_mark(r.name, self.now, state["fingerprint"] if fp is None else fp, ran=False)
                    continue
            getattr(self, f"_routine_{r.kind}")(r)
            self.board.routine_mark(r.name, self.now, self._precheck(r.precheck) if r.precheck else None, ran=True)

    def _precheck(self, kind: str) -> str | None:
        if kind == "board":
            return self.board.fingerprint() if self.board.cards(open_only=True) else None
        if kind == "repo_head":
            return self.connectors.repo_head() or None
        if kind == "needs_human":
            items = self._needs_human()
            return hashlib.sha1("\n".join(items).encode()).hexdigest()[:16] if items else None
        if kind == "stale":
            refs = [c.ref for c in self._stale()]
            return hashlib.sha1("\n".join(refs).encode()).hexdigest()[:16] if refs else None
        raise ValueError(f"unknown precheck {kind}")

    def _needs_human(self) -> list[str]:
        items = [f"approve {a['action']['type']} {a['action']['target']} for {a['ref']}"
                 for a in self.board.approvals("pending")]
        items += [f"answer {ref}: {q}" for ref, q in self.pending_questions()]
        items += [f"{c.ref} blocked: {c.blocked_reason}" for c in self.board.cards(status="Blocked")
                  if not c.blocked_reason.startswith(QUESTION)]
        return items

    def _routine_sweep(self, r: Routine) -> None:
        """Script, not a model call: cards parked on a transient connector error go back to Todo.
        Real blockers were already sent to the human when they happened."""
        for card in self.board.cards(status="Blocked"):
            if card.blocked_reason.startswith(RETRYABLE):
                self.board.update(card.ref, status="Todo", blocked_reason="", updated=self.now)

    def _routine_audit(self, r: Routine) -> None:
        ref = f"{r.name.upper()}-{self.now:%Y%m%d}"
        if self.board.get(ref):
            return
        text = r.text or f"{r.name} at {ts(self.now)}"
        card = self.board.add_card(ref, text, "routine", r.seat, self.seats[r.seat].rung, self.now, False,
                                   background=True)
        self._run_card(card, routine=r)

    def _routine_standup(self, r: Routine) -> None:
        """Script: every seat already reads its playbook on each wake-up, so the 1:1 only has to
        surface cards that stopped moving for a day."""
        lines = [f"{c.ref} ({c.owner}) {c.status} since {ts(c.updated)}: {c.blocked_reason or 'no progress'}"
                 for c in self._stale()]
        if lines:
            self.board.notify(self.now, r.seat, "Standup, stuck for a day:\n" + "\n".join(lines))

    def _stale(self) -> list[Card]:
        cutoff = self.now - timedelta(days=1)
        return [c for c in self.board.cards(open_only=True) if c.updated <= cutoff]

    def _routine_brief(self, r: Routine) -> None:
        """Template, not a model call: the brief is a list of what waits on the human, five lines max."""
        items = self._needs_human()
        lines = items[:4] + ([f"... and {len(items) - 4} more on the board"] if len(items) > 4 else [])
        self.board.notify(self.now, r.seat, f"Morning brief, {len(items)} item(s) need you:\n" + "\n".join(lines))

    def _routine_receipt(self, r: Routine) -> None:
        ops = self.seats[r.seat]
        stats = self.board.ledger_stats(self.now - timedelta(days=7))
        system, user = receipt_prompt(self.base, ops, stats, self.board.routine_states(), ts(self.now))
        try:
            res = self._call(ops, "receipt", system, user, r.name) or {}
        except ProviderError:
            res = {}  # the numbers still go out
        total = sum(s["cost"] or 0 for s in stats)
        recs = "\n".join(f"- {x}" for x in res.get("recommendations") or [])
        self.board.notify(self.now, ops.name, f"Friday receipt: {total:.4f} USD this week\n{recs}")


def load_team(root: Path, provider=None, connectors=None, board: Board | None = None) -> Team:
    """Wire a team directory for real use: providers and connectors from team.toml."""
    from .connectors import LocalConnectors
    from .providers import make_provider

    root = Path(root)
    cfg = tomllib.loads((root / "team.toml").read_text("utf-8"))
    provider = provider or make_provider(cfg.get("providers", {}))
    connectors = connectors or LocalConnectors(root, cfg.get("connectors", {}))
    board = board or Board(str(root / "board.sqlite"))
    return Team(root, provider, connectors, board, cfg)
