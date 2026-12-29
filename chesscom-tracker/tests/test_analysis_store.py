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
                white_username TEXT, black_username TEXT, end_time INTEGER
            )
        """)
        self.connection.execute(
            "INSERT INTO games(game_url,notion_page_id,white_username,black_username) VALUES(?,?,?,?)",
            ("https://www.chess.com/game/live/123", "notion-game-id", "bundlechess", "opponent"),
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


if __name__ == "__main__":
    unittest.main()
