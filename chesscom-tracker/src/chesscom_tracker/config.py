from __future__ import annotations
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

@dataclass(frozen=True)
class Settings:
    username: str
    database_path: Path
    export_dir: Path
    user_agent: str
    notion_token: str | None
    notion_data_source_id: str | None
    notion_api_version: str

    @classmethod
    def load(cls) -> "Settings":
        load_dotenv()
        username = os.getenv("CHESSCOM_USERNAME", "bundlechess").strip().lower()
        if not username:
            raise ValueError("CHESSCOM_USERNAME cannot be empty.")
        return cls(
            username=username,
            database_path=Path(os.getenv("DATABASE_PATH", "./data/chesscom.sqlite3")),
            export_dir=Path(os.getenv("EXPORT_DIR", "./exports")),
            user_agent=os.getenv("CHESSCOM_USER_AGENT",
                "ChessBundle-Tracker/0.1 (https://github.com/chessbundle/Games)"),
            notion_token=os.getenv("NOTION_TOKEN") or None,
            notion_data_source_id=os.getenv("NOTION_CHESS_GAMES_DATA_SOURCE_ID") or None,
            notion_api_version=os.getenv("NOTION_API_VERSION", "2025-09-03"),
        )
