import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import chess
import chess.engine

from chesscom_tracker.analysis import analyze_game
from chesscom_tracker.analysis_store import AnalysisStore


class FakeStockfish:
    last_instance = None

    def __init__(self, executable, threads=1, hash_mb=256):
        self.name = "Stockfish Test"
        self.calls = []
        FakeStockfish.last_instance = self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None

    def analyse(self, board, depth, root_moves=None):
        self.calls.append((board.fen(), tuple(root_moves or ())))
        if root_moves:
            move = list(root_moves)[0]
            if board.turn == chess.WHITE:
                cp = 120 if move == chess.Move.from_uci("e2e4") else 40
            else:
                cp = 10
            return {
                "score": chess.engine.PovScore(chess.engine.Cp(cp), board.turn),
                "pv": [move],
                "depth": depth,
                "nodes": 50,
            }

        if board.turn == chess.WHITE:
            move = chess.Move.from_uci("e2e4")
            cp = 120
        else:
            move = chess.Move.from_uci("d7d5")
            cp = 10
        if move not in board.legal_moves:
            move = next(iter(board.legal_moves))
        return {
            "score": chess.engine.PovScore(chess.engine.Cp(cp), board.turn),
            "pv": [move],
            "depth": depth,
            "nodes": 100,
        }


class AnalysisMethodTests(unittest.TestCase):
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
        self.game = {
            "game_url": "https://www.chess.com/game/live/123",
            "my_color": "White",
            "white_username": "BundleChess",
            "black_username": "Opponent",
            "time_class": "rapid",
            "time_control": "600+0",
            "rated": 0,
            "result": "Loss",
            "pgn": '[Event "Test"]\n[White "BundleChess"]\n[Black "Opponent"]\n[Result "0-1"]\n\n1. d4 d5 0-1\n',
        }
        self.connection.execute(
            """INSERT INTO games(
                game_url,white_username,black_username,my_color,time_class,time_control,
                rated,result,pgn
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                self.game["game_url"], self.game["white_username"], self.game["black_username"],
                self.game["my_color"], self.game["time_class"], self.game["time_control"],
                self.game["rated"], self.game["result"], self.game["pgn"],
            ),
        )
        self.connection.commit()
        self.store = AnalysisStore(self.connection)

    def tearDown(self):
        self.connection.close()
        self.temp_dir.cleanup()

    def test_analyzer_compares_best_and_played_from_same_root(self):
        with patch("chesscom_tracker.analysis.StockfishEngine", FakeStockfish):
            result = analyze_game(
                self.store, self.game, Path("fake-stockfish.exe"), depth=12
            )

        moves = self.store.get_analysis_moves(result["analysis_id"])
        self.assertEqual(result["my_side"]["average_cpl"], 80)
        self.assertEqual(result["opponent_side"]["average_cpl"], 0)
        self.assertEqual(moves[0]["best_move"], "e4")
        self.assertEqual(moves[0]["san"], "d4")
        self.assertEqual(moves[0]["best_score_cp"], 120)
        self.assertEqual(moves[0]["played_score_cp"], 40)
        self.assertEqual(moves[0]["cpl"], 80)
        self.assertEqual(moves[0]["classification"], "Inaccuracy")
        self.assertEqual(moves[1]["cpl"], 0)
        self.assertEqual(moves[1]["classification"], "Best")
        self.assertEqual(result["analysis_method"], "symmetric-root-candidate-v2")
        first_root = moves[0]["fen_before"]
        first_root_calls = [call for call in FakeStockfish.last_instance.calls if call[0] == first_root]
        self.assertEqual(len(first_root_calls), 3)
        self.assertEqual(first_root_calls[0][1], ())
        self.assertEqual(first_root_calls[1][1], (chess.Move.from_uci("e2e4"),))
        self.assertEqual(first_root_calls[2][1], (chess.Move.from_uci("d2d4"),))

    def test_partial_analysis_resumes_from_first_unanalyzed_ply(self):
        analysis_id = self.store.create_analysis_run(
            self.game["game_url"], "Stockfish Test", "Stockfish Test",
            12, 1, 256, "2026-12-29T00:00:00+00:00",
        )
        initial_board = chess.Board()
        first_move = chess.Move.from_uci("d2d4")
        before_fen = initial_board.fen()
        initial_board.push(first_move)
        self.store.save_move_analysis({
            "analysis_id": analysis_id,
            "ply": 1,
            "move_number": 1,
            "color": "White",
            "san": "d4",
            "fen_before": before_fen,
            "fen_after": initial_board.fen(),
            "best_move": "e4",
            "best_pv": "1. e4",
            "score_before_cp": 120,
            "score_after_cp": 40,
            "score_before_mate": None,
            "score_after_mate": None,
            "best_score_cp": 120,
            "played_score_cp": 40,
            "best_score_mate": None,
            "played_score_mate": None,
            "score_inversion": 0,
            "cpl": 80,
            "classification": "Inaccuracy",
            "depth": 12,
            "nodes": 150,
        })
        self.store.fail_analysis_run(analysis_id, "simulated interruption")

        with patch("chesscom_tracker.analysis.StockfishEngine", FakeStockfish):
            result = analyze_game(
                self.store, self.game, Path("fake-stockfish.exe"), depth=12, resume=True
            )

        self.assertEqual(result["analysis_id"], analysis_id)
        moves = self.store.get_analysis_moves(analysis_id)
        self.assertEqual(len(moves), 2)
        self.assertEqual(moves[0]["san"], "d4")
        self.assertEqual(moves[1]["san"], "d5")
        self.assertEqual(
            self.store.get_analysis_run(analysis_id)["status"], "completed"
        )


if __name__ == "__main__":
    unittest.main()
