from __future__ import annotations
import re
from urllib.parse import urlparse
from .client import ChessComClient, ChessComError
from .db import GameDatabase

ARCHIVE_RE = re.compile(r"/games/(\d{4})/(\d{2})/?$")

def sync_games(client: ChessComClient, db: GameDatabase, full: bool = False) -> tuple[int, int]:
    archives_url = f"https://api.chess.com/pub/player/{client.username}/games/archives"
    response = client.archives(db.cache_headers(archives_url))
    if response.status_code == 304:
        archive_data = db.cached_json(archives_url)
    else:
        archive_data = response.data
        if archive_data is None:
            raise ChessComError("Archives endpoint did not return JSON.")
        db.save_cache(archives_url, response.etag, response.last_modified, archive_data)
    urls = (archive_data or {}).get("archives", [])
    if not isinstance(urls, list):
        raise ChessComError("Unexpected archives response: archives is not a list.")
    known = set(db.archive_urls())
    selected = urls if full else [
        url for index, url in enumerate(urls)
        if url not in known or index >= max(0, len(urls) - 2)]
    added = seen = 0
    for url in selected:
        match = ARCHIVE_RE.search(urlparse(url).path)
        if not match:
            continue
        year, month = int(match.group(1)), int(match.group(2))
        month_response = client.monthly_games(url, db.cache_headers(url))
        if month_response.status_code == 304:
            data = db.cached_json(url) or {}
        else:
            data = month_response.data or {}
            db.save_cache(url, month_response.etag, month_response.last_modified, data)
        games = data.get("games", [])
        if not isinstance(games, list):
            raise ChessComError(f"Unexpected monthly response for {url}: games is not a list.")
        month_added = 0
        for game in games:
            if isinstance(game, dict):
                if db.upsert_game(game, client.username, archive_url=url):
                    added += 1
                    month_added += 1
                seen += 1
        db.upsert_archive(url, year, month, len(games))
        print(f"{year}-{month:02d}: {len(games)} games checked, {month_added} new")
    return seen, added
