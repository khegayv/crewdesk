"""crewdesk CLI: one team directory = seats/ + team.toml + docs/ + board.sqlite.

    python -m crewdesk init  TEAM_DIR            copy the example team
    python -m crewdesk submit TEAM_DIR "text"    a human request through the front door
    python -m crewdesk run   TEAM_DIR            one clock tick: routines + all Todo cards
    python -m crewdesk board TEAM_DIR            the board
    python -m crewdesk approvals TEAM_DIR        parked irreversible actions
    python -m crewdesk approve|reject TEAM_DIR ID
    python -m crewdesk answer TEAM_DIR REF "text"   answer a seat's question; the card goes back to Todo
    python -m crewdesk outbox TEAM_DIR           messages for the human
    python -m crewdesk costs TEAM_DIR            ledger by seat/kind + routine runs

Schedule `run` with cron or Windows Task Scheduler every 15-30 minutes; prechecks keep idle
ticks free of model calls.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

from .schema import Event
from .team import load_team

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "product-team"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="crewdesk")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("init", "run", "board", "approvals", "outbox", "costs"):
        sub.add_parser(name).add_argument("team")
    s = sub.add_parser("submit")
    s.add_argument("team")
    s.add_argument("text")
    s.add_argument("--ref", default="")
    s.add_argument("--source", default="human")
    for name in ("approve", "reject"):
        a = sub.add_parser(name)
        a.add_argument("team")
        a.add_argument("id", type=int)
    q = sub.add_parser("answer")
    q.add_argument("team")
    q.add_argument("ref")
    q.add_argument("text")
    args = p.parse_args(argv)
    root = Path(args.team)

    if args.cmd == "init":
        if root.exists() and any(root.iterdir()):
            print(f"{root} is not empty", file=sys.stderr)
            return 1
        shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("board.sqlite", "outbox"))
        print(f"team created in {root}: edit seats/*.md and team.toml, put knowledge in docs/")
        return 0

    team = load_team(root)
    if args.cmd == "submit":
        ref = args.ref or team.board.next_ref("REQ")
        card = team.submit(Event(ref, args.text, args.source, datetime.now(), untrusted=args.source != "human"))
        print(f"{card.ref} -> {card.owner} (Todo)")
    elif args.cmd == "run":
        team.tick()
        for m in team.board.outbox():
            print(f"[{m['at']}] {m['seat']}: {m['text']}")
    elif args.cmd == "board":
        for c in team.board.cards():
            print(f"{c.ref:<16} {c.owner:<12} {c.status:<17} {c.blocked_reason}")
    elif args.cmd == "approvals":
        for a in team.pending_approvals():
            print(f"#{a['id']} {a['ref']}: {a['action']}")
        for ref, question in team.pending_questions():
            print(f"? {ref}: {question}")
    elif args.cmd == "answer":
        print("ok" if team.answer(args.ref, args.text) else "no open question on that card")
    elif args.cmd in ("approve", "reject"):
        team.tick()
        ok = team.decide(args.id, args.cmd == "approve")
        print("ok" if ok else "no such pending approval")
    elif args.cmd == "outbox":
        for m in team.board.outbox():
            print(f"[{m['at']}] {m['seat']}: {m['text']}")
    elif args.cmd == "costs":
        for s in team.board.ledger_stats():
            print(f"{s['seat']:<12} {s['kind']:<8} calls={s['calls']:<4} in={s['input']} cached={s['cached']} "
                  f"out={s['output']} cost={s['cost'] or 0:.4f}")
        for r in team.board.routine_states():
            print(f"routine {r['name']}: runs={r['runs']} skipped={r['skipped']} last={r['last_run']}")
    return 0
