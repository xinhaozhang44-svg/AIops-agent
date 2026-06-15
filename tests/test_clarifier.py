from __future__ import annotations

import unittest
from unittest.mock import patch

from core.clarifier import ask_missing_params_with_metadata, ask_project_id_for_writeback


class ClarifierTest(unittest.TestCase):
    def test_first_plain_value_is_used_for_first_missing_param(self) -> None:
        values = iter([
            "http://git/root/app.git",
            "pom.xml",
            "pom_path",
        ])
        with patch("core.clarifier._read_line", side_effect=lambda prompt: next(values)):
            result = ask_missing_params_with_metadata(
                missing_params=["git_url", "pom_path"],
                required_param_details=[
                    {"name": "git_url", "description": "Git URL", "example": "http://git/root/app.git"},
                    {"name": "pom_path", "description": "POM", "example": "pom.xml"},
                ],
                user_request="发布 app",
                current_params={},
            )

        self.assertEqual(result["answers"]["git_url"], "http://git/root/app.git")
        self.assertEqual(result["answers"]["pom_path"], "pom.xml")
        self.assertEqual(result["persistable_params"], ["git_url"])

    def test_batch_key_value_answers_are_parsed_without_llm(self) -> None:
        values = iter([
            "git_url=http://git/root/app.git\nmetrics_path=/actuator/prometheus\ncpu_limit=750m\nmemory_limit=1Gi",
            "cpu_limit,memory_limit",
        ])
        with patch("core.clarifier._read_line", side_effect=lambda prompt: next(values)):
            result = ask_missing_params_with_metadata(
                missing_params=["git_url", "metrics_path", "cpu_limit", "memory_limit"],
                required_param_details=[
                    {"name": "git_url", "description": "Git URL", "example": "http://git/root/app.git"},
                    {"name": "metrics_path", "description": "Metrics path", "example": "/actuator/prometheus"},
                    {"name": "cpu_limit", "description": "CPU limit", "example": "750m"},
                    {"name": "memory_limit", "description": "Memory limit", "example": "1Gi"},
                ],
                user_request="发布 app",
                current_params={},
            )

        self.assertEqual(result["answers"]["git_url"], "http://git/root/app.git")
        self.assertEqual(result["answers"]["metrics_path"], "/actuator/prometheus")
        self.assertEqual(result["answers"]["cpu_limit"], "750m")
        self.assertEqual(result["answers"]["memory_limit"], "1Gi")
        self.assertEqual(result["persistable_params"], ["git_url", "metrics_path"])

    def test_batch_semicolon_answers_support_single_line_terminal_input(self) -> None:
        raw = (
            "git_url=http://git/root/app.git; "
            "pom_path=pom.xml; "
            "container_port=8080; "
            "metrics_path=/actuator/prometheus; "
            "resource_limits=cpu=1000m,memory=1024Mi"
        )
        values = iter([raw, ""])
        with patch("core.clarifier._read_line", side_effect=lambda prompt: next(values)):
            result = ask_missing_params_with_metadata(
                missing_params=["git_url", "pom_path", "container_port", "metrics_path", "resource_limits"],
                required_param_details=[
                    {"name": "git_url", "description": "Git URL", "example": "http://git/root/app.git"},
                    {"name": "pom_path", "description": "POM", "example": "pom.xml"},
                    {"name": "container_port", "description": "Port", "example": "8080"},
                    {"name": "metrics_path", "description": "Metrics path", "example": "/actuator/prometheus"},
                    {"name": "resource_limits", "description": "Resources", "example": "cpu=1000m,memory=1024Mi"},
                ],
                user_request="发布 app",
                current_params={},
            )

        self.assertEqual(result["answers"]["git_url"], "http://git/root/app.git")
        self.assertEqual(result["answers"]["pom_path"], "pom.xml")
        self.assertEqual(result["answers"]["container_port"], 8080)
        self.assertEqual(result["answers"]["metrics_path"], "/actuator/prometheus")
        self.assertEqual(result["answers"]["resource_limits"], "cpu=1000m,memory=1024Mi")
        self.assertEqual(result["persistable_params"], [
            "container_port",
            "git_url",
            "metrics_path",
            "pom_path",
            "resource_limits",
        ])

    def test_project_id_writeback_prompt_uses_explicit_input(self) -> None:
        values = iter(["hanshuaishuai"])
        with patch("core.clarifier._read_line", side_effect=lambda prompt: next(values)):
            self.assertEqual(ask_project_id_for_writeback(""), "hanshuaishuai")

    def test_project_id_writeback_prompt_accepts_current_on_empty_input(self) -> None:
        values = iter([""])
        with patch("core.clarifier._read_line", side_effect=lambda prompt: next(values)):
            self.assertEqual(ask_project_id_for_writeback("xzs"), "xzs")


if __name__ == "__main__":
    unittest.main()
