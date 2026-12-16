"""The board: where work lives (not in a chat). SQLite, one file per team."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from .schema import Action, Usage

FMT = "%Y-%m-%d %H:%M"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cards(
  ref TEXT PRIMARY KEY, text TEXT, source TEXT, owner TEXT, status TEXT, rung TEXT,
  attempts INTEGER DEFAULT 0, blocked_reason TEXT DEFAULT '', artifact TEXT DEFAULT '',
  result_json TEXT DEFAULT '', feedback TEXT DEFAULT '', background INTEGER DEFAULT 0,
  untrusted INTEGER DEFAULT 1, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS handoffs(
  id INTEGER PRIMARY KEY, ref TEXT, from_seat TEXT, to_seat TEXT, objective TEXT,
  artifacts TEXT, decisions TEXT, open_questions TEXT, next_gate TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS approvals(
  id INTEGER PRIMARY KEY, ref TEXT, action TEXT, status TEXT, background INTEGER,
  requested TEXT, decided TEXT);
CREATE TABLE IF NOT EXISTS executed(id INTEGER PRIMARY KEY, ref TEXT, action TEXT, at TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY, at TEXT, seat TEXT, kind TEXT, ref TEXT, model TEXT,
  input INTEGER, cached INTEGER, cache_write INTEGER, output INTEGER, cost REAL);
CREATE TABLE IF NOT EXISTS playbook(id INTEGER PRIMARY KEY, seat TEXT, rule TEXT, source TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS routine_state(
  name TEXT PRIMARY KEY, fingerprint TEXT, last_run TEXT, runs INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY, at TEXT, seat TEXT, text TEXT);
"""


def ts(d: datetime) -> str:
    return d.strftime(FMT)


def parse_ts(s: str | None) -> datetime | None:
    return datetime.strptime(s, FMT) if s else None


@dataclass
class Card:
    ref: str
    text: str
    source: str
    owner: str
    status: str
    rung: str
    attempts: int
    blocked_reason: str
    artifact: str
    result_json: str
    feedback: str
    background: bool
    untrusted: bool
    created: datetime
    updated: datetime

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Card":
        return cls(
            r["ref"], r["text"], r["source"], r["owner"], r["status"], r["rung"], r["attempts"],
            r["blocked_reason"], r["artifact"], r["result_json"], r["feedback"], bool(r["background"]),
            bool(r["untrusted"]), parse_ts(r["created"]), parse_ts(r["updated"]),
        )


