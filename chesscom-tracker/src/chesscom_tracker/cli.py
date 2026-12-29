from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone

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
                "summary_version", "started_at", "completed_at", "moves_analyzed",
                "average_cpl", "best_count", "excellent_count", "good_count",
                "inaccuracy_count", "mistake_count", "blunder_count", "mate_eval_count",
                "nodes", "error",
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
        "cpl", "classification", "depth", "nodes", "fen_before", "fen_after",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(moves)
    pgn_path.write_text(run.get("annotated_pgn") or "", encoding="utf-8")
    return [str(json_path), str(csv_path), str(pgn_path)]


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

    analysis_export = sub.add_parser("analysis-export", help="Export one analysis run's detailed JSON, CSV and annotated PGN.")
    analysis_export.add_argument("--analysis-id", type=int, required=True, help="Analysis run ID to export.")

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
            print(f"Completed Stockfish analyses: {analysis_store.count_completed()}")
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
                f"Mate scores excluded: {mine['mate_eval_count']}"
            )
            print(
                f"Opponent moves ({result['opponent_color']}): {opponent['moves']} | "
                f"CPL calculated: {opponent['cpl_moves_analyzed']} | "
                f"Mate scores excluded: {opponent['mate_eval_count']}"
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
