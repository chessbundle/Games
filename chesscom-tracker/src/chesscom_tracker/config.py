from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _positive_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer.") from exc
    if parsed < 1:
        raise ValueError(f"{name} must be greater than zero.")
    return parsed


@dataclass(frozen=True)
class Settings:
    username: str
    database_path: Path
    export_dir: Path
    user_agent: str
    notion_token: str | None
    notion_data_source_id: str | None
    notion_analyses_data_source_id: str | None
    notion_api_version: str
    stockfish_path: Path | None
    analysis_depth: int
    analysis_threads: int
    analysis_hash_mb: int

    @classmethod
    def load(cls) -> "Settings":
        load_dotenv()
        username = os.getenv("CHESSCOM_USERNAME", "bundlechess").strip().lower()
        if not username:
            raise ValueError("CHESSCOM_USERNAME cannot be empty.")
        stockfish_value = os.getenv("STOCKFISH_PATH", "").strip().strip('"')
        return cls(
            username=username,
            database_path=Path(os.getenv("DATABASE_PATH", "./data/chesscom.sqlite3")),
            export_dir=Path(os.getenv("EXPORT_DIR", "./exports")),
            user_agent=os.getenv(
                "CHESSCOM_USER_AGENT",
                "ChessBundle-Tracker/0.1 (https://github.com/chessbundle/Games)",
            ),
            notion_token=os.getenv("NOTION_TOKEN") or None,
            notion_data_source_id=os.getenv("NOTION_CHESS_GAMES_DATA_SOURCE_ID") or None,
            notion_analyses_data_source_id=os.getenv("NOTION_CHESS_ANALYSES_DATA_SOURCE_ID") or None,
            notion_api_version=os.getenv("NOTION_API_VERSION", "2025-09-03"),
            stockfish_path=Path(stockfish_value).expanduser() if stockfish_value else None,
            analysis_depth=_positive_int("STOCKFISH_DEPTH", 16),
            analysis_threads=_positive_int("STOCKFISH_THREADS", 1),
            analysis_hash_mb=_positive_int("STOCKFISH_HASH_MB", 256),
        )
