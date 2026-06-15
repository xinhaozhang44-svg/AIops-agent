from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from core.executor import _load_json_object
from core.executor import _llm_code_generation_artifacts
from core.executor import _script_artifacts
from core.judge import judge


class GenerationFallbackTest(unittest.TestCase):
    def test_executor_raises_llm_generation_failure(self) -> None:
        with patch("core.executor._llm_code_generation_artifacts", side_effect=RuntimeError("llm down")):
            with self.assertRaisesRegex(RuntimeError, "llm down"):
                _script_artifacts(
                    {
                        "script_goal": "生成一个通用自动化脚本",
                        "script_language": "bash",
                        "source_path": "/tmp/source",
                        "output_path": "runtime/output",
                    },
                    {
                        "steps": ["plan step"],
                        "artifact_plan": {
                            "generation_strategy": "single_file",
                            "artifacts": [
                                {
                                    "path": "script.sh",
                                    "type": "script",
                                    "purpose": "test script",
                                    "depends_on": [],
                                    "acceptance_refs": [],
                                }
                            ],
                        },
                    },
                )

    def test_judge_fails_generation_fallback(self) -> None:
        report = judge(
            {
                "route": "code_generation",
                "params": {},
                "missing_params": [],
            },
            {
                "artifact": {
                    "kind": "code_generation_preview",
                    "generation_status": "fallback",
                    "generation_error": "RuntimeError: llm down",
                    "generated_files": {
                        "README.md": "diagnostic",
                        "params.json": "{}",
                    },
                },
            },
        )

        self.assertEqual(report["status"], "failed")
        issue_types = {issue["type"] for issue in report["issues"]}
        self.assertIn("generation_fallback", issue_types)
        self.assertIn("diagnostic_only_artifact", issue_types)

    def test_executor_json_parse_error_mentions_raw_output_path(self) -> None:
        with patch("llm.last_raw_output_path", return_value="runtime/llm_raw/example.txt"):
            with self.assertRaisesRegex(ValueError, "runtime/llm_raw/example.txt"):
                _load_json_object('{"files": [{"path": "bad.sh", "content": "echo "bad""}]}')

    def test_executor_json_loader_tolerates_top_level_line_comments(self) -> None:
        data = _load_json_object('''{
  "files": [],
  // model accidentally added a JSON comment
  "notes": []
}''')

        self.assertEqual(data["files"], [])
        self.assertEqual(data["notes"], [])

    def test_large_artifact_generation_reuses_generated_file_cache(self) -> None:
        artifact_plan = {
            "artifacts": [
                {"path": "one.txt", "type": "text", "purpose": "first file", "depends_on": [], "acceptance_refs": []},
                {"path": "two.txt", "type": "text", "purpose": "second file", "depends_on": [], "acceptance_refs": []},
            ],
        }
        params = {"script_goal": "生成两个文件"}
        steps = {"user_request": "生成两个文件", "steps": ["生成两个文件"]}
        calls: list[str] = []

        def fake_generate(generation_input, artifact_spec, existing_files, repair_feedback, previous_artifacts):
            path = artifact_spec["path"]
            calls.append(path)
            if path == "two.txt" and calls.count("two.txt") == 1:
                raise RuntimeError("temporary llm failure")
            return {
                "path": path,
                "content": f"content for {path}",
                "notes": [],
                "param_bindings": [],
                "compliance": [],
            }

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "artifact_cache"
            with patch("core.executor._artifact_cache_dir", return_value=cache_dir):
                with patch("core.executor._llm_generate_artifact", side_effect=fake_generate):
                    with self.assertRaisesRegex(RuntimeError, "temporary llm failure"):
                        _llm_code_generation_artifacts(params, steps, artifact_plan)

                    result = _llm_code_generation_artifacts(params, steps, artifact_plan)

        self.assertEqual(result["generated_files"]["one.txt"], "content for one.txt")
        self.assertEqual(result["generated_files"]["two.txt"], "content for two.txt")
        self.assertEqual(calls, ["one.txt", "two.txt", "two.txt"])

    def test_large_artifact_generation_inherits_previous_file(self) -> None:
        artifact_plan = {
            "artifacts": [
                {
                    "path": "scripts/validate_image_tag.sh",
                    "type": "script",
                    "purpose": "validate image tag",
                    "depends_on": [],
                    "acceptance_refs": [],
                    "inherit_from_previous": True,
                },
                {
                    "path": "Jenkinsfile",
                    "type": "pipeline",
                    "purpose": "fix pipeline",
                    "depends_on": [],
                    "acceptance_refs": [],
                },
            ],
        }
        previous_artifacts = [
            {
                "generated_files": {
                    "scripts/validate_image_tag.sh": "echo validate",
                    "Jenkinsfile": "old pipeline",
                }
            }
        ]
        params = {"script_goal": "修复流水线"}
        steps = {"user_request": "修复流水线", "steps": ["修复流水线"]}
        generated_paths: list[str] = []

        def fake_generate(generation_input, artifact_spec, existing_files, repair_feedback, previous_artifacts):
            generated_paths.append(artifact_spec["path"])
            return {
                "path": artifact_spec["path"],
                "content": "new pipeline",
                "notes": [],
                "param_bindings": [],
                "compliance": [],
            }

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "artifact_cache"
            with patch("core.executor._artifact_cache_dir", return_value=cache_dir):
                with patch("core.executor._llm_generate_artifact", side_effect=fake_generate):
                    result = _llm_code_generation_artifacts(
                        params,
                        steps,
                        artifact_plan,
                        previous_artifacts=previous_artifacts,
                    )

        self.assertEqual(result["generated_files"]["scripts/validate_image_tag.sh"], "echo validate")
        self.assertEqual(result["generated_files"]["Jenkinsfile"], "new pipeline")
        self.assertEqual(generated_paths, ["Jenkinsfile"])


if __name__ == "__main__":
    unittest.main()
