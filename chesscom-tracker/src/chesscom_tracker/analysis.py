from __future__ import annotations

import io
import json
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import chess
import chess.engine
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


def _format_eval(score: chess.engine.PovScore, color: chess.Color = chess.WHITE) -> str:
    value = score.pov(color)
    mate = value.mate()
    if mate is not None:
        return f"#{mate}"
    cp = value.score()
    return f"{(cp or 0) / 100:+.2f}"


def _format_stored_eval(cp: int | None, mate: int | None) -> str:
    if mate is not None:
        return f"#{mate}"
    return f"{(cp or 0) / 100:+.2f}"


def calculate_move_loss(
    best_score: chess.engine.PovScore,
    played_score: chess.engine.PovScore,
    mover: chess.Color,
) -> dict[str, Any]:
    """Compare candidate moves from the mover's POV without converting mate to CPL."""
    best_cp = _score_cp(best_score, mover)
    played_cp = _score_cp(played_score, mover)
    best_mate = _score_mate(best_score, mover)
    played_mate = _score_mate(played_score, mover)

    result: dict[str, Any] = {
        "best_score_cp": best_cp,
        "played_score_cp": played_cp,
        "best_score_mate": best_mate,
        "played_score_mate": played_mate,
        "cpl": None,
        "classification": "MateEval",
        "score_inversion": False,
    }

    # python-chess maps mate scores to a sortable value for comparison only.
    # This value is never presented as centipawns or included in CPL.
    best_order = best_score.pov(mover).score(mate_score=100000)
    played_order = played_score.pov(mover).score(mate_score=100000)
    if best_order is None or played_order is None:
        result["classification"] = "Unscored"
        return result

    if played_order > best_order:
        result["classification"] = "SearchInversion"
        result["score_inversion"] = True
        return result

    if best_mate is None and played_mate is None:
        cpl = max(0, int(best_cp) - int(played_cp))
        result["cpl"] = cpl
        result["classification"] = classify_cpl(cpl)
        return result

    if best_mate is None and played_mate is not None:
        # A centipawn best candidate followed by a move that allows the opponent
        # to force mate is a genuine mate blunder, not a generic mate evaluation.
        if played_mate < 0:
            result["classification"] = "MateBlunder"
        else:
            result["classification"] = "SearchInversion"
            result["score_inversion"] = True
        return result

    if best_mate is not None and played_mate is None:
        if best_mate > 0:
            result["classification"] = "MissedMate"
        else:
            # The restricted played-move search refuted an apparent forced loss.
            result["classification"] = "SearchInversion"
            result["score_inversion"] = True
        return result

    assert best_mate is not None and played_mate is not None
    if best_mate > 0 and played_mate < 0:
        result["classification"] = "MateBlunder"
    elif best_mate < 0 and played_mate > 0:
        result["classification"] = "SearchInversion"
        result["score_inversion"] = True
    elif best_mate == played_mate:
        result["classification"] = "MateEval"
    else:
        # Both candidates preserve the same forced-mate outcome, but the played
        # move changes the distance. A slower win or faster loss is a mate-distance loss.
        result["classification"] = "MateDistanceLoss"
    return result


def _summarize_side_moves(moves: list[dict[str, Any]]) -> dict[str, Any]:
    valid_cpls = [int(row["cpl"]) for row in moves if row.get("cpl") is not None]
    labels = Counter(row["classification"] for row in moves)
    names = (
        "Best", "Excellent", "Good", "Inaccuracy", "Mistake", "Blunder",
        "MateBlunder", "MissedMate", "MateDistanceLoss", "MateEval",
        "SearchInversion", "Unscored",
    )
    return {
        "moves": len(moves),
        "cpl_moves_analyzed": len(valid_cpls),
        "mate_eval_count": labels.get("MateEval", 0),
        "mate_blunder_count": labels.get("MateBlunder", 0),
        "missed_mate_count": labels.get("MissedMate", 0),
        "mate_distance_loss_count": labels.get("MateDistanceLoss", 0),
        "mate_related_count": sum(
            labels.get(name, 0)
            for name in ("MateEval", "MateBlunder", "MissedMate", "MateDistanceLoss")
        ),
        "score_inversion_count": labels.get("SearchInversion", 0),
        "unscored_count": labels.get("Unscored", 0),
        "average_cpl": round(statistics.mean(valid_cpls), 2) if valid_cpls else None,
        "median_cpl": round(statistics.median(valid_cpls), 2) if valid_cpls else None,
        "maximum_cpl": max(valid_cpls) if valid_cpls else None,
        "counts": {name: labels.get(name, 0) for name in names},
    }


