from __future__ import annotations
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

class GameDatabase:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self._initialize()

    def close(self) -> None:
        self.connection.close()

    def _initialize(self) -> None:
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS api_cache (
            url TEXT PRIMARY KEY, etag TEXT, last_modified TEXT,
            fetched_at TEXT NOT NULL, response_json TEXT
        );
        CREATE TABLE IF NOT EXISTS archives (
            url TEXT PRIMARY KEY, year INTEGER NOT NULL, month INTEGER NOT NULL,
            last_fetched_at TEXT, game_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS games (
            game_url TEXT PRIMARY KEY, archive_url TEXT, end_time INTEGER, time_class TEXT,
            time_control TEXT, rated INTEGER, white_username TEXT, white_rating INTEGER,
            white_result TEXT, black_username TEXT, black_rating INTEGER, black_result TEXT,
            result TEXT, my_color TEXT, opponent TEXT, opponent_rating INTEGER,
            my_rating_before INTEGER, eco_url TEXT, rules TEXT, pgn TEXT,
            raw_json TEXT NOT NULL, imported_at TEXT NOT NULL,
            notion_page_id TEXT, notion_synced_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_games_end_time ON games(end_time);
        CREATE INDEX IF NOT EXISTS idx_games_opponent ON games(opponent);
        """)
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(games)")}
        if "archive_url" not in columns:
            self.connection.execute("ALTER TABLE games ADD COLUMN archive_url TEXT")
        self.connection.commit()

    def cache_headers(self, url: str) -> dict[str, str]:
        row = self.connection.execute("SELECT etag,last_modified FROM api_cache WHERE url=?", (url,)).fetchone()
        return {k: row[k] for k in ("etag", "last_modified") if row and row[k]}

    def cached_json(self, url: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT response_json FROM api_cache WHERE url=?", (url,)).fetchone()
        return json.loads(row["response_json"]) if row and row["response_json"] else None

    def save_cache(self, url: str, etag: str | None, last_modified: str | None,
                   data: dict[str, Any] | None) -> None:
        old = self.cached_json(url)
        payload = json.dumps(data, ensure_ascii=False) if data is not None else (
            json.dumps(old, ensure_ascii=False) if old is not None else None)
        self.connection.execute("""
            INSERT INTO api_cache(url,etag,last_modified,fetched_at,response_json)
            VALUES(?,?,?,?,?)
            ON CONFLICT(url) DO UPDATE SET
              etag=COALESCE(excluded.etag,api_cache.etag),
              last_modified=COALESCE(excluded.last_modified,api_cache.last_modified),
              fetched_at=excluded.fetched_at,
              response_json=COALESCE(excluded.response_json,api_cache.response_json)
        """, (url, etag, last_modified, utc_now(), payload))
        self.connection.commit()

    def archive_urls(self) -> list[str]:
        return [r["url"] for r in self.connection.execute("SELECT url FROM archives")]

    def upsert_archive(self, url: str, year: int, month: int, count: int) -> None:
        self.connection.execute("""
            INSERT INTO archives(url,year,month,last_fetched_at,game_count) VALUES(?,?,?,?,?)
            ON CONFLICT(url) DO UPDATE SET last_fetched_at=excluded.last_fetched_at,
            game_count=excluded.game_count
        """, (url, year, month, utc_now(), count))
        self.connection.commit()

    def upsert_game(self, game: dict[str, Any], username: str, archive_url: str | None = None) -> bool:
        game_url = (game.get("url") or "").rstrip("/")
        if not game_url:
            return False
        white, black = game.get("white") or {}, game.get("black") or {}
        username = username.lower()
        if str(white.get("username", "")).lower() == username:
            color, opponent, opponent_rating = "White", black.get("username"), black.get("rating")
            my_rating, result = white.get("rating"), _normalize_result(white.get("result"))
        elif str(black.get("username", "")).lower() == username:
            color, opponent, opponent_rating = "Black", white.get("username"), white.get("rating")
            my_rating, result = black.get("rating"), _normalize_result(black.get("result"))
        else:
            color, opponent, opponent_rating, my_rating, result = None, None, None, None, "Unknown"
        values = (
            game_url, archive_url, game.get("end_time"), game.get("time_class"), game.get("time_control"),
            int(bool(game.get("rated"))), white.get("username"), _int(white.get("rating")),
            white.get("result"), black.get("username"), _int(black.get("rating")),
            black.get("result"), result, color, opponent, _int(opponent_rating), _int(my_rating),
            game.get("eco"), game.get("rules"), game.get("pgn"),
            json.dumps(game, ensure_ascii=False), utc_now())
        exists = self.connection.execute("SELECT 1 FROM games WHERE game_url=?", (game_url,)).fetchone()
        self.connection.execute("""
            INSERT INTO games(game_url,archive_url,end_time,time_class,time_control,rated,white_username,
            white_rating,white_result,black_username,black_rating,black_result,result,my_color,
            opponent,opponent_rating,my_rating_before,eco_url,rules,pgn,raw_json,imported_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(game_url) DO UPDATE SET archive_url=excluded.archive_url,
            end_time=excluded.end_time,time_class=excluded.time_class,time_control=excluded.time_control,
            rated=excluded.rated,white_username=excluded.white_username,white_rating=excluded.white_rating,
            white_result=excluded.white_result,black_username=excluded.black_username,
            black_rating=excluded.black_rating,black_result=excluded.black_result,
            result=excluded.result,my_color=excluded.my_color,opponent=excluded.opponent,
            opponent_rating=excluded.opponent_rating,my_rating_before=excluded.my_rating_before,
            eco_url=excluded.eco_url,rules=excluded.rules,pgn=excluded.pgn,raw_json=excluded.raw_json
        """, values)
        self.connection.commit()
        return not bool(exists)

    def pending_notion_games(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM games WHERE notion_page_id IS NULL ORDER BY end_time LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def set_notion_page(self, game_url: str, page_id: str) -> None:
        self.connection.execute("UPDATE games SET notion_page_id=?,notion_synced_at=? WHERE game_url=?",
                                (page_id, utc_now(), game_url))
        self.connection.commit()

    def count_games(self) -> int:
        return int(self.connection.execute("SELECT COUNT(*) FROM games").fetchone()[0])

    def export_rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.connection.execute("SELECT * FROM games ORDER BY end_time")]

def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None

def _normalize_result(value: Any) -> str:
    if value == "win":
        return "Win"
    if value in {"draw", "agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"}:
        return "Draw"
    if value in {"checkmated", "resigned", "timeout", "lose", "abandoned"}:
        return "Loss"
    return "Unknown"
