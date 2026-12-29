import unittest

import chess
import chess.engine

from chesscom_tracker.analysis import _score_cp
from chesscom_tracker.classification import classify_cpl
from chesscom_tracker.analysis import _summarize_side_moves


class ClassificationTests(unittest.TestCase):
    def test_tracker_cpl_thresholds(self):
        cases = {
            0: "Best", 10: "Best",
            11: "Excellent", 30: "Excellent",
            31: "Good", 60: "Good",
            61: "Inaccuracy", 100: "Inaccuracy",
            101: "Mistake", 200: "Mistake",
            201: "Blunder",
        }
        for cpl, expected in cases.items():
            with self.subTest(cpl=cpl):
                self.assertEqual(classify_cpl(cpl), expected)


    def test_side_summaries_are_independent(self):
        moves = [
            {"color": "White", "cpl": 10, "classification": "Best"},
            {"color": "White", "cpl": 100, "classification": "Inaccuracy"},
            {"color": "Black", "cpl": 50, "classification": "Good"},
            {"color": "Black", "cpl": None, "classification": "MateEval"},
        ]
        white = _summarize_side_moves([move for move in moves if move["color"] == "White"])
        black = _summarize_side_moves([move for move in moves if move["color"] == "Black"])

        self.assertEqual(white["moves"], 2)
        self.assertEqual(white["average_cpl"], 55)
        self.assertEqual(white["mate_eval_count"], 0)
        self.assertEqual(white["counts"]["Best"], 1)
        self.assertEqual(white["counts"]["Inaccuracy"], 1)

        self.assertEqual(black["moves"], 2)
        self.assertEqual(black["average_cpl"], 50)
        self.assertEqual(black["mate_eval_count"], 1)
        self.assertEqual(black["cpl_moves_analyzed"], 1)
        self.assertEqual(black["counts"]["Good"], 1)

    def test_mate_score_is_not_converted_to_fake_centipawns(self):
        score = chess.engine.PovScore(chess.engine.Mate(5), chess.WHITE)
        self.assertIsNone(_score_cp(score, chess.WHITE))

    def test_centipawn_score_is_returned_unchanged(self):
        score = chess.engine.PovScore(chess.engine.Cp(135), chess.WHITE)
        self.assertEqual(_score_cp(score, chess.WHITE), 135)


if __name__ == "__main__":
    unittest.main()
