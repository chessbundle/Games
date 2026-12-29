import unittest
from pathlib import Path
from unittest.mock import Mock

import chess
import chess.engine

from chesscom_tracker.engine import StockfishConnectionError, StockfishEngine


class EngineWrapperTests(unittest.TestCase):
    def setUp(self):
        self.engine = StockfishEngine(Path("unused-stockfish.exe"))
        self.engine.engine = Mock()
        self.engine.engine.analyse.return_value = {
            "score": chess.engine.PovScore(chess.engine.Cp(25), chess.WHITE),
            "pv": [chess.Move.from_uci("e2e4")],
            "depth": 12,
            "nodes": 100,
        }

    def test_depth_and_restricted_root_moves_are_forwarded(self):
        board = chess.Board()
        move = chess.Move.from_uci("e2e4")

        result = self.engine.analyse(board, 12, root_moves=[move])

        self.assertEqual(result["depth"], 12)
        args, kwargs = self.engine.engine.analyse.call_args
        self.assertEqual(args[0], board)
        self.assertIsInstance(args[1], chess.engine.Limit)
        self.assertEqual(args[1].depth, 12)
        self.assertEqual(kwargs["root_moves"], [move])

    def test_unrestricted_search_passes_no_root_move_filter(self):
        board = chess.Board()
        self.engine.analyse(board, 10)
        _, kwargs = self.engine.engine.analyse.call_args
        self.assertIsNone(kwargs["root_moves"])

    def test_illegal_restricted_move_is_rejected(self):
        board = chess.Board()
        illegal = chess.Move.from_uci("e7e5")
        with self.assertRaisesRegex(ValueError, "illegal"):
            self.engine.analyse(board, 10, root_moves=[illegal])

    def test_empty_restricted_move_list_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "at least one"):
            self.engine.analyse(chess.Board(), 10, root_moves=[])

    def test_unstarted_engine_is_rejected(self):
        engine = StockfishEngine(Path("unused-stockfish.exe"))
        with self.assertRaises(StockfishConnectionError):
            engine.analyse(chess.Board(), 10)


if __name__ == "__main__":
    unittest.main()
