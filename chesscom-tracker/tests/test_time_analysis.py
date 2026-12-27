import unittest

from chesscom_tracker.time_analysis import (
    analyze_pgn_time,
    is_time_analysis_eligible,
)


class TimeAnalysisTests(unittest.TestCase):
    def test_fischer_clock_delta_and_increment(self):
        pgn = '''[Event "Test"]
[TimeControl "600+5"]
[Result "*"]

1. e4 {[%clk 0:10:03]} e5 {[%clk 0:10:02]} 2. Nf3 {[%clk 0:10:06]} *
'''
        result = analyze_pgn_time(pgn)
        moves = result["move_times"]
        self.assertEqual(result["status"], "complete")
        self.assertEqual(moves[0]["elapsed_seconds"], 2.0)
        self.assertEqual(moves[1]["elapsed_seconds"], 3.0)
        self.assertEqual(moves[2]["elapsed_seconds"], 2.0)

    def test_emt_is_preferred(self):
        pgn = '''[Event "Test"]
[TimeControl "300"]
[Result "*"]

1. d4 {[%clk 0:04:59] [%emt 2.4]} *
'''
        result = analyze_pgn_time(pgn)
        self.assertEqual(result["move_times"][0]["elapsed_seconds"], 2.4)
        self.assertEqual(result["move_times"][0]["elapsed_source"], "emt")

    def test_multi_period_clock_does_not_guess_elapsed(self):
        pgn = '''[Event "Test"]
[TimeControl "40/7200:3600"]
[Result "*"]

1. e4 {[%clk 1:59:58]} *
'''
        result = analyze_pgn_time(pgn)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["move_times"][0]["elapsed_seconds"])

    def test_missing_clock_is_unavailable(self):
        pgn = '''[Event "Test"]
[TimeControl "600"]
[Result "*"]

1. e4 e5 *
'''
        result = analyze_pgn_time(pgn)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["white"]["clock_moves"], 0)

    def test_clock_after_missing_first_timestamp_is_not_guessed(self):
        pgn = '''[Event "Test"]
[TimeControl "600+5"]
[Result "*"]

1. e4 e5 {[%clk 0:09:58]} 2. Nf3 {[%clk 0:09:50]} *
'''
        result = analyze_pgn_time(pgn)
        white_second_move = result["move_times"][2]
        self.assertIsNone(white_second_move["elapsed_seconds"])
        self.assertEqual(white_second_move["remaining_seconds"], 590.0)

    def test_daily_games_are_excluded_from_time_analysis(self):
        self.assertFalse(is_time_analysis_eligible("daily"))
        self.assertFalse(is_time_analysis_eligible("Daily"))
        self.assertFalse(is_time_analysis_eligible("  DAILY  "))

    def test_live_game_classes_remain_eligible(self):
        for time_class in ("bullet", "blitz", "rapid", "classical", None, "other"):
            with self.subTest(time_class=time_class):
                self.assertTrue(is_time_analysis_eligible(time_class))


if __name__ == "__main__":
    unittest.main()