def _move_comment(row: dict[str, Any]) -> str:
    eval_text = _format_stored_eval(row.get("score_after_cp"), row.get("score_after_mate"))
    classification = row.get("classification")
    cpl = row.get("cpl")
    if cpl is not None:
        quality_text = f"CPL {cpl}"
    elif classification == "SearchInversion":
        quality_text = "CPL N/A (search inversion)"
    elif classification == "MateBlunder":
        quality_text = (
            f"Mate blunder: allowed mate in {abs(row.get('played_score_mate') or 0)}"
        )
    elif classification == "MissedMate":
        quality_text = f"Missed forced mate in {row.get('best_score_mate')} "
    elif classification == "MateDistanceLoss":
        quality_text = (
            f"Mate distance loss: best {row.get('best_score_mate')}, "
            f"played {row.get('played_score_mate')}"
        )
    elif classification == "Unscored":
        quality_text = "CPL N/A (engine score unavailable)"
    else:
        quality_text = "Mate evaluation; no CPL"
    inversion = "; score inversion" if row.get("score_inversion") else ""
    return (
        f"[%eval {eval_text}] SF: {classification}; {quality_text}; "
        f"best {row.get('best_move') or 'N/A'}{inversion}"
    )


def _validate_resume_rows(
    parsed: chess.pgn.Game,
    nodes: list[chess.pgn.ChildNode],
    rows: list[dict[str, Any]],
) -> int:
    """Ensure saved partial rows are a contiguous prefix of this exact PGN."""
    if len(rows) > len(nodes):
        raise GameAnalysisError("Saved partial analysis has more plies than the source PGN.")
    board = parsed.board()
    for index, row in enumerate(rows):
        node = nodes[index]
        expected_san = board.san(node.move)
        expected_color = "White" if board.turn == chess.WHITE else "Black"
        if row.get("san") != expected_san or row.get("color") != expected_color:
            raise GameAnalysisError(
                f"Saved partial analysis diverges from source PGN at ply {index + 1}."
            )
        if row.get("fen_before") != board.fen():
            raise GameAnalysisError(
                f"Saved partial analysis has a different starting position at ply {index + 1}."
            )
        board_after = board.copy()
        board_after.push(node.move)
        if row.get("fen_after") != board_after.fen():
            raise GameAnalysisError(
                f"Saved partial analysis has a different resulting position at ply {index + 1}."
            )
        node.comment = (
            f"{node.comment} | {_move_comment(row)}" if node.comment else _move_comment(row)
        )
        board.push(node.move)
    return len(rows)


