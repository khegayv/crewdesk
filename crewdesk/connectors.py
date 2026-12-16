"""Connectors (live sources) and fetchers (what a seat sees on its card).

"Fetch, never remember": every wake-up re-reads live values through a connector.
A connector a team does not have raises AccessDenied: a missing login is a wall, a rule is a wish.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .schema import Evidence

WORD = re.compile(r"[^\W_]+")  # letters and digits in any script


class ConnectorError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class AccessDenied(ConnectorError):
    pass


@dataclass
class Fetcher:
    """Config-driven evidence source: `call` a connector method, per ID found by `pattern`,
    only `when` the card text matches; `query = true` passes the card text; `args` passes fixed,
    trusted arguments (e.g. a seat's own policy query) so untrusted card text cannot steer the lookup."""

    name: str
    call: str
    pattern: str = ""
    when: str = ""
    query: bool = False
    untrusted: bool = False
    args: list = field(default_factory=list)
    kwargs: dict = field(default_factory=dict)

    def run(self, connectors, text: str) -> list[Evidence]:
        if self.when and not re.search(self.when, text):
            return []
        if self.pattern:
            ids = list(dict.fromkeys(m.group(0) for m in re.finditer(self.pattern, text)))
            calls = [((i,), f"{self.name} {i}") for i in ids]
        elif self.args:
            calls = [(tuple(self.args), self.name)]
        else:
            calls = [((text,) if self.query else (), self.name)]
        out: list[Evidence] = []
        for args, label in calls:
            try:
                result = getattr(connectors, self.call)(*args, **self.kwargs)
            except AccessDenied as e:
                out.append(Evidence("access", f"ACCESS DENIED ({self.name}): {e}"))
                continue
            except ConnectorError as e:
                out.append(Evidence("error", f"ERROR {label}: {e}", retryable=e.retryable))
                continue
            items = result if isinstance(result, list) else [result]
            for item in items:
                if isinstance(item, tuple):
                    out.append(Evidence(f"{self.name} {item[0]}", str(item[1]), self.untrusted))
                else:
                    out.append(Evidence(label, str(item), self.untrusted))
        return out


def load_fetchers(cfg: dict) -> dict[str, Fetcher]:
    fetchers = {}
    for name, spec in cfg.items():
        spec = dict(spec)
        base = {k: spec.pop(k) for k in ("call", "pattern", "when", "query", "untrusted", "args") if k in spec}
        fetchers[name] = Fetcher(name=name, kwargs=spec, **base)
    return fetchers


class LocalConnectors:
    """Connectors for a real team directory: docs/ search, a workspace, a verify command.

    Approved external actions are *released* to outbox/released.jsonl for a human or a
    dedicated script to perform; nothing leaves the machine from here.
    """

    def __init__(self, root: Path, cfg: dict):
        self.root = Path(root)
        self.docs = self.root / cfg.get("docs", "docs")
        ws = cfg.get("workspace")
        self.workspace = Path(ws).resolve() if ws else None
        self.verify_cmd = cfg.get("verify_cmd", "")

    def search_docs(self, query: str, k: int = 2) -> list[tuple[str, str]]:
        words = {w for w in WORD.findall(query.lower()) if len(w) >= 4}
        scored = []
        for path in sorted(self.docs.glob("*.md")):
            text = path.read_text("utf-8")[:4000]
            low = text.lower()
            score = sum(1 for w in words if w in low)
            if score:
                scored.append((-score, path.stem, text))
        return [(name, text) for _, name, text in sorted(scored)[:k]]

    def read_file(self, path: str) -> str:
        if not self.workspace:
            raise AccessDenied("no workspace configured")
        target = (self.workspace / path).resolve()
        if self.workspace not in target.parents and target != self.workspace:
            raise AccessDenied(f"{path} is outside the workspace")
        if not target.is_file():
            raise ConnectorError(f"{path}: not found")
        return f"{path}:\n" + target.read_text("utf-8", errors="replace")[:6000]

    def repo_head(self) -> str:
        if not self.workspace:
            return ""
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.workspace, capture_output=True, text=True)
        return out.stdout.strip()

    def run_verify(self, artifact: str) -> tuple[bool, str]:
        if not self.verify_cmd or not self.workspace:
            return False, "verify: no verify command configured"
        out = subprocess.run(self.verify_cmd, cwd=self.workspace, shell=True, capture_output=True, text=True,
                             timeout=900)
        tail = "\n".join((out.stdout + out.stderr).strip().splitlines()[-20:])
        return out.returncode == 0, f"verify: {'PASSED' if out.returncode == 0 else 'FAILED'}\n{tail}"

    def execute(self, action: dict, ref: str) -> str:
        outdir = self.root / "outbox"
        outdir.mkdir(exist_ok=True)
        with (outdir / "released.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "ref": ref, **action},
                               ensure_ascii=False) + "\n")
        return "released"

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def denied(*_args, **_kwargs):
            raise AccessDenied(f"connector '{name}' is not configured for this team")

        return denied
