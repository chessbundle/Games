from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import chess
import chess.engine


class StockfishConnectionError(RuntimeError):
    """Raised when the configured UCI engine cannot be started or queried."""


class StockfishEngine:
    def __init__(self, executable: Path, threads: int = 1, hash_mb: int = 256) -> None:
        self.executable = executable.expanduser()
        self.threads = max(1, int(threads))
        self.hash_mb = max(16, int(hash_mb))
        self.engine: chess.engine.SimpleEngine | None = None

    def __enter__(self) -> "StockfishEngine":
        if not self.executable.is_file():
            raise StockfishConnectionError(
                f"Stockfish executable was not found: {self.executable}. "
                "Check STOCKFISH_PATH in .env."
            )
        try:
            self.engine = chess.engine.SimpleEngine.popen_uci(str(self.executable))
            options: dict[str, Any] = {}
            available = self.engine.options
            if "Threads" in available:
                options["Threads"] = self.threads
            if "Hash" in available:
                options["Hash"] = self.hash_mb
            if options:
                self.engine.configure(options)
            self.engine.ping()
        except (OSError, chess.engine.EngineError, chess.engine.EngineTerminatedError) as exc:
            self.close()
            raise StockfishConnectionError(f"Could not start Stockfish: {exc}") from exc
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def close(self) -> None:
        if self.engine is not None:
            try:
                self.engine.quit()
            except (chess.engine.EngineError, chess.engine.EngineTerminatedError):
                self.engine.close()
            finally:
                self.engine = None

    @property
    def name(self) -> str:
        if self.engine is None:
            return "Stockfish"
        return str(self.engine.id.get("name") or "Stockfish").strip()

    def analyse(
        self,
        board: chess.Board,
        depth: int,
        root_moves: Sequence[chess.Move] | None = None,
    ) -> dict[str, Any]:
        """Analyze a position at a fixed depth, optionally restricting legal root moves."""
        if self.engine is None:
            raise StockfishConnectionError("Stockfish is not running.")
        if depth < 1 or depth > 99:
            raise ValueError("Analysis depth must be between 1 and 99.")
        if root_moves is not None:
            if not root_moves:
                raise ValueError("root_moves must contain at least one legal move.")
            if any(move not in board.legal_moves for move in root_moves):
                raise ValueError("root_moves contains a move that is illegal in the given position.")
        try:
            return self.engine.analyse(
                board,
                chess.engine.Limit(depth=depth),
                root_moves=list(root_moves) if root_moves is not None else None,
            )
        except (OSError, chess.engine.EngineError, chess.engine.EngineTerminatedError) as exc:
            raise StockfishConnectionError(f"Stockfish analysis failed: {exc}") from exc
