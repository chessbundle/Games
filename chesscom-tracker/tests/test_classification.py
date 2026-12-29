import unittest

import chess
import chess.engine

from chesscom_tracker.analysis import (
    _move_comment,
    _score_cp,
    _summarize_side_moves,
    calculate_move_loss,
)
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

    def test_same_root_best_vs_played_scores_calculate_expected_cpl(self):
        best = chess.engine.PovScore(chess.engine.Cp(120), chess.WHITE)
        played = chess.engine.PovScore(chess.engine.Cp(40), chess.WHITE)

        result = calculate_move_loss(best, played, chess.WHITE)

        self.assertEqual(result["best_score_cp"], 120)
        self.assertEqual(result["played_score_cp"], 40)
        self.assertEqual(result["cpl"], 80)
        self.assertEqual(result["classification"], "Inaccuracy")
        self.assertFalse(result["score_inversion"])

    def test_played_move_matching_best_move_has_zero_cpl(self):
        best = chess.engine.PovScore(chess.engine.Cp(120), chess.WHITE)
        result = calculate_move_loss(best, best, chess.WHITE)
        self.assertEqual(result["cpl"], 0)
        self.assertEqual(result["classification"], "Best")

    def test_score_inversion_is_reported_not_hidden(self):
        # The played-move search should not normally beat the unrestricted best search.
        # If search instability creates this inversion, record it explicitly.
        best = chess.engine.PovScore(chess.engine.Cp(40), chess.WHITE)
        played = chess.engine.PovScore(chess.engine.Cp(90), chess.WHITE)

        result = calculate_move_loss(best, played, chess.WHITE)

        self.assertIsNone(result["cpl"])
        self.assertEqual(result["classification"], "SearchInversion")
        self.assertTrue(result["score_inversion"])

    def test_mate_score_is_not_converted_to_fake_centipawns(self):
        score = chess.engine.PovScore(chess.engine.Mate(5), chess.WHITE)
        self.assertIsNone(_score_cp(score, chess.WHITE))

    def test_mate_candidate_scores_are_reported_separately(self):
        best = chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE)
        played = chess.engine.PovScore(chess.engine.Mate(5), chess.WHITE)

        result = calculate_move_loss(best, played, chess.WHITE)

        self.assertIsNone(result["cpl"])
        self.assertEqual(result["classification"], "MateDistanceLoss")
        self.assertEqual(result["best_score_mate"], 3)
        self.assertEqual(result["played_score_mate"], 5)


    def test_move_allowing_forced_mate_is_mate_blunder(self):
        best = chess.engine.PovScore(chess.engine.Cp(183), chess.WHITE)
        played = chess.engine.PovScore(chess.engine.Mate(-2), chess.WHITE)

        result = calculate_move_loss(best, played, chess.WHITE)

        self.assertIsNone(result["cpl"])
        self.assertEqual(result["classification"], "MateBlunder")
        self.assertEqual(result["played_score_mate"], -2)

    def test_missed_forced_mate_is_distinguished(self):
        best = chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE)
        played = chess.engine.PovScore(chess.engine.Cp(150), chess.WHITE)

        result = calculate_move_loss(best, played, chess.WHITE)

        self.assertEqual(result["classification"], "MissedMate")
        self.assertIsNone(result["cpl"])

    def test_faster_forced_win_is_not_a_mate_distance_loss(self):
        best = chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE)
        played = chess.engine.PovScore(chess.engine.Mate(1), chess.WHITE)

        result = calculate_move_loss(best, played, chess.WHITE)

        self.assertEqual(result["classification"], "SearchInversion")
        self.assertTrue(result["score_inversion"])

    def test_shorter_survival_when_losing_is_mate_distance_loss(self):
        best = chess.engine.PovScore(chess.engine.Mate(-5), chess.WHITE)
        played = chess.engine.PovScore(chess.engine.Mate(-3), chess.WHITE)

        result = calculate_move_loss(best, played, chess.WHITE)

        self.assertEqual(result["classification"], "MateDistanceLoss")
        self.assertIsNone(result["cpl"])

    def test_search_inversion_annotation_is_not_called_mate_evaluation(self):
        comment = _move_comment({
            "score_after_cp": 25,
            "score_after_mate": None,
            "cpl": None,
            "classification": "SearchInversion",
            "score_inversion": True,
            "best_move": "Nf6",
        })
        self.assertIn("CPL N/A (search inversion)", comment)
        self.assertNotIn("mate evaluation", comment.lower())

    def test_summary_counts_mate_events_independently(self):
        summary = _summarize_side_moves([
            {"color": "White", "cpl": 20, "classification": "Excellent"},
            {"color": "White", "cpl": None, "classification": "MateBlunder"},
            {"color": "White", "cpl": None, "classification": "MissedMate"},
            {"color": "White", "cpl": None, "classification": "MateDistanceLoss"},
            {"color": "White", "cpl": None, "classification": "MateEval"},
            {"color": "White", "cpl": None, "classification": "SearchInversion"},
        ])
        self.assertEqual(summary["cpl_moves_analyzed"], 1)
        self.assertEqual(summary["mate_blunder_count"], 1)
        self.assertEqual(summary["missed_mate_count"], 1)
        self.assertEqual(summary["mate_distance_loss_count"], 1)
        self.assertEqual(summary["mate_eval_count"], 1)
        self.assertEqual(summary["mate_related_count"], 4)
        self.assertEqual(summary["score_inversion_count"], 1)

    def test_centipawn_score_is_returned_unchanged(self):
        score = chess.engine.PovScore(chess.engine.Cp(135), chess.WHITE)
        self.assertEqual(_score_cp(score, chess.WHITE), 135)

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


if __name__ == "__main__":
    unittest.main()
