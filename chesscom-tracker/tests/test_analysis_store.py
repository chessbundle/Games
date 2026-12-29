import sqlite3
import tempfile
import unittest
from pathlib import Path

from chesscom_tracker.analysis_store import AnalysisStore


class AnalysisStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.connection = sqlite3.connect(Path(self.temp_dir.name) / "test.sqlite3")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("""
            CREATE TABLE games (
                game_url TEXT PRIMARY KEY, notion_page_id TEXT,
                white_username TEXT, black_username TEXT, my_color TEXT, end_time INTEGER
            )
        """)
        self.connection.execute(
            "INSERT INTO games(game_url,notion_page_id,white_username,black_username,my_color) VALUES(?,?,?,?,?)",
            ("https://www.chess.com/game/live/123", "notion-game-id", "bundlechess", "opponent", "White"),
        )
        self.connection.commit()
        self.store = AnalysisStore(self.connection)

    def tearDown(self):
        self.connection.close()
        self.temp_dir.cleanup()

    def test_analysis_run_and_move_are_persisted(self):
        analysis_id = self.store.create_analysis_run(
            "https://www.chess.com/game/live/123", "Stockfish 19", "Stockfish 19",
            16, 1, 256, "2026-12-29T00:00:00+00:00",
        )
        self.store.save_move_analysis({
            "analysis_id": analysis_id, "ply": 1, "move_number": 1,
            "color": "White", "san": "e4", "fen_before": "start",
            "fen_after": "after-e4", "best_move": "e4", "best_pv": "e4 e5",
            "score_before_cp": 12, "score_after_cp": 10,
            "score_before_mate": None, "score_after_mate": None,
            "cpl": 2, "classification": "Best", "depth": 16, "nodes": 1000,
        })
        self.store.save_move_analysis({
            "analysis_id": analysis_id, "ply": 2, "move_number": 1,
            "color": "Black", "san": "e5", "fen_before": "after-e4",
            "fen_after": "after-e5", "best_move": "e5", "best_pv": "e5",
            "score_before_cp": None, "score_after_cp": None,
            "score_before_mate": 5, "score_after_mate": 3,
            "cpl": None, "classification": "MateEval", "depth": 16, "nodes": 900,
        })
        self.store.complete_analysis_run(
            analysis_id, "2026-12-29T00:01:00+00:00", 2, 2.0,
            {"Best": 1}, 1, 2900, '{"moves_analyzed":2}', "annotated pgn",
        )
        run = self.store.get_analysis_run(analysis_id)
        moves = self.store.get_analysis_moves(analysis_id)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["moves_analyzed"], 2)
        self.assertEqual(run["mate_eval_count"], 1)
        self.assertEqual(run["game_notion_page_id"], "notion-game-id")
        self.assertEqual(run["my_color"], "White")
        self.assertEqual(run["summary_version"], 2)
        self.assertEqual(moves[0]["classification"], "Best")
        self.assertEqual(moves[0]["cpl"], 2)
        self.assertEqual(moves[1]["classification"], "MateEval")
        self.assertIsNone(moves[1]["cpl"])

    def test_analysis_schema_initialization_is_idempotent(self):
        AnalysisStore(self.connection)
        AnalysisStore(self.connection)
        names = {
            row[0] for row in self.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertIn("analysis_runs", names)
        self.assertIn("move_analyses", names)

    def test_cpl_column_allows_null_mate_evaluations(self):
        cpl = next(
            row for row in self.connection.execute("PRAGMA table_info(move_analyses)")
            if row["name"] == "cpl"
        )
        self.assertEqual(cpl["notnull"], 0)


    def test_completed_combined_side_run_is_marked_provisional(self):
        analysis_id = self.store.create_analysis_run(
            "https://www.chess.com/game/live/123", "Stockfish 19", "Stockfish 19",
            16, 1, 256, "2026-12-29T00:00:00+00:00",
        )
        self.connection.execute(
            "UPDATE analysis_runs SET status='completed',summary_version=1 WHERE analysis_id=?",
            (analysis_id,),
        )
        self.connection.commit()

        AnalysisStore(self.connection)
        run = self.connection.execute(
            "SELECT status,summary_version FROM analysis_runs WHERE analysis_id=?",
            (analysis_id,),
        ).fetchone()
        self.assertEqual(run["status"], "provisional")
        self.assertEqual(run["summary_version"], 1)
        self.assertEqual(self.store.pending_notion_analyses(), [])

    def test_legacy_database_is_migrated_and_old_run_is_preserved_as_provisional(self):
        self.connection.execute("DROP TABLE move_analyses")
        self.connection.execute("DROP TABLE analysis_runs")
        self.connection.executescript("""
            CREATE TABLE analysis_runs (
                analysis_id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_url TEXT NOT NULL,
                engine TEXT NOT NULL,
                engine_version TEXT,
                depth INTEGER NOT NULL,
                threads INTEGER NOT NULL,
                hash_mb INTEGER NOT NULL,
                status TEXT NOT NULL,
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
                nodes INTEGER NOT NULL DEFAULT 0,
                result_json TEXT,
                annotated_pgn TEXT,
                error TEXT,
                notion_page_id TEXT,
                notion_synced_at TEXT
            );
            CREATE TABLE move_analyses (
                analysis_id INTEGER NOT NULL,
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
                cpl INTEGER NOT NULL,
                classification TEXT NOT NULL,
                depth INTEGER NOT NULL,
                nodes INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (analysis_id, ply)
            );
            INSERT INTO analysis_runs(
                analysis_id,game_url,engine,engine_version,depth,threads,hash_mb,status,started_at,
                completed_at,moves_analyzed,average_cpl
            ) VALUES(
                1,'https://www.chess.com/game/live/123','Stockfish 19','Stockfish 19',16,1,256,
                'completed','2026-12-29T00:00:00+00:00','2026-12-29T00:01:00+00:00',1,870.78
            );
            INSERT INTO move_analyses(
                analysis_id,ply,move_number,color,san,fen_before,fen_after,cpl,classification,depth
            ) VALUES(1,1,1,'White','e4','start','after',87078,'Blunder',16);
        """)
        self.connection.commit()

        migrated = AnalysisStore(self.connection)
        run = self.connection.execute(
            "SELECT status,mate_eval_count FROM analysis_runs WHERE analysis_id=1"
        ).fetchone()
        move = self.connection.execute(
            "SELECT cpl FROM move_analyses WHERE analysis_id=1 AND ply=1"
        ).fetchone()
        cpl_column = next(
            row for row in self.connection.execute("PRAGMA table_info(move_analyses)")
            if row["name"] == "cpl"
        )

        self.assertEqual(run["status"], "provisional")
        self.assertEqual(run["mate_eval_count"], 0)
        self.assertEqual(move["cpl"], 87078)
        self.assertEqual(cpl_column["notnull"], 0)
        self.assertEqual(migrated.pending_notion_analyses(), [])


if __name__ == "__main__":
    unittest.main()
