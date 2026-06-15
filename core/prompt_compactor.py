from __future__ import annotations

import re
from typing import Any


DEFAULT_FILE_PREVIEW_CHARS = 1200
DEFAULT_TOTAL_PREVIEW_CHARS = 6000
DEFAULT_PREVIOUS_ARTIFACT_LIMIT = 1


def preview_text(text: str, limit: int = DEFAULT_FILE_PREVIEW_CHARS) -> str:
    if len(text) <= limit:
        return text
    if limit <= 200:
        return text[:limit]
    head_size = limit // 2
    tail_size = limit - head_size
    return (
        text[:head_size]
        + f"\n\n...[PROMPT_PREVIEW_TRUNCATED total_chars={len(text)} omitted_chars={len(text) - limit}]...\n\n"
        + text[-tail_size:]
    )


def compact_domain_context(domain_context: dict[str, Any] | None, selected_recipe: str = "") -> dict[str, Any]:
    if not isinstance(domain_context, dict):
        return {}

    recipes = domain_context.get("artifact_recipes", {})
    selected = {}
    if selected_recipe and isinstance(recipes, dict):
        raw_selected = recipes.get(selected_recipe, {})
        if isinstance(raw_selected, dict):
            selected = raw_selected

    recipe_index: dict[str, Any] = {}
    if isinstance(recipes, dict):
        for name, recipe in recipes.items():
            if not isinstance(recipe, dict):
                continue
            recipe_index[str(name)] = {
                "description": recipe.get("description", ""),
                "files": recipe.get("files", []),
            }

    operation_index: dict[str, Any] = {}
    operations = domain_context.get("operations", {})
    if isinstance(operations, dict):
        for group_name, group in operations.items():
            if not isinstance(group, dict):
                continue
            capabilities = {}
            raw_capabilities = group.get("capabilities", {})
            if isinstance(raw_capabilities, dict):
                for capability_name, capability in raw_capabilities.items():
                    if not isinstance(capability, dict):
                        continue
                    capabilities[str(capability_name)] = {
                        "label": capability.get("label", ""),
                        "params": capability.get("params", []),
                        "artifacts": capability.get("artifacts", []),
                    }
            operation_index[str(group_name)] = {
                "label": group.get("label", ""),
                "capabilities": capabilities,
            }

    return {
        "domain_id": domain_context.get("domain_id") or domain_context.get("id", ""),
        "default_policy": domain_context.get("default_policy", {}),
        "param_contract": domain_context.get("param_contract", {}),
        "enterprise_flow": domain_context.get("enterprise_flow", {}),
        "artifact_contract": domain_context.get("artifact_contract", {}),
        "acceptance_rules": domain_context.get("acceptance_rules", {}),
        "artifact_recipe_index": recipe_index,
        "operation_index": operation_index,
        "selected_recipe": selected,
    }


