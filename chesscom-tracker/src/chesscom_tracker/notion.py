from __future__ import annotations
import time
from datetime import datetime, timezone
from typing import Any
import requests
from .db import GameDatabase

class NotionSyncError(RuntimeError):
    pass

def _rich_text(value: str | None) -> list[dict[str, Any]]:
    if not value:
        return []
    return [{"type": "text", "text": {"content": value[i:i + 1900]}}
            for i in range(0, len(value), 1900)][:100]

def _date(epoch: int | None) -> dict[str, Any] | None:
    if not epoch:
        return None
    return {"date": {"start": datetime.fromtimestamp(epoch, timezone.utc).isoformat()}}

def _properties(game: dict[str, Any]) -> dict[str, Any]:
    time_class = (game.get("time_class") or "").capitalize()
    if time_class not in {"Bullet", "Blitz", "Rapid", "Daily"}:
        time_class = "Other"
    played = _date(game.get("end_time"))
    title = f'{game.get("white_username") or "White"} vs {game.get("black_username") or "Black"}'
    if game.get("end_time"):
        title += " · " + datetime.fromtimestamp(game["end_time"], timezone.utc).strftime("%Y-%m-%d")
    return {
        "Game": {"title": _rich_text(title)},
        "Platform": {"select": {"name": "Chess.com"}},
        "Played At": played or {"date": None},
        "Time Class": {"select": {"name": time_class}},
        "Time Control": {"rich_text": _rich_text(game.get("time_control"))},
        "White": {"rich_text": _rich_text(game.get("white_username"))},
        "Black": {"rich_text": _rich_text(game.get("black_username"))},
        "My Color": {"select": {"name": game["my_color"]}} if game.get("my_color") else {"select": None},
        "Result": {"select": {"name": game.get("result") or "Unknown"}},
        "Opponent Rating": {"number": game.get("opponent_rating")},
        "My Rating Before": {"number": game.get("my_rating_before")},
        "Rated": {"checkbox": bool(game.get("rated"))},
        "ECO": {"rich_text": _rich_text((game.get("eco_url") or "").rstrip("/").split("/")[-1])},
        "Game URL": {"url": game.get("game_url")},
        "API Archive URL": {"url": game.get("archive_url")},
        "PGN": {"rich_text": _rich_text(game.get("pgn"))},
        "Import Source": {"select": {"name": "PubAPI"}},
        "Imported At": {"date": {"start": datetime.now(timezone.utc).isoformat()}},
        "Analysis Status": {"select": {"name": "Not Started"}},
    }

class NotionClient:
    def __init__(self, token: str, data_source_id: str, api_version: str) -> None:
        self.data_source_id = data_source_id
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}", "Notion-Version": api_version,
            "Content-Type": "application/json"})
    def create_game_page(self, game: dict[str, Any]) -> str:
        payload = {"parent": {"type": "data_source_id", "data_source_id": self.data_source_id},
                   "properties": _properties(game)}
        for attempt in range(5):
            response = self.session.post("https://api.notion.com/v1/pages", json=payload, timeout=30)
            if response.status_code == 429:
                try:
                    delay = int(response.headers.get("Retry-After", "2"))
                except ValueError:
                    delay = 2
                time.sleep(min(max(delay, 1), 60))
                continue
            if response.status_code >= 500 and attempt < 4:
                time.sleep(2 ** attempt)
                continue
            if not response.ok:
                raise NotionSyncError(f"Notion API {response.status_code}: {response.text[:1000]}")
            return response.json()["id"]
        raise NotionSyncError("Notion API retry limit reached.")

def sync_pending_games(db: GameDatabase, client: NotionClient, limit: int = 100) -> tuple[int, int]:
    rows = db.pending_notion_games(limit)
    succeeded = 0
    for game in rows:
        page_id = client.create_game_page(game)
        db.set_notion_page(game["game_url"], page_id)
        succeeded += 1
        print(f"Notion: saved {game['game_url']}")
    return len(rows), succeeded
