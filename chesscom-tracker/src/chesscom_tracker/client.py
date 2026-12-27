from __future__ import annotations
import json
import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse
import requests

API_ROOT = "https://api.chess.com/pub"

class ChessComError(RuntimeError):
    pass

@dataclass
class ApiResponse:
    status_code: int
    data: dict[str, Any] | None
    text: str
    etag: str | None
    last_modified: str | None

class ChessComClient:
    """Polite, sequential client for Chess.com's documented PubAPI."""
    def __init__(self, username: str, user_agent: str, timeout: int = 30) -> None:
        self.username = username.lower()
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain;q=0.9, */*;q=0.8",
            "Accept-Encoding": "gzip",
        })

    def close(self) -> None:
        self.session.close()

    def _get(self, url: str, cached: dict[str, str] | None = None) -> ApiResponse:
        headers: dict[str, str] = {}
        if cached:
            if cached.get("etag"):
                headers["If-None-Match"] = cached["etag"]
            if cached.get("last_modified"):
                headers["If-Modified-Since"] = cached["last_modified"]
        for attempt in range(6):
            try:
                response = self.session.get(url, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt == 5:
                    raise ChessComError(f"Network error for {url}: {exc}") from exc
                time.sleep(min(2 ** attempt, 30) + random.random())
                continue
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                delay = 2 ** attempt
                if retry_after:
                    try:
                        delay = max(delay, int(retry_after))
                    except ValueError:
                        try:
                            dt = parsedate_to_datetime(retry_after)
                            delay = max(delay, int((dt - datetime.now(timezone.utc)).total_seconds()))
                        except (TypeError, ValueError, OverflowError):
                            pass
                if attempt == 5:
                    raise ChessComError(f"Chess.com rate-limited the request: {url}")
                time.sleep(min(max(delay, 1), 120))
                continue
            if response.status_code == 304:
                return ApiResponse(304, None, "", response.headers.get("ETag"),
                                   response.headers.get("Last-Modified"))
            if response.status_code in (404, 410):
                raise ChessComError(f"Chess.com returned {response.status_code} for {url}")
            if response.status_code >= 500:
                if attempt == 5:
                    raise ChessComError(f"Chess.com server error {response.status_code}: {url}")
                time.sleep(min(2 ** attempt, 30) + random.random())
                continue
            if not response.ok:
                raise ChessComError(f"Chess.com returned {response.status_code}: {response.text[:300]}")
            data = None
            if "json" in response.headers.get("Content-Type", "").lower() or response.text.lstrip().startswith("{"):
                try:
                    data = response.json()
                except json.JSONDecodeError as exc:
                    raise ChessComError(f"Invalid JSON from {url}") from exc
            return ApiResponse(response.status_code, data, response.text,
                               response.headers.get("ETag"), response.headers.get("Last-Modified"))
        raise ChessComError(f"Request failed after retries: {url}")

    def archives(self, cached: dict[str, str] | None = None) -> ApiResponse:
        return self._get(f"{API_ROOT}/player/{self.username}/games/archives", cached)

    def monthly_games(self, url: str, cached: dict[str, str] | None = None) -> ApiResponse:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "api.chess.com":
            raise ChessComError(f"Refusing unexpected archive URL: {url}")
        return self._get(url, cached)
