import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from chesscom_tracker.cli import _export_analysis, build_parser


class FakeAnalysisStore:
    def get_analysis_run(self, analysis_id):
        if analysis_id != 3:
            return None
        return {
            "analysis_id": 3,
            "game_url": "https://www.chess.com/game/live/190960390066",
            "white_username": "BundleChess",
            "black_username": "dangnity",
            "my_color": "White",
            "engine": "Stockfish 19",
            "engine_version": "Stockfish 19",
            "depth": 16,
            "threads": 1,
            "hash_mb": 256,
            "status": "completed",
            "summary_version": 2,
            "started_at": "2026-12-29T00:00:00+00:00",
            "completed_at": "2026-12-29T00:01:00+00:00",
            "moves_analyzed": 2,
            "average_cpl": 20.0,
            "best_count": 1,
            "excellent_count": 0,
            "good_count": 0,
            "inaccuracy_count": 1,
            "mistake_count": 0,
            "blunder_count": 0,
            "mate_eval_count": 0,
            "nodes": 1000,
            "error": None,
            "result_json": json.dumps({
                "my_side": {"average_cpl": 20.0},
                "opponent_side": {"average_cpl": 15.0},
            }),
            "annotated_pgn": '[Event "Test"]\n\n1. e4 e5 *\n',
        }

    def get_analysis_moves(self, analysis_id):
        return [
            {
                "analysis_id": 3, "ply": 1, "move_number": 1, "color": "White",
                "san": "e4", "best_move": "e4", "best_pv": "e4 e5",
                "score_before_cp": 15, "score_after_cp": 10,
                "score_before_mate": None, "score_after_mate": None,
                "cpl": 5, "classification": "Best", "depth": 16, "nodes": 500,
                "fen_before": "start", "fen_after": "after-e4",
            },
            {
                "analysis_id": 3, "ply": 2, "move_number": 1, "color": "Black",
                "san": "e5", "best_move": "e5", "best_pv": "e5",
                "score_before_cp": 10, "score_after_cp": -5,
                "score_before_mate": None, "score_after_mate": None,
                "cpl": 15, "classification": "Inaccuracy", "depth": 16, "nodes": 500,
                "fen_before": "after-e4", "fen_after": "after-e5",
            },
        ]


class AnalysisExportTests(unittest.TestCase):
    def test_analysis_export_writes_json_csv_and_annotated_pgn(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = SimpleNamespace(export_dir=Path(tmp))
            paths = _export_analysis(FakeAnalysisStore(), 3, settings)
            self.assertEqual(len(paths), 3)

            details = json.loads(Path(paths[0]).read_text(encoding="utf-8"))
            self.assertEqual(details["analysis_run"]["analysis_id"], 3)
            self.assertEqual(len(details["moves"]), 2)
            self.assertEqual(details["summary"]["my_side"]["average_cpl"], 20.0)

            with Path(paths[1]).open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["best_move"], "e4")

            pgn = Path(paths[2]).read_text(encoding="utf-8")
            self.assertIn('1. e4 e5', pgn)

    def test_analysis_export_rejects_missing_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = SimpleNamespace(export_dir=Path(tmp))
            with self.assertRaisesRegex(RuntimeError, "does not exist"):
                _export_analysis(FakeAnalysisStore(), 99, settings)


    def test_batch_command_supports_all_games_and_filters(self):
        args = build_parser().parse_args([
            "analyze-batch", "--all", "--from-date", "2026-01-01",
            "--to-date", "2026-12-29", "--time-class", "rapid", "--rated-only",
        ])
        self.assertEqual(args.command, "analyze-batch")
        self.assertTrue(args.all)
        self.assertEqual(args.time_class, "rapid")
        self.assertTrue(args.rated_only)

    def test_batch_default_limit_is_twenty(self):
        args = build_parser().parse_args(["analyze-batch"])
        self.assertFalse(args.all)
        self.assertEqual(args.limit, 20)

    def test_analysis_list_command_is_registered(self):
        args = build_parser().parse_args(["analysis-list", "--limit", "5"])
        self.assertEqual(args.command, "analysis-list")
        self.assertEqual(args.limit, 5)

    def test_analysis_export_command_is_registered(self):
        args = build_parser().parse_args(["analysis-export", "--analysis-id", "3"])
        self.assertEqual(args.command, "analysis-export")
        self.assertEqual(args.analysis_id, 3)


if __name__ == "__main__":
    unittest.main()
