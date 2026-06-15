from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from core.context_agent import update_context
from core.executor import _write_generated_files, execute_batch
from core.io_utils import write_json
from core.prompt_compactor import build_artifact_manifest, compact_artifact_manifest, preview_text


def _artifact_output_dir() -> Path:
    return Path("output") / f"artifacts-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def _image_ref(params: dict[str, Any]) -> str:
    registry = str(params.get("harbor_registry") or params.get("harbor_url") or "").replace("http://", "").replace("https://", "").rstrip("/")
    project = str(params.get("harbor_project") or "").strip("/")
    image = str(params.get("image_name") or params.get("project_name") or "app")
    tag = str(params.get("image_tag") or params.get("version") or "1.0")
    return f"{registry}/{project}/{image}:{tag}" if project else f"{registry}/{image}:{tag}"


def _artifact_specs(planner_output: dict[str, Any]) -> list[dict[str, Any]]:
    raw = planner_output.get("artifacts")
    if not isinstance(raw, list) or not raw:
        raw = planner_output.get("required_artifacts", [])
    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path", "")).strip()
        if not path or path in seen:
            continue
        if path.lower() == "readme.md":
            continue
        specs.append({
            "path": path,
            "type": str(item.get("type", "artifact")),
            "purpose": str(item.get("purpose", "")).strip() or path,
            "depends_on": [str(dep) for dep in item.get("depends_on", []) if str(dep).strip()] if isinstance(item.get("depends_on", []), list) else [],
            "acceptance_refs": [str(ref) for ref in item.get("acceptance_refs", []) if str(ref).strip()] if isinstance(item.get("acceptance_refs", []), list) else [],
            "param_refs": [str(ref) for ref in item.get("param_refs", []) if str(ref).strip()] if isinstance(item.get("param_refs", []), list) else [],
        })
        seen.add(path)
    return specs