class Board:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # cards -----------------------------------------------------------------
    def add_card(self, ref: str, text: str, source: str, owner: str, rung: str, at: datetime,
                 untrusted: bool, background: bool = False) -> Card:
        with self.db:
            self.db.execute(
                "INSERT INTO cards(ref,text,source,owner,status,rung,background,untrusted,created,updated)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ref, text, source, owner, "Todo", rung, int(background), int(untrusted), ts(at), ts(at)),
            )
        return self.get(ref)

    def get(self, ref: str) -> Card | None:
        r = self.db.execute("SELECT * FROM cards WHERE ref=?", (ref,)).fetchone()
        return Card.from_row(r) if r else None

    def update(self, ref: str, **fields) -> None:
        if not fields:
            return
        vals = [ts(v) if isinstance(v, datetime) else int(v) if isinstance(v, bool) else v for v in fields.values()]
        cols = ",".join(f"{k}=?" for k in fields)
        with self.db:
            self.db.execute(f"UPDATE cards SET {cols} WHERE ref=?", (*vals, ref))

    def cards(self, status: str | None = None, owner: str | None = None, open_only: bool = False) -> list[Card]:
        q, args = "SELECT * FROM cards WHERE 1=1", []
        if status:
            q += " AND status=?"
            args.append(status)
        if owner:
            q += " AND owner=?"
            args.append(owner)
        if open_only:
            q += " AND status!='Done'"
        return [Card.from_row(r) for r in self.db.execute(q + " ORDER BY created, ref", args)]

    def next_ref(self, prefix: str) -> str:
        n = self.db.execute("SELECT COUNT(*) FROM cards WHERE ref LIKE ?", (prefix + "-%",)).fetchone()[0]
        return f"{prefix}-{n + 1}"

    def fingerprint(self) -> str:
        rows = self.db.execute(
            "SELECT ref,status,updated FROM cards WHERE status!='Done' ORDER BY ref").fetchall()
        return hashlib.sha1(repr([tuple(r) for r in rows]).encode()).hexdigest()[:16]

    # handoffs / approvals / execution ---------------------------------------
    def add_handoff(self, ref: str, frm: str, to: str, objective: str, artifacts: str = "",
                    decisions: str = "", open_questions: str = "", next_gate: str = "", at: datetime | None = None):
        with self.db:
            self.db.execute(
                "INSERT INTO handoffs(ref,from_seat,to_seat,objective,artifacts,decisions,open_questions,next_gate,at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (ref, frm, to, objective, artifacts, decisions, open_questions, next_gate, ts(at) if at else ""),
            )

    def human_answers(self, ref: str) -> list[tuple[str, str]]:
        """(question, answer) pairs the human gave on this card, oldest first."""
        return [(r[0], r[1]) for r in self.db.execute(
            "SELECT objective, decisions FROM handoffs WHERE ref=? AND from_seat='human' ORDER BY id", (ref,))]

    def add_approval(self, ref: str, action: Action, background: bool, at: datetime) -> int:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO approvals(ref,action,status,background,requested) VALUES(?,?,?,?,?)",
                (ref, json.dumps(action.to_dict(), sort_keys=True), "pending", int(background), ts(at)),
            )
        return cur.lastrowid

    def _approval(self, r: sqlite3.Row) -> dict:
        return {"id": r["id"], "ref": r["ref"], "action": json.loads(r["action"]), "status": r["status"],
                "background": bool(r["background"]), "requested": parse_ts(r["requested"]),
                "decided": parse_ts(r["decided"])}

    def approval(self, approval_id: int) -> dict | None:
        r = self.db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        return self._approval(r) if r else None

    def approvals(self, status: str | None = "pending", ref: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM approvals WHERE 1=1", []
        if status:
            q += " AND status=?"
            args.append(status)
        if ref:
            q += " AND ref=?"
            args.append(ref)
        return [self._approval(r) for r in self.db.execute(q + " ORDER BY id", args)]

    def set_approval(self, approval_id: int, status: str, at: datetime) -> None:
        with self.db:
            self.db.execute("UPDATE approvals SET status=?, decided=? WHERE id=?", (status, ts(at), approval_id))

    def add_executed(self, ref: str, action: Action, at: datetime, result: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO executed(ref,action,at,result) VALUES(?,?,?,?)",
                            (ref, json.dumps(action.to_dict(), sort_keys=True), ts(at), result))

    # cost ledger ------------------------------------------------------------
    def log_usage(self, at: datetime, seat: str, kind: str, ref: str, model: str, u: Usage) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO ledger(at,seat,kind,ref,model,input,cached,cache_write,output,cost)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ts(at), seat, kind, ref, model, u.input, u.cached, u.cache_write, u.output, u.cost),
            )

    def ledger_stats(self, since: datetime | None = None) -> list[dict]:
        q = ("SELECT seat, kind, COUNT(*) calls, SUM(input) input, SUM(cached) cached,"
             " SUM(cache_write) cache_write, SUM(output) output, SUM(cost) cost FROM ledger")
        args = []
        if since:
            q += " WHERE at>=?"
            args.append(ts(since))
        q += " GROUP BY seat, kind ORDER BY cost DESC, seat, kind"
        return [dict(r) for r in self.db.execute(q, args)]

    # playbook (rules, never stories) -----------------------------------------
    def playbook(self, seat: str) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT rule FROM playbook WHERE seat=? ORDER BY id", (seat,))]

    def add_rule(self, seat: str, rule: str, source: str, at: datetime) -> None:
        with self.db:
            self.db.execute("INSERT INTO playbook(seat,rule,source,at) VALUES(?,?,?,?)", (seat, rule, source, ts(at)))

    # routines ---------------------------------------------------------------
    def routine_state(self, name: str) -> dict:
        r = self.db.execute("SELECT * FROM routine_state WHERE name=?", (name,)).fetchone()
        if not r:
            return {"name": name, "fingerprint": None, "last_run": None, "runs": 0, "skipped": 0}
        return {"name": name, "fingerprint": r["fingerprint"], "last_run": parse_ts(r["last_run"]),
                "runs": r["runs"], "skipped": r["skipped"]}

    def routine_mark(self, name: str, at: datetime, fingerprint: str | None, ran: bool) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO routine_state(name,fingerprint,last_run,runs,skipped) VALUES(?,?,?,?,?)"
                " ON CONFLICT(name) DO UPDATE SET fingerprint=excluded.fingerprint, last_run=excluded.last_run,"
                " runs=runs+excluded.runs, skipped=skipped+excluded.skipped",
                (name, fingerprint, ts(at), int(ran), int(not ran)),
            )

    def routine_states(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM routine_state ORDER BY name")]

    # messages to the human --------------------------------------------------
    def notify(self, at: datetime, seat: str, text: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO outbox(at,seat,text) VALUES(?,?,?)", (ts(at), seat, text))

    def outbox(self, since_id: int = 0) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM outbox WHERE id>? ORDER BY id", (since_id,))]
