from __future__ import annotations

import io
import json
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import chess
import chess.pgn

from .analysis_store import AnalysisStore
from .classification import classify_cpl
from .engine import StockfishEngine


class GameAnalysisError(RuntimeError):
    """Raised when a stored game cannot be analyzed safely."""


def _score_cp(score: chess.engine.PovScore, color: chess.Color) -> int | None:
    """Return centipawns only when the engine score is not a mate score."""
    return score.pov(color).score()


def _score_mate(score: chess.engine.PovScore, color: chess.Color) -> int | None:
    return score.pov(color).mate()


def _format_eval(score: chess.engine.PovScore) -> str:
    white_score = score.pov(chess.WHITE)
    mate = white_score.mate()
    if mate is not None:
        return f"#{mate}"
    cp = white_score.score()
    return f"{(cp or 0) / 100:+.2f}"


def _summarize_side_moves(moves: list[dict[str, Any]]) -> dict[str, Any]:
    valid_cpls = [int(row["cpl"]) for row in moves if row.get("cpl") is not None]
    labels = Counter(row["classification"] for row in moves)
    names = ("Best", "Excellent", "Good", "Inaccuracy", "Mistake", "Blunder")
    return {
        "moves": len(moves),
        "cpl_moves_analyzed": len(valid_cpls),
        "mate_eval_count": sum(row["classification"] == "MateEval" for row in moves),
        "average_cpl": round(statistics.mean(valid_cpls), 2) if valid_cpls else None,
        "maximum_cpl": max(valid_cpls) if valid_cpls else None,
        "counts": {name: labels.get(name, 0) for name in names},
    }


