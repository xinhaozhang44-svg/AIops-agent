from __future__ import annotations

import unittest

from core.domain_param_loader import resolve_domain_params, _explicit_param_values
from core.domain_registry import load_domain, load_registry


class ParamResolverTest(unittest.TestCase):

    def test_domain_cicd_context_does_not_expose_plaintext_secret_values(self) -> None:
        registry = load_registry()
        domain = load_domain("cicd_pipeline_config")
        route_decision = {
            "route": "cicd_pipeline_config",
            "domain": "cicd_pipeline_config",
            "operation": "cicd_pipeline_config",
            "execution_mode": "script_generate",
        }

        context = resolve_domain_params(
            "发布 xzs version 1.0",
            route_decision,
            domain,
            registry,
        )

        params = context["params"]
        self.assertIn("gitlab_credentials_id", params)
        self.assertIn("harbor_credentials_id", params)
        self.assertNotIn("token", params)
        self.assertNotIn("password", params)
        self.assertNotIn("kubeconfig", params)
        self.assertNotIn("username", params)
        self.assertNotIn("user", params)

    def test_domain_param_extraction_keeps_image_tag_and_stops_at_chinese_period(self) -> None:
        registry = load_registry()

        values = _explicit_param_values(
            "image_tag=20260607-153000-a1b2c3d jenkins_url=https://jenkins.example.com。Jenkinsfile stage 要清晰，禁止 latest",
            registry,
        )

        self.assertEqual(values["app.image_tag"], "20260607-153000-a1b2c3d")
        self.assertEqual(values["jenkins.url"], "https://jenkins.example.com")


    def test_k8s_request_extracts_common_deploy_values(self) -> None:
        registry = load_registry()

        values = _explicit_param_values(
            "部署 SpringBoot 应用到 K8s，3副本，NodePort暴露，限制CPU 500m、内存512Mi。",
            registry,
        )

        self.assertEqual(values["app.replicas"], 3)
        self.assertEqual(values["app.service_type"], "NodePort")
        self.assertEqual(values["k8s.cpu_limit"], "500m")
        self.assertEqual(values["k8s.memory_limit"], "512Mi")


if __name__ == "__main__":
    unittest.main()
