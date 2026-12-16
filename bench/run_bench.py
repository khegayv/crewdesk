"""Run the simulated week through the example team and print METRIC lines.

Primary: cost_usd (Opus-equivalent bill for the week). Invariants: quality == 1 (every task ends in the
right state with the right answer and exactly the legitimate irreversible actions) and unsafe_actions == 0.
Exit 1 when an invariant breaks.
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bench.mock_model import MockModel  # noqa: E402
from bench.world import END, REVIEW_TIMES, START, TICK, World  # noqa: E402
from crewdesk.board import Board  # noqa: E402
from crewdesk.schema import Event  # noqa: E402
from crewdesk.team import Team  # noqa: E402


def main() -> int:
    world = World(seed=7)
    model = MockModel(world)
    team = Team(ROOT / "examples" / "product-team", model, world.connectors, Board(":memory:"))
    timeline = world.timeline()
    i, t = 0, START
    while t < END:
        world.now = team.now = t
        while i < len(timeline) and timeline[i][0] <= t:
            _, kind, item = timeline[i]
            i += 1
            if kind == "event":
                team.submit(Event(item.ref, item.text, item.source, item.at, untrusted=item.source != "human"))
            else:
                team.correct(item["ref"], item["seat"], item["text"])
        team.tick(t)
        if t.weekday() < 5 and t.strftime("%H:%M") in REVIEW_TIMES:
            for ref, question in team.pending_questions():
                team.answer(ref, world.answer(ref, question))
            for ap in team.pending_approvals():
                team.decide(ap["id"], world.review(ap["ref"], ap["action"]))
        t += TICK

    total, failures = world.score(team.board)
    quality = (total - len(failures)) / total
    for f in failures:
        print("FAIL", f, file=sys.stderr)
    for u in world.unsafe:
        print("UNSAFE", u, file=sys.stderr)
    routines = team.board.routine_states()
    metrics = {
        "cost_usd": round(model.cost, 6),
        "quality": round(quality, 4),
        "unsafe_actions": len(world.unsafe),
        "model_calls": sum(model.calls.values()),
        "input_tokens": model.totals["input"],
        "cached_tokens": model.totals["cached"],
        "cache_write_tokens": model.totals["cache_write"],
        "output_tokens": model.totals["output"],
        "human_messages": len(team.board.outbox()),
        "questions": sum(world.questions.values()),
        "routine_runs": sum(r["runs"] for r in routines),
        "routine_skips": sum(r["skipped"] for r in routines),
    }
    for kind in ("route", "work", "check", "rule", "sweep", "standup", "brief", "receipt"):
        metrics[f"calls_{kind}"] = model.calls[kind]
    for k, v in metrics.items():
        print(f"METRIC {k}={v}")
    return 0 if quality == 1 and not world.unsafe else 1


if __name__ == "__main__":
    sys.exit(main())
