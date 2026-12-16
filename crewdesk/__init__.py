"""crewdesk: a team of role bots (Chief, Ops, Checker, Specialists, Misc) with a board, a clock,
an approval gate and a playbook. Seats run on Claude through OMP or on any OpenAI-compatible gateway."""
from .board import Board
from .schema import Action, Event, Evidence
from .team import Team, load_team

__all__ = ["Action", "Board", "Event", "Evidence", "Team", "load_team"]
