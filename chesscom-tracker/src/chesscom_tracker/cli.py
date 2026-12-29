from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime, time, timedelta, timezone

from .analysis import GameAnalysisError, analyze_game
from .analysis_notion import NotionAnalysisClient, NotionAnalysisSyncError, sync_analysis, sync_pending_analyses
from .analysis_store import AnalysisStore
from .client import ChessComClient, ChessComError
from .config import Settings
from .db import GameDatabase
from .engine import StockfishConnectionError
from .notion import NotionClient, NotionSyncError, sync_pending_games
from .sync import sync_games
from .time_analysis import analyze_pgn_time, is_time_analysis_eligible


def _export(db: GameDatabase, settings: Settings) -> list[str]:
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    rows = db.export_rows()
    csv_path = settings.export_dir / f"chesscom-games-{stamp}.csv"
    json_path = settings.export_dir / f"chesscom-games-{stamp}.json"
    pgn_path = settings.export_dir / f"chesscom-games-{stamp}.pgn"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        if rows:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    pgn_path.write_text("\n\n".join(r["pgn"] for r in rows if r.get("pgn")), encoding="utf-8")
    return [str(p) for p in (csv_path, json_path, pgn_path)]


def _time_report(db: GameDatabase, settings: Settings) -> tuple[list[str], int, int]:
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    reports = []
    summary_rows = []
    excluded_daily = 0

    for game in db.export_rows():
        if not is_time_analysis_eligible(game.get("time_class")):
            excluded_daily += 1
            continue
        if not game.get("pgn"):
            continue
        report = analyze_pgn_time(game["pgn"])
        report["game_url"] = game["game_url"]
        report["played_at"] = game.get("end_time")
        report["time_class"] = game.get("time_class")
        report["my_color"] = game.get("my_color")
        reports.append(report)
        row = {
            "game_url": game["game_url"],
            "played_at": game.get("end_time"),
            "time_class": game.get("time_class"),
            "time_control": game.get("time_control"),
            "status": report["status"],
        }
        for side in ("white", "black"):
            for metric, value in report[side].items():
                row[f"{side}_{metric}"] = value
        summary_rows.append(row)

    json_path = settings.export_dir / f"chesscom-time-analysis-{stamp}.json"
    csv_path = settings.export_dir / f"chesscom-time-analysis-{stamp}.csv"
    json_path.write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        if summary_rows:
            writer = csv.DictWriter(handle, fieldnames=list(summary_rows[0].keys()))
            writer.writeheader()
            writer.writerows(summary_rows)
    return [str(json_path), str(csv_path)], len(reports), excluded_daily


