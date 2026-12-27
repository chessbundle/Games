from __future__ import annotations
import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from .client import ChessComClient, ChessComError
from .config import Settings
from .db import GameDatabase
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
    return parser


def main() -> int:
    args = build_parser().parse_args()
    settings = Settings.load()
    db = GameDatabase(settings.database_path)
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
        elif args.command == "status":
            print(f"Account: {settings.username}")
            print(f"Database: {settings.database_path.resolve()}")
            print(f"Games stored: {db.count_games()}")
            print(f"Awaiting Notion sync: {len(db.pending_notion_games(1000000))}")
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
        return 0
    except (ChessComError, NotionSyncError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
