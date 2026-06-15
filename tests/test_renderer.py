from __future__ import annotations

import tempfile
from pathlib import Path
import unittest

from renderer.render import RendererError, render_project, validate_rendered


class RendererTest(unittest.TestCase):
    def test_java17_maven_k8s_renderer_outputs_valid_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = render_project(
                "java17-maven-k8s",
                "payment-gateway",
                output_base=Path(tmpdir),
            )

            output_dir = Path(manifest["output_dir"])
            self.assertEqual(manifest["status"], "passed")
            self.assertEqual(manifest["issues"], [])
            self.assertTrue((output_dir / "Jenkinsfile").exists())
            self.assertTrue((output_dir / "deployment.yaml").exists())

            jenkinsfile = (output_dir / "Jenkinsfile").read_text(encoding="utf-8")
            deployment = (output_dir / "deployment.yaml").read_text(encoding="utf-8")
            service = (output_dir / "service.yaml").read_text(encoding="utf-8")

            self.assertIn("expression { return params.APPLY_CHANGES }", jenkinsfile)
            self.assertIn("input message:", jenkinsfile)
            self.assertNotIn("!params.APPLY_CHANGES", jenkinsfile)
            self.assertIn("docker login \"${params.HARBOR_REGISTRY}\"", jenkinsfile)
            self.assertNotIn("docker login http://", jenkinsfile)
            self.assertNotIn("namespace:", deployment)
            self.assertNotIn("namespace:", service)

    def test_renderer_validator_blocks_manifest_namespace(self) -> None:
        issues = validate_rendered(
            Path("/tmp"),
            {
                "deployment.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: app\n  namespace: default\n",
            },
        )

        self.assertEqual(issues[0]["type"], "manifest_embedded_namespace")

    def test_renderer_validator_blocks_inverted_jenkins_apply_gate(self) -> None:
        issues = validate_rendered(
            Path("/tmp"),
            {
                "Jenkinsfile": "\n".join([
                    "pipeline {",
                    "  stages {",
                    "    stage('Manual Approval') {",
                    "      steps { script { if (!params.APPLY_CHANGES) { input message: 'Apply?' } } }",
                    "    }",
                    "    stage('Deploy Apply') {",
                    "      when { expression { return params.APPLY_CHANGES } }",
                    "      steps { sh 'kubectl apply -f deployment.yaml' }",
                    "    }",
                    "  }",
                    "}",
                ]),
            },
        )

        issue_types = {issue["type"] for issue in issues}
        self.assertIn("jenkins_apply_missing_dual_gate", issue_types)

    def test_renderer_source_templates_keep_namespace_and_apply_gate_rules(self) -> None:
        template_dir = Path("config/cicd/renderers/java17-maven-k8s/templates")
        deployment = (template_dir / "deployment.yaml.tpl").read_text(encoding="utf-8")
        service = (template_dir / "service.yaml.tpl").read_text(encoding="utf-8")
        jenkinsfile = (template_dir / "Jenkinsfile.tpl").read_text(encoding="utf-8")

        self.assertNotIn("namespace:", deployment)
        self.assertNotIn("namespace:", service)
        self.assertIn("stage('Manual Approval')", jenkinsfile)
        self.assertIn("stage('Deploy Apply')", jenkinsfile)
        self.assertGreaterEqual(jenkinsfile.count("expression { return params.APPLY_CHANGES }"), 2)
        self.assertIn("input message:", jenkinsfile)
        self.assertNotIn("!params.APPLY_CHANGES", jenkinsfile)

    def test_missing_project_fails_fast(self) -> None:
        with self.assertRaises(RendererError):
            render_project("java17-maven-k8s", "missing-project")


if __name__ == "__main__":
    unittest.main()
