import unittest

import chess
import chess.engine

from chesscom_tracker.analysis import _score_cp
from chesscom_tracker.classification import classify_cpl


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

    def test_mate_score_is_not_converted_to_fake_centipawns(self):
        score = chess.engine.PovScore(chess.engine.Mate(5), chess.WHITE)
        self.assertIsNone(_score_cp(score, chess.WHITE))

    def test_centipawn_score_is_returned_unchanged(self):
        score = chess.engine.PovScore(chess.engine.Cp(135), chess.WHITE)
        self.assertEqual(_score_cp(score, chess.WHITE), 135)


if __name__ == "__main__":
    unittest.main()
