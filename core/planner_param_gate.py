from __future__ import annotations

from pathlib import Path
from typing import Any

from core.clarifier import ask_project_id_for_writeback
from core.io_utils import write_json
from core.security import sanitize_for_log
from core.terminal_input import read_line


PARAM_VALUES_DIR = Path("config/param_values")
PENDING_PARAM_CANDIDATE_DIR = Path("runtime/param_writeback_candidates")
PLANNER_PARAM_GATE_STATE_PATH = Path("runtime/planner_param_gate_state.json")
PLANNER_PARAM_INSTRUCTIONS_KEY = "__planner_param_instructions"
INSTRUCTION_PREFIX = "###"
SCOPE_LABELS = {
    "0": "runtime_only",
    "1": "env",
    "2": "project",
    "3": "route_project",
    "4": "route_env",
}


def collect_planner_param_refs(executable_steps: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        name = str(value or "").strip()
        if name and name not in seen:
            refs.append(name)
            seen.add(name)

    def scan_items(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_refs = item.get("param_refs", [])
            if isinstance(raw_refs, list):
                for ref in raw_refs:
                    add(ref)

    scan_items(executable_steps.get("artifacts"))
    scan_items(executable_steps.get("required_artifacts"))
    scan_items(executable_steps.get("batches"))
    return refs


def missing_planner_params(executable_steps: dict[str, Any], runtime_context: dict[str, Any]) -> list[str]:
    params = runtime_context.get("params", {})
    if not isinstance(params, dict):
        params = {}
    missing: list[str] = []
    for name in collect_planner_param_refs(executable_steps):
        value = params.get(name)
        if value in (None, "", [], {}):
            missing.append(name)
    return missing


def _merge_known_planner_params(
    executable_steps: dict[str, Any],
    runtime_context: dict[str, Any],
    user_params: dict[str, Any],
) -> None:
    """Restore planner-only params that may be filtered by domain param resolution."""
    saved_instructions = user_params.get(PLANNER_PARAM_INSTRUCTIONS_KEY)
    if isinstance(saved_instructions, list):
        runtime_context[PLANNER_PARAM_INSTRUCTIONS_KEY] = saved_instructions
        runtime_context["planner_param_instructions"] = saved_instructions
    refs = collect_planner_param_refs(executable_steps)
    if not refs:
        return
    params = runtime_context.setdefault("params", {})
    if not isinstance(params, dict):
        params = {}
        runtime_context["params"] = params
    for name in refs:
        current = params.get(name)
        if current not in (None, "", [], {}):
            continue
        value = user_params.get(name)
        if value not in (None, "", [], {}):
            params[name] = value


def _ask_value(name: str) -> Any:
    while True:
        value = read_line(f"请提供 planner 新增参数 {name}：").strip()
        if value:
            return _coerce_value(value)
        print("该项为空则不会补入本次参数。直接回车跳过，或输入参数值。")
        confirm = read_line("跳过该参数？[y/N]：").strip().lower()
        if confirm in {"y", "yes"}:
            return None


def _coerce_value(value: str) -> Any:
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if value.isdigit():
        return int(value)
    return value


def _instruction_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text.startswith(INSTRUCTION_PREFIX):
        return ""
    return text[len(INSTRUCTION_PREFIX):].strip()


def _ask_scope(name: str) -> str:
    print(f"参数 {name} 写回范围：")
    print("  0. 仅本次使用")
    print("  1. 全局 env 参数")
    print("  2. 全局 project 参数")
    print("  3. 路由 project 参数")
    print("  4. 路由 env 参数")
    while True:
        raw = read_line("请选择 [0/1/2/3/4]，直接回车表示仅本次：").strip() or "0"
        if raw in SCOPE_LABELS:
            return SCOPE_LABELS[raw]
        print("无法识别，请输入 0、1、2、3 或 4。")


def _target_path(scope: str, route_id: str, project_id: str) -> Path | None:
    if scope == "env":
        return PARAM_VALUES_DIR / "env" / "planner.yaml"
    if scope == "project":
        if not project_id:
            return None
        return PARAM_VALUES_DIR / "projects" / f"{project_id}.yaml"
    if scope == "route_project":
        if not project_id:
            return None
        return PARAM_VALUES_DIR / "routes" / route_id / "projects" / f"{project_id}.yaml"
    if scope == "route_env":
        return PARAM_VALUES_DIR / "routes" / route_id / "env.yaml"
    return None


def _task_id_from_checkpoint(checkpoint_dir: str | Path | None) -> str:
    if checkpoint_dir:
        task_id = Path(checkpoint_dir).name.strip()
        if task_id:
            return task_id
    return "unscoped-task"


def _planner_output_snapshot(executable_steps: dict[str, Any]) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    for key in (
        "steps",
        "acceptance_criteria",
        "required_artifacts",
        "risk_controls",
        "artifacts",
        "batches",
        "domain_id",
        "selected_capabilities",
        "selected_flow",
        "selected_artifact_recipe",
    ):
        if key in executable_steps:
            snapshot[key] = executable_steps.get(key)
    return snapshot


def _write_candidate_pool(
    *,
    checkpoint_dir: str | Path | None,
    executable_steps: dict[str, Any],
    runtime_context: dict[str, Any],
    route_decision: dict[str, Any],
    user_request: str,
    missing_params: list[str],
    candidates: list[dict[str, Any]],
    instructions: list[dict[str, str]],
) -> str:
    if not candidates:
        return ""
    task_id = _task_id_from_checkpoint(checkpoint_dir)
    route_id = str(route_decision.get("route", ""))
    payload = {
        "status": "pending",
        "task_id": task_id,
        "checkpoint_dir": str(checkpoint_dir or ""),
        "route": route_id,
        "domain_id": str(
            executable_steps.get("domain_id")
            or runtime_context.get("domain_id")
            or route_decision.get("domain")
            or ""
        ),
        "operation": str(route_decision.get("operation", "")),
        "project_id": str(runtime_context.get("project_id", "")),
        "user_request": user_request,
        "planner_output": _planner_output_snapshot(executable_steps),
        "runtime_params": runtime_context.get("params", {}),
        "runtime_instructions": instructions,
        "missing_params": missing_params,
        "allowed_params": candidates,
        "candidate_semantics": {
            "allowed_params": "planner supplied params collected during this run; includes runtime_only observations for schema/domain enrichment",
            "param_value_write_allowed": "true only when the user selected a durable scope and a safe target_path was resolved",
            "candidate_kind=instruction": "natural-language guidance entered with ###; use for schema/domain enrichment and executor context, never as a param value",
        },
        "next_step": "run agents.schema_domain_enricher after this task to unify candidate params into registry/domain config",
    }
    path = PENDING_PARAM_CANDIDATE_DIR / f"{task_id}.json"
    write_json(path, sanitize_for_log(payload))
    return str(path)


def resolve_planner_params(
    executable_steps: dict[str, Any],
    runtime_context: dict[str, Any],
    route_decision: dict[str, Any],
    user_params: dict[str, Any],
    interactive: bool,
    progress: Any | None = None,
    checkpoint_dir: str | Path | None = None,
    user_request: str = "",
) -> dict[str, Any]:
    _merge_known_planner_params(executable_steps, runtime_context, user_params)
    missing = missing_planner_params(executable_steps, runtime_context)
    if progress is not None:
        progress.items("planner_param_refs", collect_planner_param_refs(executable_steps))
        progress.items("planner_missing_params", missing)
    if not missing or not interactive:
        report = {
            "status": "skipped" if not missing else "missing_non_interactive",
            "missing_params": missing,
            "answered_params": {},
            "candidate_params": [],
            "written_params": [],
            "target_paths": [],
            "candidate_pool_path": "",
        }
        write_json(PLANNER_PARAM_GATE_STATE_PATH, sanitize_for_log(report))
        return report

    print("planner 认为执行还需要补充这些参数：")
    for name in missing:
        print(f"- {name}")

    route_id = str(route_decision.get("route", ""))
    project_id = str(runtime_context.get("project_id", "") or user_params.get("project_id", "")).strip()
    answered: dict[str, Any] = {}
    candidates: list[dict[str, Any]] = []
    instructions: list[dict[str, str]] = []
    target_paths: list[str] = []
    scopes: dict[str, str] = {}
    skipped: list[dict[str, str]] = []

    for name in missing:
        value = _ask_value(name)
        if value in (None, "", [], {}):
            skipped.append({"name": name, "reason": "empty value"})
            continue
        instruction = _instruction_text(value)
        if instruction:
            instructions.append({
                "param": name,
                "instruction": instruction,
                "source": "planner_param_gate",
            })
            candidates.append({
                "name": name,
                "value": None,
                "scope": "runtime_instruction",
                "target_path": "",
                "project_id": "",
                "route": route_id,
                "domain_id": str(
                    executable_steps.get("domain_id")
                    or runtime_context.get("domain_id")
                    or route_decision.get("domain")
                    or ""
                ),
                "instruction": instruction,
                "candidate_kind": "instruction",
                "param_value_write_allowed": False,
                "source": "planner_param_gate",
            })
            skipped.append({"name": name, "reason": "natural language instruction"})
            continue
        answered[name] = value
        scope = _ask_scope(name)
        scopes[name] = scope
        if scope in {"project", "route_project"} and not project_id:
            project_id = ask_project_id_for_writeback(project_id)
            if project_id:
                user_params["project_id"] = project_id
                runtime_context["project_id"] = project_id
        path = _target_path(scope, route_id, project_id)
        param_value_write_allowed = scope != "runtime_only" and path is not None
        if path is not None:
            target_paths.append(str(path))
        elif scope != "runtime_only":
            skipped.append({"name": name, "reason": f"scope={scope} has no target"})
        candidates.append({
            "name": name,
            "value": value,
            "scope": scope,
            "target_path": str(path) if path is not None else "",
            "project_id": project_id if scope in {"project", "route_project"} else "",
            "route": route_id,
            "domain_id": str(
                executable_steps.get("domain_id")
                or runtime_context.get("domain_id")
                or route_decision.get("domain")
                or ""
            ),
            "param_value_write_allowed": param_value_write_allowed,
            "source": "planner_param_gate",
        })

    params = runtime_context.setdefault("params", {})
    if isinstance(params, dict):
        params.update(answered)
    user_params.update(answered)
    if instructions:
        existing_instructions = runtime_context.get("planner_param_instructions", [])
        if not isinstance(existing_instructions, list):
            existing_instructions = []
        all_instructions = [*existing_instructions, *instructions]
        runtime_context["planner_param_instructions"] = all_instructions
        runtime_context[PLANNER_PARAM_INSTRUCTIONS_KEY] = all_instructions
        user_params[PLANNER_PARAM_INSTRUCTIONS_KEY] = all_instructions

    candidate_pool_path = _write_candidate_pool(
        checkpoint_dir=checkpoint_dir,
        executable_steps=executable_steps,
        runtime_context=runtime_context,
        route_decision=route_decision,
        user_request=user_request,
        missing_params=missing,
        candidates=candidates,
        instructions=runtime_context.get("planner_param_instructions", []),
    )

    report = {
        "status": "converged" if answered else "skipped",
        "missing_params": missing,
        "answered_params": answered,
        "runtime_instructions": runtime_context.get("planner_param_instructions", []),
        "param_scopes": scopes,
        "candidate_params": [item["name"] for item in candidates],
        "written_params": [],
        "skipped_params": skipped,
        "target_paths": sorted(set(target_paths)),
        "candidate_pool_path": candidate_pool_path,
        "project_id": project_id,
    }
    write_json(PLANNER_PARAM_GATE_STATE_PATH, sanitize_for_log(report))
    return report