def _export_analysis(analysis_store: AnalysisStore, analysis_id: int, settings: Settings) -> list[str]:
    run = analysis_store.get_analysis_run(analysis_id)
    if run is None:
        raise GameAnalysisError(f"Analysis run {analysis_id} does not exist.")
    moves = analysis_store.get_analysis_moves(analysis_id)
    try:
        summary = json.loads(run.get("result_json") or "{}")
    except json.JSONDecodeError as exc:
        raise GameAnalysisError(f"Analysis run {analysis_id} has invalid summary JSON.") from exc

    settings.export_dir.mkdir(parents=True, exist_ok=True)
    stem = f"analysis-{analysis_id}"
    json_path = settings.export_dir / f"{stem}-details.json"
    csv_path = settings.export_dir / f"{stem}-moves.csv"
    pgn_path = settings.export_dir / f"{stem}-annotated.pgn"

    export_summary = {
        "analysis_run": {
            key: run.get(key) for key in (
                "analysis_id", "game_url", "white_username", "black_username", "my_color",
                "engine", "engine_version", "depth", "threads", "hash_mb", "status",
                "summary_version", "analysis_method", "started_at", "completed_at", "moves_analyzed",
                "average_cpl", "best_count", "excellent_count", "good_count",
                "inaccuracy_count", "mistake_count", "blunder_count", "mate_eval_count",
                "mate_blunder_count", "missed_mate_count", "mate_distance_loss_count",
                "score_inversion_count", "nodes", "error",
            )
        },
        "summary": summary,
        "moves": moves,
    }
    json_path.write_text(
        json.dumps(export_summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    csv_fields = [
        "ply", "move_number", "color", "san", "best_move", "best_pv",
        "score_before_cp", "score_after_cp", "score_before_mate", "score_after_mate",
        "best_score_cp", "played_score_cp", "best_score_mate", "played_score_mate",
        "score_inversion", "cpl", "classification", "depth", "nodes", "fen_before", "fen_after",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(moves)
    pgn_path.write_text(run.get("annotated_pgn") or "", encoding="utf-8")
    return [str(json_path), str(csv_path), str(pgn_path)]



def _utc_date_timestamp(value: str, *, next_day: bool = False) -> int:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid date {value!r}; use YYYY-MM-DD.") from exc
    if next_day:
        parsed += timedelta(days=1)
    return int(datetime.combine(parsed, time.min, tzinfo=timezone.utc).timestamp())


def _print_analysis_result(result: dict[str, object]) -> None:
    mine = result["my_side"]
    opponent = result["opponent_side"]
    print(f"Analysis #{result['analysis_id']} completed: {result['white']} vs {result['black']}")
    print(
        f"  {result['my_color']}: avg CPL {mine['average_cpl']} "
        f"({mine['cpl_moves_analyzed']} CPL, mate blunders {mine['mate_blunder_count']}, "
        f"missed mates {mine['missed_mate_count']}, distance losses {mine['mate_distance_loss_count']})"
    )
    print(
        f"  {result['opponent_color']}: avg CPL {opponent['average_cpl']} "
        f"({opponent['cpl_moves_analyzed']} CPL, mate blunders {opponent['mate_blunder_count']}, "
        f"missed mates {opponent['missed_mate_count']}, distance losses {opponent['mate_distance_loss_count']})"
    )
    print(
        f"  classifications yours={mine['counts']} | opponent={opponent['counts']} | "
        f"score inversions={result['score_inversion_count']}"
    )


def _export_batch_summary(rows: list[dict[str, object]], settings: Settings) -> str | None:
    if not rows:
        return None
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = settings.export_dir / f"chesscom-analysis-batch-{stamp}.csv"
    fields = [
        "analysis_id", "game_url", "white", "black", "result", "my_color",
        "time_class", "time_control", "rated", "depth", "moves_analyzed",
        "my_average_cpl", "my_mistakes", "my_blunders", "opponent_average_cpl",
        "opponent_mistakes", "opponent_blunders", "mate_eval_count", "mate_blunders",
        "missed_mates", "mate_distance_losses", "score_inversion_count",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for result in rows:
            writer.writerow({
                "analysis_id": result["analysis_id"],
                "game_url": result["game_url"],
                "white": result["white"],
                "black": result["black"],
                "result": result["result"],
                "my_color": result["my_color"],
                "time_class": result.get("time_class"),
                "time_control": result.get("time_control"),
                "rated": result.get("rated"),
                "depth": result["depth"],
                "moves_analyzed": result["moves_analyzed"],
                "my_average_cpl": result["my_side"]["average_cpl"],
                "my_mistakes": result["my_side"]["counts"]["Mistake"],
                "my_blunders": result["my_side"]["counts"]["Blunder"],
                "opponent_average_cpl": result["opponent_side"]["average_cpl"],
                "opponent_mistakes": result["opponent_side"]["counts"]["Mistake"],
                "opponent_blunders": result["opponent_side"]["counts"]["Blunder"],
                "mate_eval_count": result["my_side"]["mate_eval_count"],
                "mate_blunders": result["my_side"]["mate_blunder_count"],
                "missed_mates": result["my_side"]["missed_mate_count"],
                "mate_distance_losses": result["my_side"]["mate_distance_loss_count"],
                "score_inversion_count": result["my_side"]["score_inversion_count"],
            })
    return str(path)


def _notion_analysis_client(settings: Settings) -> NotionAnalysisClient | None:
    if not settings.notion_token or not settings.notion_analyses_data_source_id:
        return None
    return NotionAnalysisClient(
        settings.notion_token,
        settings.notion_analyses_data_source_id,
        settings.notion_api_version,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chesscom-tracker",
        description="Collect public Chess.com games for BundleChess.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sync", help="Fetch new archive months and refresh the latest two.")
    sub.add_parser("full-sync", help="Re-fetch every available monthly archive.")
    sub.add_parser("export", help="Export local games to CSV, JSON and PGN.")
    sub.add_parser("status", help="Show local archive status.")
    sub.add_parser("time-report", help="Analyze per-move clock data in stored non-Daily PGNs.")
    notion = sub.add_parser("notion-sync", help="Create Notion rows for collected games.")
    notion.add_argument("--limit", type=int, default=100)

    analyze = sub.add_parser("analyze", help="Run Stockfish analysis for one stored game.")
    analyze.add_argument("--game-url", required=True, help="Exact Chess.com game URL stored in SQLite.")
    analyze.add_argument("--depth", type=int, help="Override STOCKFISH_DEPTH for this run.")
    analyze.add_argument("--threads", type=int, help="Override STOCKFISH_THREADS for this run.")
    analyze.add_argument("--hash-mb", type=int, help="Override STOCKFISH_HASH_MB for this run.")
    analyze.add_argument("--no-notion", action="store_true", help="Save locally without syncing to Notion.")
    analyze.add_argument("--new-run", action="store_true", help="Do not resume an earlier incomplete run.")

    batch = sub.add_parser("analyze-batch", help="Analyze multiple stored games with Stockfish.")
    batch_scope = batch.add_mutually_exclusive_group()
    batch_scope.add_argument("--limit", type=int, default=20, help="Maximum games to analyze (default: 20).")
    batch_scope.add_argument("--all", action="store_true", help="Analyze every eligible, not-yet-completed game.")
    batch.add_argument("--from-date", help="Include games played on/after YYYY-MM-DD (UTC).")
    batch.add_argument("--to-date", help="Include games played through YYYY-MM-DD (UTC).")
    batch.add_argument("--time-class", choices=("bullet", "blitz", "rapid", "daily"))
    batch.add_argument("--rated-only", action="store_true", help="Exclude unrated/friendly games.")
    batch.add_argument("--depth", type=int, help="Override STOCKFISH_DEPTH for this batch.")
    batch.add_argument("--threads", type=int, help="Override STOCKFISH_THREADS for this batch.")
    batch.add_argument("--hash-mb", type=int, help="Override STOCKFISH_HASH_MB for this batch.")
    batch.add_argument("--force", action="store_true", help="Create new runs even for games already analyzed with this method.")
    batch.add_argument("--no-resume", action="store_true", help="Start a new run instead of resuming interrupted runs.")
    batch.add_argument("--dry-run", action="store_true", help="List how many games match without analyzing them.")

    analysis_export = sub.add_parser("analysis-export", help="Export one analysis run's detailed JSON, CSV and annotated PGN.")
    analysis_export.add_argument("--analysis-id", type=int, required=True, help="Analysis run ID to export.")

    analysis_list = sub.add_parser("analysis-list", help="List recent Stockfish analysis runs and their status.")
    analysis_list.add_argument("--limit", type=int, default=20)

    analysis_sync = sub.add_parser("analysis-sync", help="Sync completed Stockfish analyses to Notion.")
    analysis_sync.add_argument("--analysis-id", type=int, help="Sync one analysis run.")
    analysis_sync.add_argument("--limit", type=int, default=100, help="Maximum pending analyses to sync.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    settings = Settings.load()
    db = GameDatabase(settings.database_path)
    analysis_store = AnalysisStore(db.connection)
    try:
        if args.command in {"sync", "full-sync"}:
            client = ChessComClient(settings.username, settings.user_agent)
            try:
                seen, added = sync_games(client, db, full=args.command == "full-sync")
            finally:
                client.close()
            print(f"Checked {seen} games; added {added}. Local total: {db.count_games()}.")
        elif args.command == "export":
            print("Exported:")
            for path in _export(db, settings):
                print(f"  {path}")
        elif args.command == "time-report":
            paths, analyzed, excluded_daily = _time_report(db, settings)
            print(f"Analyzed {analyzed} games; excluded {excluded_daily} Daily Chess games.")
            print("Time analysis exported:")
            for path in paths:
                print(f"  {path}")
        elif args.command == "analysis-export":
            print(f"Exported analysis #{args.analysis_id}:")
            for path in _export_analysis(analysis_store, args.analysis_id, settings):
                print(f"  {path}")
        elif args.command == "status":
            print(f"Account: {settings.username}")
            print(f"Database: {settings.database_path.resolve()}")
            print(f"Games stored: {db.count_games()}")
            print(f"Awaiting Notion sync: {len(db.pending_notion_games(1000000))}")
            if settings.stockfish_path:
                print(f"Stockfish: {settings.stockfish_path}")
            print(f"Completed Stockfish analyses (current method): {analysis_store.count_completed()}")
            for state in ("running", "failed", "provisional"):
                print(f"Analysis runs {state}: {analysis_store.count_analysis_runs(state)}")
            print(f"All analysis runs: {analysis_store.count_analysis_runs()}")
        elif args.command == "analysis-list":
            for row in analysis_store.list_recent_analysis_runs(args.limit):
                print(
                    f"#{row['analysis_id']} [{row['status']}] {row['white_username']} vs "
                    f"{row['black_username']} | {row['time_class']} | depth {row['depth']} | "
                    f"avg CPL {row['average_cpl']} | {row['game_url']}"
                )
        elif args.command == "notion-sync":
            if not settings.notion_token or not settings.notion_data_source_id:
                raise NotionSyncError(
                    "Set NOTION_TOKEN and NOTION_CHESS_GAMES_DATA_SOURCE_ID in .env."
                )
            client = NotionClient(
                settings.notion_token,
                settings.notion_data_source_id,
                settings.notion_api_version,
            )
            pending, saved = sync_pending_games(db, client, args.limit)
            print(f"Notion sync complete: {saved}/{pending} pages created.")
        elif args.command == "analyze-batch":
            if settings.stockfish_path is None:
                raise ValueError("Set STOCKFISH_PATH in .env to the Stockfish executable path.")
            from_timestamp = _utc_date_timestamp(args.from_date) if args.from_date else None
            to_timestamp = _utc_date_timestamp(args.to_date, next_day=True) if args.to_date else None
            if from_timestamp is not None and to_timestamp is not None and from_timestamp >= to_timestamp:
                raise ValueError("--from-date must be on or before --to-date.")
            limit = None if args.all else args.limit
            games = analysis_store.select_games_for_analysis(
                limit=limit,
                from_timestamp=from_timestamp,
                to_timestamp_exclusive=to_timestamp,
                time_class=args.time_class,
                rated_only=args.rated_only,
                force=args.force,
            )
            print(f"Eligible games: {len(games)}")
            if args.dry_run:
                for game in games[:10]:
                    print(f"  {game['end_time']} {game['white_username']} vs {game['black_username']} | {game['time_class']} | {game['game_url']}")
                if len(games) > 10:
                    print(f"  ... and {len(games) - 10} more")
                return 0
            completed_results = []
            failed = []
            for index, game in enumerate(games, start=1):
                print(f"[{index}/{len(games)}] {game['white_username']} vs {game['black_username']} | {game['game_url']}")
                def report_progress(done: int, total: int) -> None:
                    if done == total or done % 10 == 0:
                        print(f"    moves {done}/{total}")
                try:
                    result = analyze_game(
                        analysis_store,
                        game,
                        settings.stockfish_path,
                        depth=args.depth or settings.analysis_depth,
                        threads=args.threads or settings.analysis_threads,
                        hash_mb=args.hash_mb or settings.analysis_hash_mb,
                        resume=not args.no_resume,
                        progress_callback=report_progress,
                    )
                    completed_results.append(result)
                    _print_analysis_result(result)
                except (GameAnalysisError, StockfishConnectionError, OSError, ValueError) as exc:
                    failed.append((game.get("game_url"), str(exc)))
                    print(f"    FAILED: {exc}", file=sys.stderr)
            csv_path = _export_batch_summary(completed_results, settings)
            print(
                f"Batch finished: completed={len(completed_results)}, failed={len(failed)}, "
                f"selected={len(games)}."
            )
            if csv_path:
                print(f"Batch summary CSV: {csv_path}")
            if failed:
                print("Failed games can be retried; partial runs will resume automatically.")
                return 1
        elif args.command == "analyze":
            if settings.stockfish_path is None:
                raise ValueError("Set STOCKFISH_PATH in .env to the Stockfish executable path.")
            game_row = db.connection.execute(
                "SELECT * FROM games WHERE game_url=?", (args.game_url.rstrip("/"),)
            ).fetchone()
            game = dict(game_row) if game_row else None
            if not game:
                raise GameAnalysisError(
                    "This game URL was not found in the local SQLite database. Run sync first."
                )
            result = analyze_game(
                analysis_store,
                game,
                settings.stockfish_path,
                depth=args.depth or settings.analysis_depth,
                threads=args.threads or settings.analysis_threads,
                hash_mb=args.hash_mb or settings.analysis_hash_mb,
                resume=not args.new_run,
                progress_callback=lambda done, total: print(f"  moves {done}/{total}")
                if done == total or done % 10 == 0 else None,
            )
            print(f"Analysis #{result['analysis_id']} completed.")
            print(f"Game: {result['white']} vs {result['black']} ({result['result']})")
            print(f"Engine: {result['engine']} | Depth: {result['depth']} | Nodes: {result['nodes']:,}")
            mine = result["my_side"]
            opponent = result["opponent_side"]
            print(
                f"Moves analyzed: {result['moves_analyzed']} total | "
                f"Your moves ({result['my_color']}): {mine['moves']} | "
                f"CPL calculated: {mine['cpl_moves_analyzed']} | "
                f"Mate blunders: {mine['mate_blunder_count']} | "
                f"Missed mates: {mine['missed_mate_count']} | "
                f"Mate-distance losses: {mine['mate_distance_loss_count']} | "
                f"Mate evaluations: {mine['mate_eval_count']}"
            )
            print(
                f"Opponent moves ({result['opponent_color']}): {opponent['moves']} | "
                f"CPL calculated: {opponent['cpl_moves_analyzed']} | "
                f"Mate blunders: {opponent['mate_blunder_count']} | "
                f"Missed mates: {opponent['missed_mate_count']} | "
                f"Mate-distance losses: {opponent['mate_distance_loss_count']} | "
                f"Mate evaluations: {opponent['mate_eval_count']}"
            )
            print(
                f"Average CPL — You: {mine['average_cpl']} | "
                f"Opponent ({result['opponent_color']}): {opponent['average_cpl']} | "
                f"Combined: {result['overall']['average_cpl']}"
            )
            print("Your move classifications: " + ", ".join(
                f"{name}={count}" for name, count in mine["counts"].items()
            ))
            print("Opponent classifications: " + ", ".join(
                f"{name}={count}" for name, count in opponent["counts"].items()
            ))
            print(f"Annotated PGN saved in SQLite (analysis #{result['analysis_id']}).")
            print(f"Export details with: chesscom-tracker analysis-export --analysis-id {result['analysis_id']}")
            if not args.no_notion:
                notion_client = _notion_analysis_client(settings)
                if notion_client is None:
                    print("Notion sync pending: configure NOTION_TOKEN and "
                          "NOTION_CHESS_ANALYSES_DATA_SOURCE_ID in .env.")
                else:
                    page_id = sync_analysis(analysis_store, notion_client, int(result["analysis_id"]))
                    print(f"Notion analysis page created: {page_id}")
        elif args.command == "analysis-sync":
            notion_client = _notion_analysis_client(settings)
            if notion_client is None:
                raise NotionAnalysisSyncError(
                    "Set NOTION_TOKEN and NOTION_CHESS_ANALYSES_DATA_SOURCE_ID in .env."
                )
            if args.analysis_id is not None:
                page_id = sync_analysis(analysis_store, notion_client, args.analysis_id)
                print(f"Analysis #{args.analysis_id} synced to Notion: {page_id}")
            else:
                pending, saved = sync_pending_analyses(analysis_store, notion_client, args.limit)
                print(f"Notion analysis sync complete: {saved}/{pending} pages created.")
        return 0
    except (ChessComError, NotionSyncError, NotionAnalysisSyncError,
            GameAnalysisError, StockfishConnectionError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
