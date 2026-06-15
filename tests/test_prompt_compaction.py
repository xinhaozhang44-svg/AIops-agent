from __future__ import annotations

import unittest

from core.prompt_compactor import artifact_prompt_view, compact_planned_steps, compact_previous_artifacts


class PromptCompactionTest(unittest.TestCase):
    def test_artifact_prompt_view_uses_manifest_and_bounded_previews(self) -> None:
        long_content = "start\n" + ("x" * 12000) + "\nend\n"

        view = artifact_prompt_view(
            {
                "artifact": {
                    "generated_files": {
                        "script.sh": long_content,
                    },
                    "artifact_manifest": {
                        "files": [
                            {
                                "path": "script.sh",
                                "purpose": "test script",
                                "chars": len(long_content),
                            }
                        ]
                    },
                }
            },
            file_preview_chars=1000,
            total_preview_chars=1000,
        )

        self.assertIn("artifact_manifest", view)
        self.assertNotIn("generated_files", view)
        self.assertIn("PROMPT_PREVIEW_TRUNCATED", view["generated_file_previews"]["script.sh"])
        self.assertLessEqual(len(view["generated_file_previews"]["script.sh"]), 1200)

    def test_compact_planned_steps_truncates_verbose_fields(self) -> None:
        compacted = compact_planned_steps({
            "steps": ["x" * 1000 for _ in range(20)],
            "acceptance_criteria": [
                {"id": f"ac-{idx}", "description": "d" * 1000, "evidence": "e" * 1000, "severity": "high"}
                for idx in range(20)
            ],
            "required_artifacts": [{"path": f"file-{idx}", "purpose": "p" * 1000} for idx in range(20)],
            "risk_controls": [{"control": "c" * 500, "reason": "r" * 500} for _ in range(20)],
            "params_snapshot": [f"p{idx}" for idx in range(100)],
        })

        self.assertEqual(len(compacted["steps"]), 16)
        self.assertEqual(len(compacted["acceptance_criteria"]), 12)
        self.assertLess(len(compacted["acceptance_criteria"][0]["description"]), 260)
        self.assertEqual(len(compacted["params_snapshot"]), 40)

    def test_compact_previous_artifacts_keeps_latest_baseline_only(self) -> None:
        compacted = compact_previous_artifacts([
            {"kind": "old", "artifact_manifest": {"files": [{"path": "old"}]}},
            {"kind": "new", "artifact_manifest": {"files": [{"path": "new"}]}},
        ])

        self.assertEqual(len(compacted), 1)
        self.assertEqual(compacted[0]["kind"], "new")


if __name__ == "__main__":
    unittest.main()