def compact_planned_steps(steps: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(steps, dict):
        return {}

    def compact_criteria(items: Any, limit: int = 12) -> list[dict[str, Any]]:
        compacted: list[dict[str, Any]] = []
        if not isinstance(items, list):
            return compacted
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            compacted.append({
                "id": item.get("id", ""),
                "severity": item.get("severity", ""),
                "description": _short(item.get("description"), 220),
                "evidence": _short(item.get("evidence"), 160),
            })
        return compacted

    def compact_artifacts(items: Any, limit: int = 12) -> list[dict[str, Any]]:
        compacted: list[dict[str, Any]] = []
        if not isinstance(items, list):
            return compacted
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            compacted.append({
                "path": item.get("path", ""),
                "purpose": _short(item.get("purpose"), 180),
            })
        return compacted

    def compact_controls(items: Any, limit: int = 10) -> list[dict[str, Any]]:
        compacted: list[dict[str, Any]] = []
        if not isinstance(items, list):
            return compacted
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            compacted.append({
                "control": _short(item.get("control"), 120),
                "reason": _short(item.get("reason"), 180),
            })
        return compacted

    return {
        "purpose": steps.get("purpose", ""),
        "steps": [_short(item, 220) for item in (steps.get("steps", []) or [])[:16]],
        "acceptance_criteria": compact_criteria(steps.get("acceptance_criteria", [])),
        "required_artifacts": compact_artifacts(steps.get("required_artifacts", [])),
        "risk_controls": compact_controls(steps.get("risk_controls", [])),
        "params_snapshot": (steps.get("params_snapshot", []) or [])[:40],
        "repair_feedback_count": steps.get("repair_feedback_count", 0),
    }


def compact_artifact_plan(artifact_plan: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(artifact_plan, dict):
        return {}
    artifacts = []
    for item in artifact_plan.get("artifacts", []):
        if not isinstance(item, dict):
            continue
        artifacts.append({
            "path": item.get("path", ""),
            "type": item.get("type", ""),
            "purpose": _short(item.get("purpose"), 220),
            "depends_on": item.get("depends_on", []),
            "acceptance_refs": item.get("acceptance_refs", []),
            "inherit_from_previous": bool(item.get("inherit_from_previous", False)),
        })
    return {
        "generation_strategy": artifact_plan.get("generation_strategy", ""),
        "domain_id": artifact_plan.get("domain_id", ""),
        "selected_capabilities": artifact_plan.get("selected_capabilities", []),
        "selected_flow": artifact_plan.get("selected_flow", []),
        "selected_artifact_recipe": artifact_plan.get("selected_artifact_recipe", ""),
        "repair_policy": artifact_plan.get("repair_policy", {}),
        "artifacts": artifacts,
    }


def _file_type(path: str) -> str:
    lowered = path.lower()
    if lowered.endswith((".yaml", ".yml")):
        return "yaml"
    if lowered.endswith((".sh", ".bash")):
        return "shell"
    if lowered.endswith(".md"):
        return "markdown"
    if lowered.endswith(".json"):
        return "json"
    if lowered.endswith("jenkinsfile"):
        return "jenkinsfile"
    if lowered.endswith("dockerfile"):
        return "dockerfile"
    return "text"


def _has_mutating_deploy_command(content: str) -> bool:
    for line in content.splitlines():
        if "kubectl apply" in line and "--dry-run" not in line:
            return True
        if re.search(r"\bkubectl\s+set\s+image\b", line):
            return True
        if re.search(r"\bhelm\s+upgrade\b", line):
            return True
    return False


def build_artifact_manifest(
    generated_files: dict[str, str] | None,
    artifact_plan: dict[str, Any] | None = None,
    param_bindings: list[dict[str, Any]] | None = None,
    compliance: list[dict[str, Any]] | None = None,
    notes: list[Any] | None = None,
) -> dict[str, Any]:
    generated_files = generated_files or {}
    plan_by_path = {
        str(item.get("path")): item
        for item in (artifact_plan or {}).get("artifacts", [])
        if isinstance(item, dict) and item.get("path")
    }
    params_by_path: dict[str, set[str]] = {}
    for binding in param_bindings or []:
        if not isinstance(binding, dict) or not binding.get("param"):
            continue
        for file_name in binding.get("files", []):
            if not file_name:
                continue
            params_by_path.setdefault(str(file_name), set()).add(str(binding["param"]))

    compliance_by_path: dict[str, list[str]] = {}
    for item in compliance or []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "")).strip()
        requirement = str(item.get("requirement", "")).strip()
        for file_name in item.get("satisfied_by", []):
            if file_name and (status or requirement):
                compliance_by_path.setdefault(str(file_name), []).append(
                    f"{status or 'unknown'}: {requirement}"[:120]
                )

    files: list[dict[str, Any]] = []
    for path, content in generated_files.items():
        text = content if isinstance(content, str) else str(content)
        plan = plan_by_path.get(path, {})
        files.append({
            "path": path,
            "type": str(plan.get("type") or _file_type(path)),
            "purpose": str(plan.get("purpose") or ""),
            "depends_on": plan.get("depends_on", []),
            "acceptance_refs": plan.get("acceptance_refs", []),
            "key_params": sorted(params_by_path.get(path, set())),
            "compliance": compliance_by_path.get(path, [])[:3],
            "chars": len(text),
            "lines": len(text.splitlines()),
            "mutates_environment": _has_mutating_deploy_command(text),
        })

    return {
        "files": files,
        "global_notes": [str(item)[:300] for item in (notes or []) if str(item).strip()][:10],
    }