def _batches(planner_output: dict[str, Any], specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw = planner_output.get("batches")
    spec_paths = {spec["path"] for spec in specs}
    batches: list[dict[str, Any]] = []
    for index, item in enumerate(raw if isinstance(raw, list) else [], start=1):
        if not isinstance(item, dict):
            continue
        artifact_paths = [
            str(path)
            for path in item.get("artifact_paths", [])
            if str(path).strip() and str(path) in spec_paths
        ] if isinstance(item.get("artifact_paths", []), list) else []
        if not artifact_paths:
            continue
        batches.append({
            "batch_id": str(item.get("batch_id") or f"batch-{index}"),
            "purpose": str(item.get("purpose", "")).strip() or "generate artifacts",
            "artifact_paths": artifact_paths,
            "depends_on_batches": [str(dep) for dep in item.get("depends_on_batches", []) if str(dep).strip()] if isinstance(item.get("depends_on_batches", []), list) else [],
            "param_refs": [str(ref) for ref in item.get("param_refs", []) if str(ref).strip()] if isinstance(item.get("param_refs", []), list) else [],
        })
    if batches:
        return batches
    return [
        {
            "batch_id": f"batch-{index}",
            "purpose": spec.get("purpose", spec["path"]),
            "artifact_paths": [spec["path"]],
            "depends_on_batches": [],
            "param_refs": spec.get("param_refs", []),
        }
        for index, spec in enumerate(specs, start=1)
    ]


def _feedback_for_batch(batch: dict[str, Any], feedback: list[dict[str, Any]]) -> list[dict[str, Any]]:
    paths = set(batch.get("artifact_paths", []))
    batch_id = str(batch.get("batch_id", ""))
    selected: list[dict[str, Any]] = []
    for item in feedback:
        if not isinstance(item, dict):
            continue
        issue_batch = str(item.get("batch_id") or "")
        issue_file = str(item.get("artifact_path") or item.get("file") or "")
        if issue_batch and issue_batch == batch_id:
            selected.append(item)
        elif issue_file and issue_file in paths:
            selected.append(item)
        elif not issue_batch and not issue_file:
            selected.append(item)
    return selected


def _previous_generated_files(previous_artifacts: list[dict[str, Any]] | None) -> dict[str, str]:
    for item in reversed(previous_artifacts or []):
        raw = item.get("generated_files") if isinstance(item, dict) else None
        if isinstance(raw, dict):
            return {
                str(path): str(content)
                for path, content in raw.items()
                if str(path).strip() and isinstance(content, str)
            }
    return {}


def _template_contract_for_batch(runtime_context: dict[str, Any], artifact_paths: list[str]) -> dict[str, Any]:
    domain_context = runtime_context.get("domain_context", {})
    if not isinstance(domain_context, dict):
        return {}
    contract = domain_context.get("template_contract", {})
    if not isinstance(contract, dict) or not contract.get("mode"):
        return {}
    templates = contract.get("artifact_templates", {})
    if not isinstance(templates, dict):
        templates = {}
    selected = {
        path: str(templates[path])
        for path in artifact_paths
        if path in templates
    }
    if not selected:
        return {}
    return {
        "mode": contract.get("mode", ""),
        "params": contract.get("params", {}),
        "rules": contract.get("rules", [])[:12] if isinstance(contract.get("rules", []), list) else [],
        "artifact_templates": selected,
    }


def run_executor_batches(
    *,
    runtime_context: dict[str, Any],
    planner_output: dict[str, Any],
    repair_feedback: list[dict[str, Any]] | None = None,
    previous_artifacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    params = runtime_context.get("params", {})
    review_history = runtime_context.get("review_history", [])
    planner_param_instructions = runtime_context.get("planner_param_instructions", [])
    if not isinstance(planner_param_instructions, list):
        planner_param_instructions = []
    specs = _artifact_specs(planner_output)
    if not specs:
        raise ValueError("planner_output has no artifacts for executor")
    batches = _batches(planner_output, specs)
    spec_by_path = {spec["path"]: spec for spec in specs}
    generated_files = _previous_generated_files(previous_artifacts)
    feedback = repair_feedback or []
    executor_runs: list[dict[str, Any]] = []
    notes: list[str] = []
    param_bindings: list[dict[str, Any]] = []
    compliance: list[dict[str, Any]] = []
    context_state: dict[str, Any] = {}
    pending_executor_context: dict[str, Any] = {}

    for index, batch in enumerate(batches):
        batch_specs = [spec_by_path[path] for path in batch["artifact_paths"] if path in spec_by_path]
        if not batch_specs:
            continue
        batch_feedback = _feedback_for_batch(batch, feedback)
        if feedback and not batch_feedback and all(path in generated_files for path in batch["artifact_paths"]):
            executor_runs.append({
                "batch_id": batch["batch_id"],
                "status": "reused",
                "artifact_paths": batch["artifact_paths"],
            })
            continue
        if not pending_executor_context:
            context_state = update_context(
                user_request=str(runtime_context.get("user_request", "")),
                planner_output=planner_output,
                batches=batches,
                current_batch=batch,
                artifact_specs=specs,
                generated_files=generated_files,
                state=context_state,
                feedback=batch_feedback,
            )
            pending_executor_context = context_state.get("executor_context", {})
        batch_input = {
            "batch": batch,
            "artifact_specs": batch_specs,
            "context_agent": pending_executor_context,
            "review_history": review_history,
            "planner_param_instructions": planner_param_instructions,
            "domain_template_contract": _template_contract_for_batch(runtime_context, batch["artifact_paths"]),
            "param_refs": sorted({ref for spec in batch_specs for ref in spec.get("param_refs", [])} | set(batch.get("param_refs", []))),
            "feedback_count": len(batch_feedback),
            "existing_artifact_paths": sorted(generated_files),
        }
        batch_for_executor = {
            **batch,
            "context_agent": pending_executor_context,
            "review_history": review_history,
            "planner_param_instructions": planner_param_instructions,
            "domain_template_contract": _template_contract_for_batch(runtime_context, batch["artifact_paths"]),
        }
        batch_result = execute_batch(
            user_request=str(runtime_context.get("user_request", "")),
            batch=batch_for_executor,
            artifact_specs=batch_specs,
            params=params,
            generated_files=generated_files,
            feedback=batch_feedback,
        )
        generated_files.update(batch_result["generated_files"])
        notes.extend(batch_result.get("notes", []))
        param_bindings.extend(batch_result.get("param_bindings", []))
        compliance.extend(batch_result.get("compliance", []))
        executor_runs.append({
            "batch_id": batch["batch_id"],
            "status": "generated",
            "artifact_paths": sorted(batch_result["generated_files"]),
            "input": batch_input,
            "output_preview": {
                path: preview_text(content, 800)
                for path, content in batch_result["generated_files"].items()
            },
        })
        next_batch = batches[index + 1] if index + 1 < len(batches) else {}
        context_state = update_context(
            user_request=str(runtime_context.get("user_request", "")),
            planner_output=planner_output,
            batches=batches,
            current_batch=next_batch,
            artifact_specs=specs,
            generated_files=generated_files,
            state=context_state,
            last_batch_result={
                "batch_id": batch["batch_id"],
                "artifact_paths": sorted(batch_result["generated_files"]),
                "notes": batch_result.get("notes", [])[:5],
            },
            feedback=feedback,
        )
        pending_executor_context = context_state.get("executor_context", {})

    output_dir = _artifact_output_dir()
    written_files = _write_generated_files(generated_files, output_dir)
    artifact_manifest = build_artifact_manifest(
        generated_files,
        {"artifacts": specs},
        param_bindings,
        compliance,
        notes,
    )
    artifact = {
        "kind": "artifact_preview",
        "generation_status": "generated",
        "output_dir": str(output_dir),
        "image_ref": _image_ref(params),
        "generated_files": generated_files,
        "artifact_manifest": artifact_manifest,
        "written_files": written_files,
        "notes": notes,
        "param_bindings": param_bindings,
        "compliance": compliance,
        "executor_runs": executor_runs,
        "context_state": context_state,
        "steps": planner_output.get("steps", []),
        "planner_output": planner_output,
    }
    result = {
        "dry_run": True,
        "route": runtime_context.get("route"),
        "execution_mode": runtime_context.get("execution_mode"),
        "domain_id": runtime_context.get("domain_id", ""),
        "selected_flow": runtime_context.get("selected_flow", []),
        "selected_artifact_recipe": runtime_context.get("selected_artifact_recipe", ""),
        "artifact": artifact,
    }
    write_json("runtime/artifact_state.json", {
        **result,
        "artifact": {
            **artifact,
            "artifact_manifest": compact_artifact_manifest(artifact_manifest),
            "generated_files": {
                path: preview_text(content, 1200)
                for path, content in generated_files.items()
            },
        },
    })
    return result
