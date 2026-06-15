from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.review_history import append_review_errors, load_review_history


class ReviewHistoryTest(unittest.TestCase):
    def test_append_and_load_route_review_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("core.review_history.HISTORY_DIR", Path(tmpdir)):
                append_review_errors(
                    route="cicd_pipeline_config",
                    attempt=2,
                    judge_report={"issues": []},
                    critic_report={
                        "issues": [
                            {
                                "type": "logic_error",
                                "severity": "high",
                                "file": "Dockerfile",
                                "expected": "COPY target/*.jar app.jar",
                                "actual": "COPY target/app.jar app.jar",
                                "reason": "Maven jar name is not fixed",
                                "suggestion": "Use wildcard COPY",
                            }
                        ]
                    },
                )

                history = load_review_history("cicd_pipeline_config")

        self.assertEqual(len(history), 1)
        self.assertIn("critic", history[0])
        self.assertIn("Dockerfile", history[0])
        self.assertIn("Maven jar", history[0])


if __name__ == "__main__":
    unittest.main()
