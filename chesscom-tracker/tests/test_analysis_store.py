import sqlite3
import tempfile
import unittest
from pathlib import Path

from chesscom_tracker.analysis_store import ANALYSIS_METHOD, ANALYSIS_SUMMARY_VERSION, AnalysisStore


class AnalysisStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.connection = sqlite3.connect(Path(self.temp_dir.name) / "test.sqlite3")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("""
            CREATE TABLE games (
                game_url TEXT PRIMARY KEY, notion_page_id TEXT,
                white_username TEXT, black_username TEXT, my_color TEXT,
                end_time INTEGER, time_class TEXT, rated INTEGER, pgn TEXT,
                result TEXT, opponent TEXT, opponent_rating INTEGER,
                my_rating_before INTEGER, time_control TEXT
            )
        """)
        self._insert_game(
            "https://www.chess.com/game/live/123",
            "Rapid", 0, "2026-12-29T00:00:00Z", "White",
        )
        self.store = AnalysisStore(self.connection)

    def _insert_game(self, url, time_class, rated, played_at, my_color="White"):
        import datetime
        timestamp = int(datetime.datetime.fromisoformat(
            played_at.replace("Z", "+00:00")
        ).timestamp())
        self.connection.execute(
            """INSERT INTO games(
                game_url,notion_page_id,white_username,black_username,my_color,end_time,
                time_class,rated,pgn,result,opponent,opponent_rating,my_rating_before,time_control
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                url, "notion-game-id", "bundlechess", "opponent", my_color,
                timestamp, time_class, rated, '[Event "Test"]\n\n1. e4 e5 *\n',
                "Loss", "opponent", 1500, 1500, "600+0",
            ),
        )
        self.connection.commit()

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
            "best_score_cp": 12, "played_score_cp": 10,
            "best_score_mate": None, "played_score_mate": None,
            "score_inversion": 0, "cpl": 2, "classification": "Best",
            "depth": 16, "nodes": 1000,
        })
        self.store.save_move_analysis({
            "analysis_id": analysis_id, "ply": 2, "move_number": 1,
            "color": "Black", "san": "e5", "fen_before": "after-e4",
            "fen_after": "after-e5", "best_move": "e5", "best_pv": "e5",
            "score_before_cp": None, "score_after_cp": None,
            "score_before_mate": 5, "score_after_mate": 3,
            "best_score_cp": None, "played_score_cp": None,
            "best_score_mate": 5, "played_score_mate": 3,
            "score_inversion": 0, "cpl": None, "classification": "MateEval",
            "depth": 16, "nodes": 900,
        })
        self.store.complete_analysis_run(
            analysis_id, "2026-12-29T00:01:00+00:00", 2, 2.0,
            {"Best": 1, "MateBlunder": 1, "MissedMate": 2, "MateDistanceLoss": 3},
            1, 0, 2900, '{"moves_analyzed":2}', "annotated pgn",
        )
        run = self.store.get_analysis_run(analysis_id)
        moves = self.store.get_analysis_moves(analysis_id)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["moves_analyzed"], 2)
        self.assertEqual(run["mate_eval_count"], 1)
        self.assertEqual(run["mate_blunder_count"], 1)
        self.assertEqual(run["missed_mate_count"], 2)
        self.assertEqual(run["mate_distance_loss_count"], 3)
        self.assertEqual(run["game_notion_page_id"], "notion-game-id")
        self.assertEqual(run["my_color"], "White")
        self.assertEqual(run["summary_version"], ANALYSIS_SUMMARY_VERSION)
        self.assertEqual(run["analysis_method"], ANALYSIS_METHOD)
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

    def test_incomplete_run_is_found_for_resume(self):
        analysis_id = self.store.create_analysis_run(
            "https://www.chess.com/game/live/123", "Stockfish 19", "Stockfish 19",
            16, 1, 256, "2026-12-29T00:00:00+00:00",
        )
        self.connection.execute(
            "UPDATE analysis_runs SET status='failed' WHERE analysis_id=?", (analysis_id,)
        )
        self.connection.commit()
        found = self.store.find_resumable_run(
            "https://www.chess.com/game/live/123", "Stockfish 19", 16, 1, 256
        )
        self.assertEqual(found["analysis_id"], analysis_id)
        self.store.resume_analysis_run(analysis_id)
        self.assertEqual(
            self.store.get_analysis_run(analysis_id)["status"], "running"
        )

    def test_game_selection_filters_and_skips_completed_current_method(self):
        self._insert_game(
            "https://www.chess.com/game/daily/222", "Daily", 1,
            "2026-12-28T00:00:00Z", "Black",
        )
        self._insert_game(
            "https://www.chess.com/game/live/333", "Blitz", 1,
            "2026-12-27T00:00:00Z", "White",
        )
        rows = self.store.select_games_for_analysis(limit=None)
        self.assertEqual(len(rows), 3)

        rated = self.store.select_games_for_analysis(limit=None, rated_only=True)
        self.assertEqual(len(rated), 2)

        daily = self.store.select_games_for_analysis(limit=None, time_class="daily")
        self.assertEqual(len(daily), 1)
        self.assertIn("/daily/", daily[0]["game_url"])

        analysis_id = self.store.create_analysis_run(
            "https://www.chess.com/game/live/123", "Stockfish 19", "Stockfish 19",
            16, 1, 256, "2026-12-29T00:00:00+00:00",
        )
        self.store.complete_analysis_run(
            analysis_id, "2026-12-29T00:01:00+00:00", 2, 1.0,
            {"Best": 2}, 0, 0, 1000, "{}", "pgn",
        )
        rows_after = self.store.select_games_for_analysis(limit=None)
        self.assertNotIn("https://www.chess.com/game/live/123", [row["game_url"] for row in rows_after])

    def test_legacy_v2_runs_are_preserved_as_provisional(self):
        self.connection.execute("""
            CREATE TABLE analysis_runs_legacy_test (
                summary_version INTEGER, status TEXT
            )
        """)
        analysis_id = self.store.create_analysis_run(
            "https://www.chess.com/game/live/123", "Stockfish 19", "Stockfish 19",
            16, 1, 256, "2026-12-29T00:00:00+00:00",
        )
        self.connection.execute(
            "UPDATE analysis_runs SET summary_version=3,analysis_method='same-position-root-move-v1',status='completed' WHERE analysis_id=?",
            (analysis_id,),
        )
        self.connection.commit()
        AnalysisStore(self.connection)
        run = self.connection.execute(
            "SELECT status,summary_version FROM analysis_runs WHERE analysis_id=?",
            (analysis_id,),
        ).fetchone()
        self.assertEqual(run["status"], "provisional")
        self.assertEqual(run["summary_version"], 3)
        self.assertEqual(self.store.pending_notion_analyses(), [])
        self.assertEqual(self.store.count_completed(), 0)


if __name__ == "__main__":
    unittest.main()
