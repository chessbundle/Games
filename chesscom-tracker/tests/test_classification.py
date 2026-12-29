import unittest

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


if __name__ == "__main__":
    unittest.main()
