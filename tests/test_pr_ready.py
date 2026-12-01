import subprocess
import sys
from pathlib import Path
import unittest


class PullRequestReadinessTest(unittest.TestCase):
    def test_repository_has_no_binary_diff_or_conflict_markers(self):
        if not (Path(__file__).resolve().parents[1] / '.git').exists():
            self.skipTest('Source snapshot has no Git history; PR diff checks require a checkout')
        result = subprocess.run(
            [sys.executable, "scripts/check_pr_ready.py"], capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PR-ready", result.stdout)


if __name__ == "__main__":
    unittest.main()