def analyze_game(
    db: AnalysisStore,
    game: dict[str, Any],
    engine_path: Path,
    depth: int = 16,
    threads: int = 1,
    hash_mb: int = 256,
) -> dict[str, Any]:
    """Analyze every mainline ply, while reporting the account owner's side separately."""
    pgn_text = game.get("pgn")
    if not pgn_text:
        raise GameAnalysisError("This game has no PGN stored in SQLite.")
    if depth < 1 or depth > 99:
        raise ValueError("Analysis depth must be between 1 and 99.")
    my_color = str(game.get("my_color") or "").strip().title()
    if my_color not in {"White", "Black"}:
        raise GameAnalysisError(
            "The stored game has no valid My Color value; refusing to guess which side is BundleChess."
        )
    opponent_color = "Black" if my_color == "White" else "White"

    parsed = chess.pgn.read_game(io.StringIO(pgn_text))
    if parsed is None:
        raise GameAnalysisError("The stored PGN could not be parsed.")
    if parsed.errors:
        details = "; ".join(str(error) for error in parsed.errors[:3])
        raise GameAnalysisError(f"The stored PGN contains parsing errors: {details}")
    variant = parsed.headers.get("Variant", "Standard").strip().lower()
    if variant not in {"standard", "chess"}:
        raise GameAnalysisError(
            f"This first analyzer supports standard chess only; PGN Variant is {variant!r}."
        )
    nodes = list(parsed.mainline())
    if not nodes:
        raise GameAnalysisError("The PGN contains no moves to analyze.")

    run_id: int | None = None
    move_results: list[dict[str, Any]] = []
    node_total = 0
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with StockfishEngine(engine_path, threads=threads, hash_mb=hash_mb) as engine:
        engine_name = engine.name
        run_id = db.create_analysis_run(
            game_url=game["game_url"],
            engine=engine_name,
            engine_version=engine_name,
            depth=depth,
            threads=threads,
            hash_mb=hash_mb,
            started_at=started_at,
        )
        try:
            board = parsed.board()
            current_info = engine.analyse(board, depth)
            node_total += int(current_info.get("nodes", 0))

            for ply, pgn_node in enumerate(nodes, start=1):
                mover = board.turn
                mover_name = "White" if mover == chess.WHITE else "Black"
                board_before = board.copy()
                played_move = pgn_node.move
                played_san = board.san(played_move)
                before_score = current_info["score"]
                best_pv_moves = current_info.get("pv") or []
                best_move = best_pv_moves[0] if best_pv_moves else None
                best_san = board.san(best_move) if best_move is not None else None
                best_pv_san = board.variation_san(best_pv_moves) if best_pv_moves else ""

                board.push(played_move)
                after_info = engine.analyse(board, depth)
                node_total += int(after_info.get("nodes", 0))
                after_score = after_info["score"]

                before_mover_cp = _score_cp(before_score, mover)
                after_mover_cp = _score_cp(after_score, mover)

                # Mate scores are not centipawns. Never coerce them into CPL.
                if before_mover_cp is None or after_mover_cp is None:
                    cpl = None
                    classification = "MateEval"
                else:
                    cpl = max(0, before_mover_cp - after_mover_cp)
                    classification = classify_cpl(cpl)

                row = {
                    "analysis_id": run_id,
                    "ply": ply,
                    "move_number": (ply + 1) // 2,
                    "color": mover_name,
                    "san": played_san,
                    "fen_before": board_before.fen(),
                    "fen_after": board.fen(),
                    "best_move": best_san,
                    "best_pv": best_pv_san,
                    "score_before_cp": _score_cp(before_score, chess.WHITE),
                    "score_after_cp": _score_cp(after_score, chess.WHITE),
                    "score_before_mate": _score_mate(before_score, chess.WHITE),
                    "score_after_mate": _score_mate(after_score, chess.WHITE),
                    "cpl": cpl,
                    "classification": classification,
                    "depth": int(after_info.get("depth", depth)),
                    "nodes": int(after_info.get("nodes", 0)),
                }
                db.save_move_analysis(row)
                move_results.append(row)

                eval_tag = _format_eval(after_score)
                cpl_note = f"CPL {cpl}" if cpl is not None else "CPL N/A (mate score)"
                note = f"[%eval {eval_tag}] SF: {classification}; {cpl_note}; best {best_san or 'N/A'}"
                pgn_node.comment = f"{pgn_node.comment} | {note}" if pgn_node.comment else note
                current_info = after_info

            my_moves = [row for row in move_results if row["color"] == my_color]
            opponent_moves = [row for row in move_results if row["color"] == opponent_color]
            my_summary = _summarize_side_moves(my_moves)
            opponent_summary = _summarize_side_moves(opponent_moves)
            overall_summary = _summarize_side_moves(move_results)

            my_critical = sorted(
                (row for row in my_moves if row["cpl"] is not None),
                key=lambda item: item["cpl"],
                reverse=True,
            )[:10]
            opponent_critical = sorted(
                (row for row in opponent_moves if row["cpl"] is not None),
                key=lambda item: item["cpl"],
                reverse=True,
            )[:10]
            mate_positions = [
                {
                    "ply": row["ply"],
                    "move_number": row["move_number"],
                    "color": row["color"],
                    "san": row["san"],
                    "score_before_mate": row["score_before_mate"],
                    "score_after_mate": row["score_after_mate"],
                }
                for row in move_results
                if row["classification"] == "MateEval"
            ]

            # The standard Analysis fields are intentionally the account owner's figures.
            my_counts = my_summary["counts"]
            summary = {
                "game_url": game["game_url"],
                "white": parsed.headers.get("White", "White"),
                "black": parsed.headers.get("Black", "Black"),
                "result": parsed.headers.get("Result", "*"),
                "my_color": my_color,
                "opponent_color": opponent_color,
                "source": "Stockfish",
                "engine": engine_name,
                "engine_version": engine_name,
                "depth": depth,
                "threads": threads,
                "hash_mb": hash_mb,
                "positions_analyzed": len(move_results) + 1,
                "moves_analyzed": len(move_results),
                "cpl_moves_analyzed": my_summary["cpl_moves_analyzed"],
                "mate_eval_count": my_summary["mate_eval_count"],
                "nodes": node_total,
                "average_cpl": my_summary["average_cpl"],
                "maximum_cpl": my_summary["maximum_cpl"],
                "counts": my_counts,
                "my_side": my_summary,
                "opponent_side": opponent_summary,
                "overall": overall_summary,
                "critical_moves": my_critical,
                "opponent_critical_moves": opponent_critical,
                "mate_score_moves": mate_positions,
                "limitations": [
                    "The headline CPL and classification counts cover BundleChess's own side only; opponent and combined statistics are kept separately.",
                    "CPL is calculated only when both evaluations are centipawn scores; mate scores are reported separately and excluded from CPL.",
                    "Move labels use Chess.com Tracker's own CPL thresholds; they are not Chess.com Game Review labels.",
                    "Accuracy, Brilliant, Great, and Miss are not calculated.",
                    "Only the PGN mainline is analyzed; side variations are preserved but not evaluated.",
                ],
            }
            exporter = chess.pgn.StringExporter(headers=True, variations=True, comments=True)
            annotated_pgn = parsed.accept(exporter)
            db.complete_analysis_run(
                analysis_id=run_id,
                completed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                moves_analyzed=len(move_results),
                average_cpl=my_summary["average_cpl"],
                counts=my_counts,
                mate_eval_count=my_summary["mate_eval_count"],
                nodes=node_total,
                result_json=json.dumps(summary, ensure_ascii=False),
                annotated_pgn=annotated_pgn,
            )
            return {"analysis_id": run_id, **summary, "annotated_pgn": annotated_pgn}
        except Exception as exc:
            db.fail_analysis_run(run_id, str(exc))
            raise
