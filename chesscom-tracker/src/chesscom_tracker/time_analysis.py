from __future__ import annotations

import io
import re
import statistics
from dataclasses import asdict, dataclass
from typing import Any

import chess
import chess.pgn


_CLOCK_RE = re.compile(r"\[%clk\s+([^\]]+)\]", re.IGNORECASE)
_EMT_RE = re.compile(r"\[%emt\s+([^\]]+)\]", re.IGNORECASE)
_SIMPLE_TC_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:\+(\d+(?:\.\d+)?))?$")


def is_time_analysis_eligible(time_class: str | None) -> bool:
    """Daily Chess is archived but excluded from meaningful per-move time analysis."""
    return (time_class or "").strip().lower() != "daily"


def _seconds(value: str) -> float | None:
    """Parse PGN clock values such as 1:23:45, 23:45, or 12.5."""
    value = value.strip()
    try:
        if ":" not in value:
            return float(value)
        parts = [float(part) for part in value.split(":")]
        if len(parts) == 2:
            minutes, seconds = parts
            return minutes * 60 + seconds
        if len(parts) == 3:
            hours, minutes, seconds = parts
            return hours * 3600 + minutes * 60 + seconds
    except ValueError:
        return None
    return None


def _time_control(value: str | None) -> tuple[float | None, float | None]:
    """Return base seconds and increment for simple Fischer controls only."""
    if not value or value == "-":
        return None, None
    match = _SIMPLE_TC_RE.fullmatch(value.strip())
    if not match:
        return None, None
    base = float(match.group(1))
    increment = float(match.group(2) or 0)
    return base, increment


@dataclass
class MoveTime:
    ply: int
    move_number: int
    color: str
    san: str
    elapsed_seconds: float | None
    remaining_seconds: float | None
    elapsed_source: str | None


def _side_summary(moves: list[MoveTime]) -> dict[str, Any]:
    elapsed = [m.elapsed_seconds for m in moves if m.elapsed_seconds is not None]
    remaining = [m.remaining_seconds for m in moves if m.remaining_seconds is not None]
    return {
        "moves": len(moves),
        "elapsed_moves": len(elapsed),
        "clock_moves": len(remaining),
        "total_elapsed_seconds": round(sum(elapsed), 3) if elapsed else None,
        "average_elapsed_seconds": round(statistics.mean(elapsed), 3) if elapsed else None,
        "median_elapsed_seconds": round(statistics.median(elapsed), 3) if elapsed else None,
        "max_elapsed_seconds": round(max(elapsed), 3) if elapsed else None,
        "min_remaining_seconds": round(min(remaining), 3) if remaining else None,
    }


def analyze_pgn_time(pgn_text: str) -> dict[str, Any]:
    """Analyze mainline move clocks from PGN [%clk] and [%emt] comments.

    [%emt] is preferred because it directly records elapsed time. If only
    [%clk] is present, elapsed time is derived for simple Fischer controls
    (base+increment). Multi-period controls are deliberately left uncalculated.
    """
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        return {
            "status": "invalid_pgn", "time_control": None, "initial_seconds": None,
            "increment_seconds": None, "white": _side_summary([]),
            "black": _side_summary([]), "move_times": [],
        }

    time_control = game.headers.get("TimeControl")
    initial, increment = _time_control(time_control)
    previous_clock: dict[str, float | None] = {"White": None, "Black": None}
    first_move_seen = {"White": False, "Black": False}
    rows: list[MoveTime] = []

    for ply, node in enumerate(game.mainline(), start=1):
        color = "White" if node.parent.board().turn == chess.WHITE else "Black"
        board = node.parent.board()
        san = board.san(node.move)
        clk_match = _CLOCK_RE.search(node.comment or "")
        emt_match = _EMT_RE.search(node.comment or "")
        remaining = _seconds(clk_match.group(1)) if clk_match else None
        elapsed = _seconds(emt_match.group(1)) if emt_match else None
        source = "emt" if elapsed is not None else None

        if elapsed is None and remaining is not None and increment is not None:
            prior = previous_clock[color]
            if prior is not None:
                candidate = prior + increment - remaining
                if candidate >= 0:
                    elapsed = candidate
                    source = "clk_delta"
            elif not first_move_seen[color] and initial is not None:
                candidate = initial + increment - remaining
                if candidate >= 0:
                    elapsed = candidate
                    source = "clk_initial"

        previous_clock[color] = remaining
        first_move_seen[color] = True
        rows.append(MoveTime(
            ply=ply,
            move_number=(ply + 1) // 2,
            color=color,
            san=san,
            elapsed_seconds=round(elapsed, 3) if elapsed is not None else None,
            remaining_seconds=round(remaining, 3) if remaining is not None else None,
            elapsed_source=source,
        ))

    white = [m for m in rows if m.color == "White"]
    black = [m for m in rows if m.color == "Black"]
    has_clock = any(m.remaining_seconds is not None for m in rows)
    has_emt = any(m.elapsed_source == "emt" for m in rows)
    has_elapsed = any(m.elapsed_seconds is not None for m in rows)
    status = "complete" if rows and all(m.elapsed_seconds is not None for m in rows) else (
        "partial" if has_clock or has_emt else "unavailable"
    )
    return {
        "status": status,
        "time_control": time_control,
        "initial_seconds": initial,
        "increment_seconds": increment,
        "white": _side_summary(white),
        "black": _side_summary(black),
        "move_times": [asdict(m) for m in rows],
        "elapsed_calculation": "PGN %emt preferred; otherwise derived from %clk when control permits",
        "has_elapsed_data": has_elapsed,
    }
