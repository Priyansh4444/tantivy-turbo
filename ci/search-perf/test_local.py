#!/usr/bin/env python3
import pathlib
import sys
import unittest

# Keep the checkout free of __pycache__ from importing a sibling script.
sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import local  # noqa: E402


class LocalTest(unittest.TestCase):
    def test_summarize_reports_medians_ratio_spread_and_wins(self):
        base = [100.0, 100.0, 100.0, 100.0, 100.0]
        candidate = [80.0, 90.0, 85.0, 110.0, 85.0]
        b, c, ratio, mad, wins = local.summarize(base, candidate)
        self.assertEqual((b, c), (100.0, 85.0))
        self.assertAlmostEqual(ratio, 0.85)
        self.assertAlmostEqual(mad, 0.05 / 0.85)
        self.assertEqual(wins, 4)

    def test_parse_collected_reads_callgrind_total(self):
        stderr = "==1== Events    : Ir\n==1== Collected : 1865500123\n==1==\n"
        self.assertEqual(local.parse_collected(stderr), 1865500123)

    def test_parse_collected_rejects_missing_total(self):
        with self.assertRaises(ValueError):
            local.parse_collected("==1== no summary\n")


if __name__ == "__main__":
    unittest.main()
