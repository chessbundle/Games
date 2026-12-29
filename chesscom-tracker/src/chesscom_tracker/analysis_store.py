from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AnalysisStore:
    """Analysis-only tables sharing the existing Tracker SQLite connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS analysis_runs (
            analysis_id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_url TEXT NOT NULL REFERENCES games(game_url) ON DELETE CASCADE,
            source TEXT NOT NULL DEFAULT 'Stockfish',
            engine TEXT NOT NULL,
            engine_version TEXT,
            depth INTEGER NOT NULL,
            threads INTEGER NOT NULL,
            hash_mb INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'running',
            summary_version INTEGER NOT NULL DEFAULT 2,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            moves_analyzed INTEGER NOT NULL DEFAULT 0,
            average_cpl REAL,
            best_count INTEGER NOT NULL DEFAULT 0,
            excellent_count INTEGER NOT NULL DEFAULT 0,
            good_count INTEGER NOT NULL DEFAULT 0,
            inaccuracy_count INTEGER NOT NULL DEFAULT 0,
            mistake_count INTEGER NOT NULL DEFAULT 0,
            blunder_count INTEGER NOT NULL DEFAULT 0,
            mate_eval_count INTEGER NOT NULL DEFAULT 0,
            nodes INTEGER NOT NULL DEFAULT 0,
            result_json TEXT,
            annotated_pgn TEXT,
            error TEXT,
            notion_page_id TEXT,
            notion_synced_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_analysis_runs_game ON analysis_runs(game_url, started_at);
        CREATE INDEX IF NOT EXISTS idx_analysis_runs_status ON analysis_runs(status);

        CREATE TABLE IF NOT EXISTS move_analyses (
            analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id) ON DELETE CASCADE,
            ply INTEGER NOT NULL,
            move_number INTEGER NOT NULL,
            color TEXT NOT NULL,
            san TEXT NOT NULL,
            fen_before TEXT NOT NULL,
            fen_after TEXT NOT NULL,
            best_move TEXT,
            best_pv TEXT,
            score_before_cp INTEGER,
            score_after_cp INTEGER,
            score_before_mate INTEGER,
            score_after_mate INTEGER,
            cpl INTEGER,
            classification TEXT NOT NULL,
            depth INTEGER NOT NULL,
            nodes INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (analysis_id, ply)
        );
        CREATE INDEX IF NOT EXISTS idx_move_analyses_class ON move_analyses(analysis_id, classification);
        """)
        self._migrate_schema()
        self.connection.commit()

    def _migrate_schema(self) -> None:
        run_columns = {
            row["name"]: row
            for row in self.connection.execute("PRAGMA table_info(analysis_runs)")
        }
        if "mate_eval_count" not in run_columns:
            self.connection.execute(
                "ALTER TABLE analysis_runs ADD COLUMN mate_eval_count INTEGER NOT NULL DEFAULT 0"
            )
        if "summary_version" not in run_columns:
            # Version 1 stored combined White+Black CPL summaries, not the account owner's figures.
            self.connection.execute(
                "ALTER TABLE analysis_runs ADD COLUMN summary_version INTEGER NOT NULL DEFAULT 1"
            )

        move_columns = {
            row["name"]: row
            for row in self.connection.execute("PRAGMA table_info(move_analyses)")
        }
        cpl_column = move_columns.get("cpl")
        if cpl_column is not None and int(cpl_column["notnull"]) == 1:
            # Earlier versions coerced mate scores into very large fake centipawn values.
            # Preserve raw rows but make their runs provisional.
            self.connection.execute("DROP INDEX IF EXISTS idx_move_analyses_class")
            self.connection.execute("ALTER TABLE move_analyses RENAME TO move_analyses_legacy")
            self.connection.execute("""
                CREATE TABLE move_analyses (
                    analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id) ON DELETE CASCADE,
                    ply INTEGER NOT NULL,
                    move_number INTEGER NOT NULL,
                    color TEXT NOT NULL,
                    san TEXT NOT NULL,
                    fen_before TEXT NOT NULL,
                    fen_after TEXT NOT NULL,
                    best_move TEXT,
                    best_pv TEXT,
                    score_before_cp INTEGER,
                    score_after_cp INTEGER,
                    score_before_mate INTEGER,
                    score_after_mate INTEGER,
                    cpl INTEGER,
                    classification TEXT NOT NULL,
                    depth INTEGER NOT NULL,
                    nodes INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (analysis_id, ply)
                )
            """)
            self.connection.execute("""
                INSERT INTO move_analyses(
                    analysis_id,ply,move_number,color,san,fen_before,fen_after,best_move,best_pv,
                    score_before_cp,score_after_cp,score_before_mate,score_after_mate,cpl,
                    classification,depth,nodes
                )
                SELECT
                    analysis_id,ply,move_number,color,san,fen_before,fen_after,best_move,best_pv,
                    score_before_cp,score_after_cp,score_before_mate,score_after_mate,cpl,
                    classification,depth,nodes
                FROM move_analyses_legacy
            """)
            self.connection.execute("DROP TABLE move_analyses_legacy")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_move_analyses_class ON move_analyses(analysis_id, classification)"
            )

        # Any earlier completed run used combined-side summaries. Keep the data for reference,
        # but do not count or sync it as a validated owner-only analysis.
        self.connection.execute(
            "UPDATE analysis_runs SET status='provisional' "
            "WHERE status='completed' AND summary_version < 2"
        )

    def create_analysis_run(
        self, game_url: str, engine: str, engine_version: str, depth: int,
        threads: int, hash_mb: int, started_at: str,
    ) -> int:
        cursor = self.connection.execute("""
            INSERT INTO analysis_runs(
                game_url,engine,engine_version,depth,threads,hash_mb,status,summary_version,started_at
            )
            VALUES(?,?,?,?,?,?, 'running', 2, ?)
        """, (game_url, engine, engine_version, depth, threads, hash_mb, started_at))
        self.connection.commit()
        return int(cursor.lastrowid)

    def save_move_analysis(self, row: dict[str, Any]) -> None:
        fields = (
            "analysis_id", "ply", "move_number", "color", "san", "fen_before", "fen_after",
            "best_move", "best_pv", "score_before_cp", "score_after_cp", "score_before_mate",
            "score_after_mate", "cpl", "classification", "depth", "nodes",
        )
        values = [row.get(field) for field in fields]
        placeholders = ",".join("?" for _ in fields)
        columns = ",".join(fields)
        updates = ",".join(
            f"{field}=excluded.{field}" for field in fields if field not in {"analysis_id", "ply"}
        )
        self.connection.execute(
            f"INSERT INTO move_analyses({columns}) VALUES({placeholders}) "
            f"ON CONFLICT(analysis_id,ply) DO UPDATE SET {updates}", values
        )
        self.connection.commit()

    def complete_analysis_run(
        self, analysis_id: int, completed_at: str, moves_analyzed: int,
        average_cpl: float | None, counts: dict[str, int], mate_eval_count: int,
        nodes: int, result_json: str, annotated_pgn: str,
    ) -> None:
        self.connection.execute("""
            UPDATE analysis_runs SET status='completed',summary_version=2,completed_at=?,moves_analyzed=?,average_cpl=?,
            best_count=?,excellent_count=?,good_count=?,inaccuracy_count=?,mistake_count=?,blunder_count=?,
            mate_eval_count=?,nodes=?,result_json=?,annotated_pgn=?,error=NULL
            WHERE analysis_id=?
        """, (
            completed_at, moves_analyzed, average_cpl, counts.get("Best", 0),
            counts.get("Excellent", 0), counts.get("Good", 0), counts.get("Inaccuracy", 0),
            counts.get("Mistake", 0), counts.get("Blunder", 0), mate_eval_count, nodes,
            result_json, annotated_pgn, analysis_id,
        ))
        self.connection.commit()

    def fail_analysis_run(self, analysis_id: int, error: str) -> None:
        self.connection.execute(
            "UPDATE analysis_runs SET status='failed',completed_at=?,error=? WHERE analysis_id=?",
            (_utc_now(), error[:4000], analysis_id),
        )
        self.connection.commit()

    def get_analysis_run(self, analysis_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT ar.*,g.notion_page_id AS game_notion_page_id,g.white_username,g.black_username,"
            "g.my_color,g.end_time FROM analysis_runs ar JOIN games g ON g.game_url=ar.game_url "
            "WHERE ar.analysis_id=?",
            (analysis_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_analysis_moves(self, analysis_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM move_analyses WHERE analysis_id=? ORDER BY ply", (analysis_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def pending_notion_analyses(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT analysis_id FROM analysis_runs WHERE status='completed' AND notion_page_id IS NULL "
            "ORDER BY completed_at LIMIT ?", (limit,)
        ).fetchall()
        return [self.get_analysis_run(int(row["analysis_id"])) for row in rows]

    def set_analysis_notion_page(self, analysis_id: int, page_id: str) -> None:
        self.connection.execute(
            "UPDATE analysis_runs SET notion_page_id=?,notion_synced_at=? WHERE analysis_id=?",
            (page_id, _utc_now(), analysis_id),
        )
        self.connection.commit()

    def count_completed(self) -> int:
        return int(self.connection.execute(
            "SELECT COUNT(*) FROM analysis_runs WHERE status='completed'"
        ).fetchone()[0])
