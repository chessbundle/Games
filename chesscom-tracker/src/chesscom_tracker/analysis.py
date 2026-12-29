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


def _score_cp(score: chess.engine.PovScore, color: chess.Color) -> int:
    value = score.pov(color).score(mate_score=100_000)
    return int(value if value is not None else 0)


def _score_mate(score: chess.engine.PovScore, color: chess.Color) -> int | None:
    return score.pov(color).mate()


def _format_eval(score: chess.engine.PovScore) -> str:
    white_score = score.pov(chess.WHITE)
    mate = white_score.mate()
    if mate is not None:
        return f"#{mate}" if mate > 0 else f"#-{abs(mate)}"
    cp = white_score.score()
    return f"{(cp or 0) / 100:+.2f}"


def analyze_game(
    db: AnalysisStore,
    game: dict[str, Any],
    engine_path: Path,
    depth: int = 16,
    threads: int = 1,
    hash_mb: int = 256,
) -> dict[str, Any]:
    """Analyze every mainline ply and persist a reproducible Stockfish run."""
    pgn_text = game.get("pgn")
    if not pgn_text:
        raise GameAnalysisError("This game has no PGN stored in SQLite.")
    if depth < 1 or depth > 99:
        raise ValueError("Analysis depth must be between 1 and 99.")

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
    counts: Counter[str] = Counter()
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
                cpl = max(0, before_mover_cp - after_mover_cp)
                classification = classify_cpl(cpl)
                counts[classification] += 1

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
                note = f"[%eval {eval_tag}] SF: {classification}; CPL {cpl}; best {best_san or 'N/A'}"
                pgn_node.comment = f"{pgn_node.comment} | {note}" if pgn_node.comment else note
                current_info = after_info

            cpls = [row["cpl"] for row in move_results]
            critical = sorted(move_results, key=lambda item: item["cpl"], reverse=True)[:10]
            summary = {
                "game_url": game["game_url"],
                "white": parsed.headers.get("White", "White"),
                "black": parsed.headers.get("Black", "Black"),
                "result": parsed.headers.get("Result", "*"),
                "source": "Stockfish",
                "engine": engine_name,
                "engine_version": engine_name,
                "depth": depth,
                "threads": threads,
                "hash_mb": hash_mb,
                "positions_analyzed": len(move_results) + 1,
                "moves_analyzed": len(move_results),
                "nodes": node_total,
                "average_cpl": round(statistics.mean(cpls), 2) if cpls else None,
                "maximum_cpl": max(cpls) if cpls else None,
                "counts": {
                    name: counts.get(name, 0)
                    for name in ("Best", "Excellent", "Good", "Inaccuracy", "Mistake", "Blunder")
                },
                "critical_moves": critical,
                "limitations": [
                    "Move labels use Chess.com Tracker's own CPL thresholds; they are not Chess.com Game Review labels.",
                    "Accuracy, Brilliant, Great, and Miss are not calculated by this first implementation.",
                    "Only the PGN mainline is analyzed; side variations are preserved but not evaluated.",
                ],
            }
            exporter = chess.pgn.StringExporter(headers=True, variations=True, comments=True)
            annotated_pgn = parsed.accept(exporter)
            db.complete_analysis_run(
                analysis_id=run_id,
                completed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                moves_analyzed=len(move_results),
                average_cpl=summary["average_cpl"],
                counts=summary["counts"],
                nodes=node_total,
                result_json=json.dumps(summary, ensure_ascii=False),
                annotated_pgn=annotated_pgn,
            )
            return {"analysis_id": run_id, **summary, "annotated_pgn": annotated_pgn}
        except Exception as exc:
            db.fail_analysis_run(run_id, str(exc))
            raise
