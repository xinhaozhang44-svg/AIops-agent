from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from core.critic import _artifact_for_prompt, critic


class CriticVerdictTest(unittest.TestCase):
    def test_llm_verdict_failed_controls_report_status(self) -> None:
        with patch("core.critic._llm_critic", return_value={
            "verdict": "failed",
            "issues": [
                {
                    "type": "invalid_artifact",
                    "severity": "high",
                    "reason": "产物无法达成用户目标",
                    "suggestion": "重新生成有效产物",
                    "need_user_input": False,
                    "param": None,
                }
            ],
        }):
            report = critic(
                {"user_request": "生成一个通用脚本", "params": {}},
                {"artifact": {"steps": ["step"], "generated_files": {"README.md": "fallback"}}},
            )

        self.assertEqual(report["verdict"], "failed")
        self.assertEqual(report["status"], "failed")

    def test_llm_verdict_passed_controls_report_status(self) -> None:
        with patch("core.critic._llm_critic", return_value={
            "verdict": "passed",
            "issues": [],
        }):
            report = critic(
                {"user_request": "生成一个通用脚本", "params": {}},
                {"artifact": {"steps": ["step"], "generated_files": {"script.sh": "echo ok"}}},
            )

        self.assertEqual(report["verdict"], "passed")
        self.assertEqual(report["status"], "passed")

    def test_local_empty_steps_precheck_fails_without_llm(self) -> None:
        with patch("core.critic._llm_critic") as mocked:
            report = critic(
                {"user_request": "生成一个通用脚本", "params": {}},
                {"artifact": {"steps": [], "generated_files": {"script.sh": "echo ok"}}},
            )

        mocked.assert_not_called()
        self.assertEqual(report["verdict"], "failed")
        self.assertEqual(report["status"], "failed")

    def test_long_generated_file_preview_includes_tail(self) -> None:
        long_script = "start\n" + ("x" * 20000) + "\nreal-file-end\n"
        prompt_artifact = _artifact_for_prompt({
            "artifact": {
                "generated_files": {
                    "script.sh": long_script,
                },
            },
        })

        preview = prompt_artifact["generated_file_previews"]["script.sh"]
        self.assertIn("PROMPT_PREVIEW_TRUNCATED", preview)
        self.assertIn("real-file-end", preview)
        self.assertTrue(prompt_artifact["generated_file_meta"][0]["truncated_in_prompt"])
        self.assertTrue(prompt_artifact["generated_file_meta"][0]["preview_includes_file_tail"])

    def test_critic_prompt_asks_for_all_issues_and_uses_compact_inputs(self) -> None:
        llm_response = {
            "verdict": "failed",
            "issues": [
                {
                    "type": "logic_error",
                    "severity": "high",
                    "file": "Dockerfile",
                    "expected": "COPY target/*.jar app.jar",
                    "actual": "COPY target/app.jar app.jar",
                    "reason": "Maven 默认产物不固定为 app.jar",
                    "suggestion": "使用通配符或在 Jenkinsfile 中重命名",
                    "need_user_input": False,
                    "param": None,
                }
            ],
        }
        with patch("llm.chat", return_value=json.dumps(llm_response, ensure_ascii=False)) as chat_mock:
            report = critic(
                {
                    "route": "cicd_pipeline_config",
                    "params": {"image_name": "payment-service"},
                    "review_history": [{"file": "Dockerfile", "reason": "old issue"}],
                },
                {
                    "artifact": {
                        "steps": ["generate"],
                        "generated_files": {
                            "Dockerfile": "COPY target/app.jar app.jar",
                        },
                    },
                },
            )

        self.assertEqual(report["issues"][0]["file"], "Dockerfile")
        prompt = chat_mock.call_args.args[0]
        self.assertIn("一次性返回所有确定问题", prompt)
        self.assertIn("review_history", prompt)
        self.assertNotIn("selected_flow", prompt)


if __name__ == "__main__":
    unittest.main()