def compact_artifact_manifest(manifest: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        return {"files": []}
    files: list[dict[str, Any]] = []
    for item in manifest.get("files", []):
        if not isinstance(item, dict):
            continue
        files.append({
            "path": item.get("path", ""),
            "type": item.get("type", ""),
            "purpose": _short(item.get("purpose"), 120),
            "key_params": item.get("key_params", [])[:8] if isinstance(item.get("key_params", []), list) else [],
            "chars": item.get("chars", 0),
            "lines": item.get("lines", 0),
            "mutates_environment": bool(item.get("mutates_environment", False)),
        })
    return {
        "files": files,
        "global_notes": [_short(item, 160) for item in manifest.get("global_notes", [])[:5]],
    }


def compact_previous_artifacts(
    previous_artifacts: list[dict[str, Any]] | None,
    limit: int = DEFAULT_PREVIOUS_ARTIFACT_LIMIT,
) -> list[dict[str, Any]]:
    compacted: list[dict[str, Any]] = []
    items = previous_artifacts or []
    if limit > 0:
        items = items[-limit:]
    for item in items:
        if not isinstance(item, dict):
            continue
        manifest = item.get("artifact_manifest")
        if not isinstance(manifest, dict):
            manifest = {"files": item.get("files", [])}
        compacted.append({
            "kind": item.get("kind"),
            "generation_status": item.get("generation_status", ""),
            "generation_error": item.get("generation_error", ""),
            "artifact_manifest": compact_artifact_manifest(manifest),
            "artifact_plan": compact_artifact_plan(item.get("artifact_plan")),
        })
    return compacted


def _short(value: Any, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "...[TRUNCATED]"


def compact_param_bindings(bindings: list[dict[str, Any]] | None, limit: int = 12) -> list[dict[str, Any]]:
    compacted: list[dict[str, Any]] = []
    for item in bindings or []:
        if not isinstance(item, dict):
            continue
        compacted.append({
            "param": item.get("param"),
            "value": _short(item.get("value"), 100),
            "files": item.get("files", []),
            "reason": _short(item.get("reason"), 120),
        })
        if len(compacted) >= limit:
            break
    return compacted


def compact_compliance(compliance: list[dict[str, Any]] | None, limit: int = 10) -> list[dict[str, Any]]:
    compacted: list[dict[str, Any]] = []
    for item in compliance or []:
        if not isinstance(item, dict):
            continue
        compacted.append({
            "requirement": _short(item.get("requirement"), 120),
            "satisfied_by": item.get("satisfied_by", []),
            "evidence": _short(item.get("evidence"), 100),
            "status": item.get("status"),
        })
        if len(compacted) >= limit:
            break
    return compacted


def artifact_prompt_view(
    artifact_result: dict[str, Any],
    *,
    file_preview_chars: int = DEFAULT_FILE_PREVIEW_CHARS,
    total_preview_chars: int = DEFAULT_TOTAL_PREVIEW_CHARS,
) -> dict[str, Any]:
    artifact = artifact_result.get("artifact", {})
    generated_files = artifact.get("generated_files", {})
    if not isinstance(generated_files, dict):
        generated_files = {}

    manifest = artifact.get("artifact_manifest")
    if not isinstance(manifest, dict):
        manifest = build_artifact_manifest(
            generated_files,
            artifact.get("artifact_plan"),
            artifact.get("param_bindings", []),
            artifact.get("compliance", []),
            artifact.get("notes", []),
        )

    previews: dict[str, str] = {}
    meta: list[dict[str, Any]] = []
    remaining = total_preview_chars
    for path, content in generated_files.items():
        if not isinstance(content, str):
            meta.append({"path": path, "type": type(content).__name__, "included_in_prompt": False})
            continue
        if remaining <= 0:
            meta.append({
                "path": path,
                "chars": len(content),
                "included_in_prompt": False,
                "reason": "total preview budget exhausted",
            })
            continue
        limit = min(file_preview_chars, remaining)
        preview = preview_text(content, limit)
        previews[path] = preview
        remaining -= min(len(content), limit)
        meta.append({
            "path": path,
            "chars": len(content),
            "included_in_prompt": True,
            "truncated_in_prompt": len(content) > limit,
            "preview_includes_file_tail": len(content) > limit,
        })

    return {
        "domain_id": artifact_result.get("domain_id", ""),
        "selected_capabilities": artifact_result.get("selected_capabilities", []),
        "selected_flow": artifact_result.get("selected_flow", []),
        "selected_artifact_recipe": artifact_result.get("selected_artifact_recipe", ""),
        "requirement": artifact_result.get("requirement", {}),
        "kind": artifact.get("kind"),
        "generation_status": artifact.get("generation_status"),
        "written_files": artifact.get("written_files", []),
        "planned_tool_calls": artifact.get("planned_tool_calls", []),
        "steps": artifact.get("steps", []),
        "artifact_manifest": compact_artifact_manifest(manifest),
        "generated_file_meta": meta,
        "generated_file_previews": previews,
        "notes": [_short(item, 240) for item in artifact.get("notes", [])[:10]],
        "param_bindings": compact_param_bindings(artifact.get("param_bindings", [])),
        "compliance": compact_compliance(artifact.get("compliance", [])),
    }