def analyze_game(
    db: AnalysisStore,
    game: dict[str, Any],
    engine_path: Path,
    depth: int = 16,
    threads: int = 1,
    hash_mb: int = 256,
    resume: bool = True,
    progress_callback: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Analyze one standard-chess PGN with same-root best-vs-played move comparisons."""
    pgn_text = game.get("pgn")
    if not pgn_text:
        raise GameAnalysisError("This game has no PGN stored in SQLite.")
    if depth < 1 or depth > 99:
        raise ValueError("Analysis depth must be between 1 and 99.")
    if threads < 1 or hash_mb < 16:
        raise ValueError("Threads must be >= 1 and Hash must be >= 16 MB.")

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
            f"This analyzer supports standard chess only; PGN Variant is {variant!r}."
        )
    nodes = list(parsed.mainline())
    if not nodes:
        raise GameAnalysisError("The PGN contains no moves to analyze.")

    run_id: int | None = None
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with StockfishEngine(engine_path, threads=threads, hash_mb=hash_mb) as engine:
        engine_name = engine.name
        if not resume:
            db.retire_incomplete_runs(
                game["game_url"], engine_name, depth, threads, hash_mb,
                "Superseded by an explicitly requested fresh analysis run.",
            )
        existing_run = (
            db.find_resumable_run(game["game_url"], engine_name, depth, threads, hash_mb)
            if resume else None
        )
        if existing_run:
            run_id = int(existing_run["analysis_id"])
            move_results = db.get_analysis_moves(run_id)
            try:
                completed_prefix = _validate_resume_rows(parsed, nodes, move_results)
            except GameAnalysisError as exc:
                # Preserve the mismatched partial rows for audit, but do not offer them for resume again.
                db.mark_analysis_provisional(run_id, f"Resume rejected: {exc}")
                existing_run = None
                move_results = []
                completed_prefix = 0
            else:
                db.resume_analysis_run(run_id)
        if not existing_run:
            run_id = db.create_analysis_run(
                game_url=game["game_url"],
                engine=engine_name,
                engine_version=engine_name,
                depth=depth,
                threads=threads,
                hash_mb=hash_mb,
                started_at=started_at,
            )
            move_results = []
            completed_prefix = 0

        try:
            board = parsed.board()
            for node in nodes[:completed_prefix]:
                board.push(node.move)

            current_info = engine.analyse(board, depth)
            for ply_index in range(completed_prefix, len(nodes)):
                pgn_node = nodes[ply_index]
                mover = board.turn
                mover_name = "White" if mover == chess.WHITE else "Black"
                board_before = board.copy()
                played_move = pgn_node.move
                played_san = board.san(played_move)

                # First identify the unrestricted top candidate. Then score BOTH
                # candidates with identical root-move restrictions and the same depth.
                root_probe = current_info
                probe_pv = root_probe.get("pv") or []
                best_move = probe_pv[0] if probe_pv else None
                if best_move is None:
                    raise GameAnalysisError(
                        f"Stockfish returned no principal-variation move at ply {ply_index + 1}."
                    )

                best_info = engine.analyse(board, depth, root_moves=[best_move])
                best_pv_moves = best_info.get("pv") or []
                best_san = board.san(best_move)
                best_pv_san = board.variation_san(best_pv_moves) if best_pv_moves else best_san

                if best_move == played_move:
                    played_info = best_info
                else:
                    played_info = engine.analyse(
                        board, depth, root_moves=[played_move]
                    )

                loss = calculate_move_loss(
                    best_info["score"], played_info["score"], mover
                )

                board.push(played_move)
                is_last_ply = ply_index == len(nodes) - 1
                after_info = engine.analyse(board, depth)

                before_score = root_probe["score"]
                after_score = after_info["score"]

                row = {
                    "analysis_id": run_id,
                    "ply": ply_index + 1,
                    "move_number": (ply_index + 2) // 2,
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
                    "best_score_cp": loss["best_score_cp"],
                    "played_score_cp": loss["played_score_cp"],
                    "best_score_mate": loss["best_score_mate"],
                    "played_score_mate": loss["played_score_mate"],
                    "score_inversion": int(loss["score_inversion"]),
                    "cpl": loss["cpl"],
                    "classification": loss["classification"],
                    "depth": int(best_info.get("depth", depth)),
                    "nodes": int(root_probe.get("nodes", 0))
                    + int(best_info.get("nodes", 0))
                    + (0 if played_info is best_info else int(played_info.get("nodes", 0)))
                    + (int(after_info.get("nodes", 0)) if is_last_ply else 0),
                }
                db.save_move_analysis(row)
                move_results.append(row)
                pgn_node.comment = (
                    f"{pgn_node.comment} | {_move_comment(row)}"
                    if pgn_node.comment else _move_comment(row)
                )
                current_info = after_info
                if progress_callback:
                    progress_callback(len(move_results), len(nodes))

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
                    "best_score_cp": row["best_score_cp"],
                    "played_score_cp": row["played_score_cp"],
                    "best_score_mate": row["best_score_mate"],
                    "played_score_mate": row["played_score_mate"],
                    "classification": row["classification"],
                }
                for row in move_results
                if row["classification"] in {"MateEval", "MateBlunder", "MissedMate", "MateDistanceLoss"}
            ]
            inversion_rows = [
                {
                    "ply": row["ply"],
                    "move_number": row["move_number"],
                    "color": row["color"],
                    "san": row["san"],
                    "best_score_cp": row["best_score_cp"],
                    "played_score_cp": row["played_score_cp"],
                    "best_score_mate": row["best_score_mate"],
                    "played_score_mate": row["played_score_mate"],
                    "classification": row["classification"],
                }
                for row in move_results if row.get("score_inversion")
            ]

            my_counts = my_summary["counts"]
            node_total = sum(int(row.get("nodes") or 0) for row in move_results)
            summary = {
                "game_url": game["game_url"],
                "white": parsed.headers.get("White", game.get("white_username") or "White"),
                "black": parsed.headers.get("Black", game.get("black_username") or "Black"),
                "result": parsed.headers.get("Result", game.get("result") or "*"),
                "my_color": my_color,
                "opponent_color": opponent_color,
                "source": "Stockfish",
                "engine": engine_name,
                "engine_version": engine_name,
                "analysis_method": "symmetric-root-candidate-v2",
                "depth": depth,
                "threads": threads,
                "hash_mb": hash_mb,
                "time_class": game.get("time_class"),
                "time_control": game.get("time_control"),
                "rated": bool(game.get("rated")),
                "positions_analyzed": len(move_results),
                "moves_analyzed": len(move_results),
                "cpl_moves_analyzed": my_summary["cpl_moves_analyzed"],
                "mate_eval_count": my_summary["mate_eval_count"],
                "mate_blunder_count": my_summary["mate_blunder_count"],
                "missed_mate_count": my_summary["missed_mate_count"],
                "mate_distance_loss_count": my_summary["mate_distance_loss_count"],
                "mate_related_count": my_summary["mate_related_count"],
                "score_inversion_count": my_summary["score_inversion_count"],
                "nodes": node_total,
                "average_cpl": my_summary["average_cpl"],
                "median_cpl": my_summary["median_cpl"],
                "maximum_cpl": my_summary["maximum_cpl"],
                "counts": my_counts,
                "my_side": my_summary,
                "opponent_side": opponent_summary,
                "overall": overall_summary,
                "critical_moves": my_critical,
                "opponent_critical_moves": opponent_critical,
                "mate_score_moves": mate_positions,
                "score_inversions": inversion_rows,
                "limitations": [
                    "The unrestricted root search identifies a best-move candidate; both the candidate and played move are then re-searched from the same position and depth with identical single-root-move restrictions.",
                    "CPL is calculated only when both symmetric candidate searches return centipawn scores. Mate blunders, missed mates and mate-distance losses are classified separately; no mate score is converted to CPL.",
                    "Search inversions are flagged and excluded from CPL.",
                    "Tracker CPL thresholds are project-defined and are not Chess.com Game Review labels.",
                    "Accuracy, Brilliant, Great, and Miss are not calculated.",
                    "Only standard-chess PGN mainline moves are analyzed; side variations are not engine-evaluated.",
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
                score_inversion_count=my_summary["score_inversion_count"],
                nodes=node_total,
                result_json=json.dumps(summary, ensure_ascii=False),
                annotated_pgn=annotated_pgn,
            )
            return {"analysis_id": run_id, **summary, "annotated_pgn": annotated_pgn}
        except Exception as exc:
            db.fail_analysis_run(run_id, str(exc))
            raise
