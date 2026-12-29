from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any


ANALYSIS_SUMMARY_VERSION = 4
ANALYSIS_METHOD = "symmetric-root-candidate-v2"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AnalysisStore:
    """Analysis-only tables and resumable analysis operations over the Tracker database."""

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
            summary_version INTEGER NOT NULL DEFAULT 4,
            analysis_method TEXT NOT NULL DEFAULT 'symmetric-root-candidate-v2',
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
            mate_blunder_count INTEGER NOT NULL DEFAULT 0,
            missed_mate_count INTEGER NOT NULL DEFAULT 0,
            mate_distance_loss_count INTEGER NOT NULL DEFAULT 0,
            score_inversion_count INTEGER NOT NULL DEFAULT 0,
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
            best_score_cp INTEGER,
            played_score_cp INTEGER,
            best_score_mate INTEGER,
            played_score_mate INTEGER,
            score_inversion INTEGER NOT NULL DEFAULT 0,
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
        run_additions = {
            "mate_eval_count": "INTEGER NOT NULL DEFAULT 0",
            "mate_blunder_count": "INTEGER NOT NULL DEFAULT 0",
            "missed_mate_count": "INTEGER NOT NULL DEFAULT 0",
            "mate_distance_loss_count": "INTEGER NOT NULL DEFAULT 0",
            "summary_version": "INTEGER NOT NULL DEFAULT 1",
            "analysis_method": "TEXT",
            "score_inversion_count": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, declaration in run_additions.items():
            if name not in run_columns:
                self.connection.execute(
                    f"ALTER TABLE analysis_runs ADD COLUMN {name} {declaration}"
                )

        move_columns = {
            row["name"]: row
            for row in self.connection.execute("PRAGMA table_info(move_analyses)")
        }
        cpl_column = move_columns.get("cpl")
        if cpl_column is not None and int(cpl_column["notnull"]) == 1:
            # Earlier versions coerced mate scores into very large fake centipawn values.
            # Preserve every row while rebuilding the table with nullable CPL and new score fields.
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
                    best_score_cp INTEGER,
                    played_score_cp INTEGER,
                    best_score_mate INTEGER,
                    played_score_mate INTEGER,
                    score_inversion INTEGER NOT NULL DEFAULT 0,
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
            move_columns = {
                row["name"]: row
                for row in self.connection.execute("PRAGMA table_info(move_analyses)")
            }

        move_additions = {
            "best_score_cp": "INTEGER",
            "played_score_cp": "INTEGER",
            "best_score_mate": "INTEGER",
            "played_score_mate": "INTEGER",
            "score_inversion": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, declaration in move_additions.items():
            if name not in move_columns:
                self.connection.execute(
                    f"ALTER TABLE move_analyses ADD COLUMN {name} {declaration}"
                )

        # Previous methods used asymmetric candidate searches and did not distinguish
        # missed mates from moves that allowed forced mate. Preserve those runs as provisional.
        self.connection.execute(
            "UPDATE analysis_runs SET status='provisional' "
            "WHERE status IN ('completed','running','failed') AND summary_version < ?",
            (ANALYSIS_SUMMARY_VERSION,),
        )
        self.connection.execute(
            "UPDATE analysis_runs SET analysis_method=? "
            "WHERE summary_version >= ? AND analysis_method IS NULL",
            (ANALYSIS_METHOD, ANALYSIS_SUMMARY_VERSION),
        )

    def create_analysis_run(
        self,
        game_url: str,
        engine: str,
        engine_version: str,
        depth: int,
        threads: int,
        hash_mb: int,
        started_at: str,
    ) -> int:
        cursor = self.connection.execute("""
            INSERT INTO analysis_runs(
                game_url,engine,engine_version,depth,threads,hash_mb,status,
                summary_version,analysis_method,started_at
            )
            VALUES(?,?,?,?,?,?, 'running', ?, ?, ?)
        """, (
            game_url, engine, engine_version, depth, threads, hash_mb,
            ANALYSIS_SUMMARY_VERSION, ANALYSIS_METHOD, started_at,
        ))
        self.connection.commit()
        return int(cursor.lastrowid)

    def find_resumable_run(
        self, game_url: str, engine: str, depth: int, threads: int, hash_mb: int
    ) -> dict[str, Any] | None:
        row = self.connection.execute("""
            SELECT * FROM analysis_runs
            WHERE game_url=? AND engine=? AND depth=? AND threads=? AND hash_mb=?
              AND summary_version=? AND analysis_method=?
              AND status IN ('running','failed')
            ORDER BY analysis_id DESC LIMIT 1
        """, (
            game_url, engine, depth, threads, hash_mb,
            ANALYSIS_SUMMARY_VERSION, ANALYSIS_METHOD,
        )).fetchone()
        return dict(row) if row else None

    def retire_incomplete_runs(
        self, game_url: str, engine: str, depth: int, threads: int, hash_mb: int,
        reason: str,
    ) -> int:
        cursor = self.connection.execute(
            "UPDATE analysis_runs SET status='provisional',completed_at=?,error=? "
            "WHERE game_url=? AND engine=? AND depth=? AND threads=? AND hash_mb=? "
            "AND summary_version=? AND analysis_method=? AND status IN ('running','failed')",
            (_utc_now(), reason[:4000], game_url, engine, depth, threads, hash_mb,
             ANALYSIS_SUMMARY_VERSION, ANALYSIS_METHOD),
        )
        self.connection.commit()
        return int(cursor.rowcount)

    def mark_analysis_provisional(self, analysis_id: int, reason: str) -> None:
        self.connection.execute(
            "UPDATE analysis_runs SET status='provisional',completed_at=?,error=? WHERE analysis_id=?",
            (_utc_now(), reason[:4000], analysis_id),
        )
        self.connection.commit()

    def resume_analysis_run(self, analysis_id: int) -> None:
        self.connection.execute("""
            UPDATE analysis_runs SET status='running',completed_at=NULL,error=NULL
            WHERE analysis_id=? AND status IN ('running','failed')
        """, (analysis_id,))
        self.connection.commit()

    def save_move_analysis(self, row: dict[str, Any]) -> None:
        fields = (
            "analysis_id", "ply", "move_number", "color", "san", "fen_before", "fen_after",
            "best_move", "best_pv", "score_before_cp", "score_after_cp", "score_before_mate",
            "score_after_mate", "best_score_cp", "played_score_cp", "best_score_mate",
            "played_score_mate", "score_inversion", "cpl", "classification", "depth", "nodes",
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
        self,
        analysis_id: int,
        completed_at: str,
        moves_analyzed: int,
        average_cpl: float | None,
        counts: dict[str, int],
        mate_eval_count: int,
        score_inversion_count: int,
        nodes: int,
        result_json: str,
        annotated_pgn: str,
    ) -> None:
        self.connection.execute("""
            UPDATE analysis_runs SET status='completed',summary_version=?,analysis_method=?,
            completed_at=?,moves_analyzed=?,average_cpl=?,best_count=?,excellent_count=?,
            good_count=?,inaccuracy_count=?,mistake_count=?,blunder_count=?,mate_eval_count=?,
            mate_blunder_count=?,missed_mate_count=?,mate_distance_loss_count=?,
            score_inversion_count=?,nodes=?,result_json=?,annotated_pgn=?,error=NULL
            WHERE analysis_id=?
        """, (
            ANALYSIS_SUMMARY_VERSION, ANALYSIS_METHOD, completed_at, moves_analyzed,
            average_cpl, counts.get("Best", 0), counts.get("Excellent", 0),
            counts.get("Good", 0), counts.get("Inaccuracy", 0), counts.get("Mistake", 0),
            counts.get("Blunder", 0), mate_eval_count,
            counts.get("MateBlunder", 0), counts.get("MissedMate", 0),
            counts.get("MateDistanceLoss", 0), score_inversion_count, nodes,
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
            "g.my_color,g.end_time,g.time_class,g.rated,g.result,g.opponent,g.opponent_rating,"
            "g.my_rating_before,g.time_control FROM analysis_runs ar "
            "JOIN games g ON g.game_url=ar.game_url WHERE ar.analysis_id=?",
            (analysis_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_analysis_moves(self, analysis_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM move_analyses WHERE analysis_id=? ORDER BY ply", (analysis_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def select_games_for_analysis(
        self,
        limit: int | None = 20,
        from_timestamp: int | None = None,
        to_timestamp_exclusive: int | None = None,
        time_class: str | None = None,
        rated_only: bool = False,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        clauses = ["g.pgn IS NOT NULL", "g.my_color IN ('White','Black')"]
        params: list[Any] = []
        if from_timestamp is not None:
            clauses.append("g.end_time >= ?")
            params.append(from_timestamp)
        if to_timestamp_exclusive is not None:
            clauses.append("g.end_time < ?")
            params.append(to_timestamp_exclusive)
        if time_class:
            clauses.append("LOWER(g.time_class) = ?")
            params.append(time_class.lower())
        if rated_only:
            clauses.append("g.rated = 1")
        if not force:
            clauses.append("""
                NOT EXISTS (
                    SELECT 1 FROM analysis_runs ar
                    WHERE ar.game_url=g.game_url AND ar.status='completed'
                      AND ar.summary_version>=? AND ar.analysis_method=?
                )
            """)
            params.extend([ANALYSIS_SUMMARY_VERSION, ANALYSIS_METHOD])

        sql = "SELECT g.* FROM games g WHERE " + " AND ".join(clauses)
        sql += " ORDER BY g.end_time DESC, g.game_url"
        if limit is not None:
            if limit < 1:
                raise ValueError("Analysis batch limit must be greater than zero.")
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(row) for row in self.connection.execute(sql, params).fetchall()]

    def pending_notion_analyses(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT analysis_id FROM analysis_runs WHERE status='completed' "
            "AND summary_version>=? AND analysis_method=? AND notion_page_id IS NULL "
            "ORDER BY completed_at LIMIT ?",
            (ANALYSIS_SUMMARY_VERSION, ANALYSIS_METHOD, limit),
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
            "SELECT COUNT(*) FROM analysis_runs WHERE status='completed' "
            "AND summary_version>=? AND analysis_method=?",
            (ANALYSIS_SUMMARY_VERSION, ANALYSIS_METHOD),
        ).fetchone()[0])

    def count_analysis_runs(self, status: str | None = None) -> int:
        if status is None:
            row = self.connection.execute("SELECT COUNT(*) FROM analysis_runs").fetchone()
        else:
            row = self.connection.execute(
                "SELECT COUNT(*) FROM analysis_runs WHERE status=?", (status,)
            ).fetchone()
        return int(row[0])

    def list_recent_analysis_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.connection.execute("""
            SELECT ar.analysis_id,ar.game_url,ar.engine,ar.depth,ar.status,
                   ar.summary_version,ar.started_at,ar.completed_at,ar.average_cpl,
                   g.white_username,g.black_username,g.my_color,g.end_time,g.time_class
            FROM analysis_runs ar JOIN games g ON g.game_url=ar.game_url
            ORDER BY ar.analysis_id DESC LIMIT ?
        """, (limit,)).fetchall()
        return [dict(row) for row in rows]
