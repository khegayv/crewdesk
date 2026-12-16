"""Seats: one Markdown file per bot. Frontmatter is configuration, the body is the job posting."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("chief", "ops", "checker", "specialist", "misc")


@dataclass
class Seat:
    name: str
    title: str
    kind: str
    description: str
    role: str = ""
    model: str = ""
    thinking: str = ""
    rung: str = "draft"
    keywords: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    fetch: list[str] = field(default_factory=list)
    verify: str = ""
    review: str = "model"  # model: CHECKER reviews; verify: a passing verify is the review
    tools: list[str] = field(default_factory=list)

    @property
    def done_when(self) -> str:
        for line in self.description.splitlines():
            if line.upper().startswith("DONE WHEN:"):
                return line.split(":", 1)[1].strip()
        return ""

    @property
    def is_worker(self) -> bool:
        return self.kind in ("specialist", "misc")


def _value(raw: str):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        return [v.strip().strip("'\"") for v in raw[1:-1].split(",") if v.strip()]
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    return raw.strip("'\"")


def parse_frontmatter(text: str) -> tuple[dict, str]:
    text = text.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text.strip()
    _, head, body = text.split("---", 2)
    meta = {}
    for line in head.splitlines():
        if ":" in line and not line.lstrip().startswith("#"):
            k, v = line.split(":", 1)
            meta[k.strip()] = _value(v)
    return meta, body.strip()


def load_seats(seat_dir: Path) -> dict[str, Seat]:
    seats: dict[str, Seat] = {}
    for path in sorted(Path(seat_dir).glob("*.md")):
        if path.name.startswith("_"):
            continue
        meta, body = parse_frontmatter(path.read_text("utf-8"))
        known = {k: v for k, v in meta.items() if k in Seat.__dataclass_fields__ and k != "description"}
        seat = Seat(description=body, **known)
        if seat.kind not in KINDS:
            raise ValueError(f"{path.name}: kind must be one of {KINDS}")
        seat.keywords = [k.lower() for k in seat.keywords]
        seats[seat.name] = seat
    return seats


def load_base(seat_dir: Path) -> str:
    path = Path(seat_dir) / "_base.md"
    return path.read_text("utf-8").strip() if path.exists() else ""
