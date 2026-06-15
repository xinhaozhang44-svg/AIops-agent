from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from core.step_planner import plan_executable_steps


class StepPlannerLlmTest(unittest.TestCase):
    def test_plan_executable_steps_uses_llm_structured_plan(self) -> None:
        llm_response = {
            "steps": [
                "生成 kube-prometheus-stack values.yaml",
                "生成 ServiceMonitor 和 PodMonitor 示例",
                "生成 dry-run 部署脚本",
            ],
            "acceptance_criteria": [
                {
                    "id": "app_monitoring",
                    "description": "必须包含业务应用 ServiceMonitor 或 PodMonitor 示例",
                    "severity": "high",
                    "evidence": "ServiceMonitor/PodMonitor manifest",
                }
            ],
            "required_artifacts": [
                {
                    "path": "values.yaml",
                    "purpose": "Helm values for kube-prometheus-stack",
                }
            ],
            "risk_controls": [
                {
                    "control": "dry-run by default",
                    "reason": "avoid real cluster changes during preview",
                }
            ],
        }

        with patch("llm.chat", return_value=json.dumps(llm_response, ensure_ascii=False)) as chat_mock:
            result = plan_executable_steps(
                "生成企业级 Prometheus 监控配置",
                {"route": "code_generation", "operation": "script_generate"},
                {
                    "route": "code_generation",
                    "operation": "script_generate",
                    "execution_mode": "script_generate",
                    "params": {
                        "script_goal": "生成企业级 Prometheus 监控配置",
                        "k8s_version": "1.28",
                    },
                },
            )

        self.assertEqual(result["steps"], llm_response["steps"])
        self.assertEqual(result["acceptance_criteria"][0]["id"], "app_monitoring")
        self.assertEqual(result["required_artifacts"][0]["path"], "values.yaml")
        self.assertEqual(result["risk_controls"][0]["control"], "dry-run by default")
        prompt = chat_mock.call_args.args[0]
        self.assertIn("executor 可生成、judge 可审计", prompt)
        self.assertIn("acceptance_criteria", prompt)
        self.assertIn("k8s_version", prompt)

    def test_plan_executable_steps_fails_without_steps(self) -> None:
        with patch("llm.chat", return_value=json.dumps({"steps": []})):
            with self.assertRaisesRegex(ValueError, "no executable steps"):
                plan_executable_steps(
                    "生成配置",
                    {"route": "code_generation"},
                    {"params": {}},
                )


if __name__ == "__main__":
    unittest.main()
