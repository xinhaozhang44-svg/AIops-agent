from __future__ import annotations

from typing import Any

from core.checkpoint import PipelineCheckpoint
from core.clarifier import ask_missing_params_with_metadata, ask_project_id_for_writeback
from core.critic import critic
from core.domain_registry import (
    domain_param_ids,
    required_param_ids,
    load_domain,
    load_registry,
    validate_domain_against_registry,
    validate_param_values_against_registry,
)
from core.domain_param_loader import (
    build_llm_domain_view,
    converge_domain_params,
    resolve_domain_params,
    writeback_needs_project_id,
)
from core.execution_router import route_execution
from core.io_utils import write_json
from core.judge import judge
from core.orchestrator import run_executor_batches
from core.planner_param_gate import PLANNER_PARAM_INSTRUCTIONS_KEY, resolve_planner_params
from core.prompt_compactor import artifact_prompt_view, build_artifact_manifest, compact_previous_artifacts
from core.progress import ProgressReporter
from core.review_history import append_review_errors, load_review_history, history_path
from core.step_planner import plan_executable_steps
from core.trace_logger import trace_event


def _domain_context_from_domain(domain: dict[str, Any], registry: dict[str, Any]) -> dict[str, Any]:
    llm_view = build_llm_domain_view(domain, registry, {})
    artifacts = llm_view.get("artifacts", [])
    files = [
        item.get("path")
        for item in artifacts
        if isinstance(item, dict) and item.get("path")
    ]
    llm_domain = domain.get("llm_domain", {}) if isinstance(domain.get("llm_domain"), dict) else {}
    artifact_templates = llm_domain.get("artifact_templates", {})
    if not isinstance(artifact_templates, dict):
        artifact_templates = {}
    recipe_name = str(llm_domain.get("default_recipe", "domain_default"))
    return {
        **domain,
        "matched": True,
        "domain_id": str(domain.get("id", "")),
        "matched_aliases": [],
        "reason": "domain selected",
        "default_policy": {
            "execution_strategy": "script_generate_recipe_first",
            "execution_safety": "dry_run_artifacts_only",
            "credential_policy": "never_inline_secrets",
        },
        "param_contract": {},
        "enterprise_flow": {"stages": llm_view.get("flow", [])},
        "artifact_contract": {
            "recommended_files": files,
            "responsibilities": {
                item.get("path"): [item.get("purpose", "")]
                for item in artifacts
                if isinstance(item, dict) and item.get("path")
            },
        },
        "acceptance_rules": llm_view.get("acceptance_rules", {}),
        "artifact_recipes": {
            recipe_name: {
                "flow": llm_view.get("flow", []),
                "files": files,
                "capabilities": [],
                "template_mode": llm_domain.get("template_mode", ""),
                "template_params": llm_domain.get("template_params", {}),
                "template_files": sorted(str(path) for path in artifact_templates),
            }
        },
        "template_contract": {
            "mode": llm_domain.get("template_mode", ""),
            "params": llm_domain.get("template_params", {}),
            "rules": llm_domain.get("generation_rules", []),
            "artifact_templates": artifact_templates,
        },
        "llm_domain_view": llm_view,
    }


def _domain_intent(
    route_decision: dict[str, Any],
    domain: dict[str, Any],
    registry: dict[str, Any],
    coarse_plan: dict[str, Any],
) -> dict[str, Any]:
    required_ids = [
        str(item)
        for item in domain.get("params", {}).get("required", [])
        if str(item).strip()
    ]
    details: list[dict[str, Any]] = []
    required: list[str] = []
    for param_id in required_ids:
        spec = registry[param_id]
        required.append(str(spec["short_name"]))
        details.append({
            "name": spec["short_name"],
            "param_id": param_id,
            "description": spec.get("description", ""),
            "example": spec.get("example", ""),
            "missing_reason": f"{domain.get('title') or domain.get('id')} 需要该参数。",
            "source": "domain",
            "availability_hint": "domain_required",
        })
    llm_domain = domain.get("llm_domain", {}) if isinstance(domain.get("llm_domain"), dict) else {}
    return {
        "route": route_decision["route"],
        "operation": route_decision.get("operation", route_decision["route"]),
        "domain_id": domain.get("id", ""),
        "selected_capabilities": [],
        "selected_flow": llm_domain.get("flow", []),
        "selected_artifact_recipe": llm_domain.get("default_recipe", ""),
        "assumptions": [],
        "coarse_plan": coarse_plan,
        "required_params": required,
        "required_param_ids": required_ids,
        "required_param_details": details,
        "known_params": {},
        "missing_params": required,
    }


def _param_detail_summary(required_param_details: list[dict[str, Any]]) -> list[str]:
    summary: list[str] = []
    for item in required_param_details:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        description = str(item.get("description", "")).strip()
        example = str(item.get("example", "")).strip()
        detail = f"{name}：{description}" if description else name
        if example:
            detail += f"（示例：{example}）"
        summary.append(detail)
    return summary


def _param_load_summary(
    domain: dict[str, Any],
    registry: dict[str, dict[str, Any]],
) -> list[str]:
    required_ids = set(required_param_ids(domain))
    summary: list[str] = []
    for param_id in domain_param_ids(domain):
        spec = registry.get(param_id, {})
        name = str(spec.get("short_name") or param_id).strip()
        description = str(spec.get("description", "")).strip()
        target = str(spec.get("write_back_target", "none")).strip()
        labels = ["必填" if param_id in required_ids else "可选"]
        if target and target != "none":
            labels.append(f"写回:{target}")
        detail = f"{name}：{description}" if description else name
        detail += f"（{', '.join(labels)}）"
        summary.append(detail)
    return summary


def _collect_user_input_params(reports: list[dict[str, Any]]) -> list[str]:
    params: list[str] = []
    for report in reports:
        for issue in report.get("issues", []):
            if issue.get("need_user_input") and issue.get("param"):
                params.append(issue["param"])
    return sorted(set(params))


def _report_verdict(report: dict[str, Any]) -> str:
    return str(report.get("verdict") or report.get("status") or "failed")


def _emit_report(progress: ProgressReporter, name: str, report: dict[str, Any]) -> None:
    verdict = _report_verdict(report)
    if verdict == "passed":
        progress.info(f"{name} passed")
        return
    progress.warn(f"{name} failed")
    for issue in report.get("issues", []):
        if not isinstance(issue, dict):
            continue
        issue_type = issue.get("type", "issue")
        param = issue.get("param")
        reason = issue.get("reason", "")
        if param:
            progress.info(f"- {issue_type} param={param}: {reason}")
        else:
            progress.info(f"- {issue_type}: {reason}")


def _emit_artifact_summary(progress: ProgressReporter, artifact_result: dict[str, Any]) -> None:
    artifact = artifact_result.get("artifact", {})
    generated_files = artifact.get("generated_files", {})
    file_names = sorted(generated_files) if isinstance(generated_files, dict) else []
    generation_status = artifact.get("generation_status")
    if generation_status:
        progress.info(f"generation_status={generation_status}")
    if file_names:
        progress.info(f"generated_files={', '.join(file_names)}")
    if artifact.get("generation_error"):
        progress.warn(f"generation_error={artifact['generation_error']}")


def _artifact_summary_for_repair(artifact_result: dict[str, Any]) -> dict[str, Any]:
    artifact = artifact_result.get("artifact", {})
    generated_files = artifact.get("generated_files", {})
    file_summaries: list[dict[str, Any]] = []
    if isinstance(generated_files, dict):
        for name, content in generated_files.items():
            text = content if isinstance(content, str) else str(content)
            file_summaries.append({
                "path": name,
                "chars": len(text),
                "lines": len(text.splitlines()),
            })
    return {
        "kind": artifact.get("kind"),
        "generation_status": artifact.get("generation_status", ""),
        "generation_error": artifact.get("generation_error", ""),
        "written_files": artifact.get("written_files", []),
        "generated_files": generated_files if isinstance(generated_files, dict) else {},
        "artifact_manifest": artifact.get("artifact_manifest") or build_artifact_manifest(
            generated_files if isinstance(generated_files, dict) else {},
            artifact.get("artifact_plan", {}),
            artifact.get("param_bindings", []),
            artifact.get("compliance", []),
            artifact.get("notes", []),
        ),
        "artifact_plan": artifact.get("artifact_plan", {}),
        "executable_steps": artifact.get("planner_output", {}),
        "files": file_summaries,
    }


def _load_previous_artifacts_from_checkpoint(
    checkpoint: PipelineCheckpoint,
    max_attempts: int,
) -> list[dict[str, Any]]:
    if not checkpoint.resume:
        return []
    previous: list[dict[str, Any]] = []
    for attempt in range(1, max_attempts + 1):
        output = checkpoint.read_output(f"10_execute_attempt_{attempt}")
        if isinstance(output, dict) and isinstance(output.get("artifact"), dict):
            previous.append(_artifact_summary_for_repair(output))
    return previous


def _repair_feedback_from_reports(
    attempt: int,
    judge_report: dict[str, Any],
    critic_report: dict[str, Any],
) -> list[dict[str, Any]]:
    feedback: list[dict[str, Any]] = []
    for source, report in (("judge", judge_report), ("critic", critic_report)):
        for issue in report.get("issues", []):
            if not isinstance(issue, dict):
                continue
            feedback.append({
                "attempt": attempt,
                "source": source,
                "type": issue.get("type", "issue"),
                "severity": issue.get("severity", ""),
                "file": issue.get("file") or issue.get("artifact_path"),
                "artifact_path": issue.get("artifact_path") or issue.get("file"),
                "batch_id": issue.get("batch_id"),
                "param": issue.get("param"),
                "expected": issue.get("expected"),
                "actual": issue.get("actual"),
                "reason": issue.get("reason", ""),
                "suggestion": issue.get("suggestion", ""),
                "need_user_input": bool(issue.get("need_user_input", False)),
            })
    return feedback


def _needs_user_input(feedback: list[dict[str, Any]]) -> bool:
    return any(item.get("need_user_input") for item in feedback)


def _emit_convergence_report(progress: ProgressReporter, report: dict[str, Any]) -> None:
    progress.kv("converger_status", report.get("status"))
    progress.kv("project_id", report.get("project_id") or "未设置")
    progress.items("target_paths", report.get("target_paths", []))
    progress.kv("user_list_target", report.get("target_path"))
    if report.get("reason"):
        progress.kv("converger_reason", report.get("reason"))
    progress.items("written_params", report.get("written_params", []))
    progress.items("skipped_params", [
        f"{item.get('name')}: {item.get('reason')}"
        for item in report.get("skipped_params", [])
        if isinstance(item, dict)
    ])


def _emit_final_failure(progress: ProgressReporter, last_result: dict[str, Any], params_to_ask: list[str]) -> None:
    judge_report = last_result.get("judge_report", {})
    critic_report = last_result.get("critic_report", {})
    progress.warn("流程未通过最终校验")
    progress.kv("judge_verdict", _report_verdict(judge_report))
    progress.kv("critic_verdict", _report_verdict(critic_report))
    progress.kv("user_input_required", bool(params_to_ask))
    if params_to_ask:
        progress.items("params_to_ask", params_to_ask)
    else:
        progress.kv("stop_reason", "quality_or_generation_issue_not_repairable_in_current_loop")


def _missing_params_result(
    attempt: int,
    route_decision: dict[str, Any],
    coarse_plan: dict[str, Any],
    intent: dict[str, Any],
    runtime_context: dict[str, Any],
) -> dict[str, Any]:
    return {
        "status": "failed",
        "reason": "missing_params_non_interactive",
        "attempt": attempt,
        "route_decision": route_decision,
        "coarse_plan": coarse_plan,
        "intent": intent,
        "runtime_context": runtime_context,
    }


def _stage_failed_result(
    stage_name: str,
    error: Exception,
    route_decision: dict[str, Any],
    coarse_plan: dict[str, Any],
    intent: dict[str, Any],
    runtime_context: dict[str, Any] | None = None,
    attempt: int = 0,
) -> dict[str, Any]:
    error_message = f"{type(error).__name__}: {error}"
    try:
        from llm import last_raw_output_path
        raw_output_path = last_raw_output_path()
    except Exception:
        raw_output_path = ""
    report = {
        "status": "failed",
        "stage": stage_name,
        "reason": error_message,
        "llm_raw_output": raw_output_path,
    }
    write_json("runtime/error_state.json", {stage_name: report})
    return {
        "status": "failed",
        "reason": "stage_failed",
        "failed_stage": stage_name,
        "stage_error": error_message,
        "llm_raw_output": raw_output_path,
        "attempt": attempt,
        "route_decision": route_decision,
        "coarse_plan": coarse_plan,
        "intent": intent,
        "runtime_context": runtime_context or {
            "missing_params": [],
            "missing_param_details": [],
            "missing_param_guide": f"{stage_name} 阶段失败，流程已停止。",
            "params": {},
        },
    }


def _filter_dropped_missing(runtime_context: dict[str, Any], dropped_params: set[str]) -> None:
    if not dropped_params:
        return
    runtime_context["missing_params"] = [
        name for name in runtime_context.get("missing_params", [])
        if name not in dropped_params
    ]
    runtime_context["missing_param_details"] = [
        item for item in runtime_context.get("missing_param_details", [])
        if not isinstance(item, dict) or item.get("name") not in dropped_params
    ]
    runtime_context["missing_param_guide"] = (
        "没有缺失参数。" if not runtime_context["missing_params"]
        else runtime_context.get("missing_param_guide", "")
    )


def run_pipeline(
    user_request: str,
    domain_id: str,
    workload_size: str = "large",
    interactive: bool = True,
    max_attempts: int = 2,
    progress_enabled: bool | None = None,
    checkpoint_dir: str | None = None,
) -> dict[str, Any]:
    progress = ProgressReporter(enabled=interactive if progress_enabled is None else progress_enabled)
    checkpoint = PipelineCheckpoint(checkpoint_dir, user_request, domain_id, workload_size)
    if checkpoint_dir:
        user_request = user_request or checkpoint.saved_user_request()
        domain_id = domain_id or checkpoint.saved_explicit_route() or ""
        workload_size = workload_size or checkpoint.saved_workload_size() or "large"

    workload_size = workload_size if workload_size in {"small", "large"} else "large"

    # ── 1. 加载 domain ──────────────────────────────────────────────
    progress.stage("加载领域能力地图")
    with progress.timed("load_domain"):
        domain_payload = checkpoint.run(
            "02_load_domain_context",
            {"domain_id": domain_id},
            lambda: {
                "registry": load_registry(),
                "domain": load_domain(domain_id),
            },
        )
    registry: dict[str, Any] = domain_payload["registry"]
    domain_definition: dict[str, Any] = domain_payload["domain"]
    validate_domain_against_registry(domain_definition, registry)
    validate_param_values_against_registry(registry)
    domain_context = _domain_context_from_domain(domain_definition, registry)

    # route_id 作为参数存储路径的字符串 key，取 domain yaml 里的 route 字段，否则用 domain_id
    route_id = str(domain_definition.get("route") or domain_id)
    route_decision: dict[str, Any] = {
        "route": route_id,
        "domain": domain_id,
        "operation": domain_id,
        "execution_mode": "script_generate",
        "workload_size": workload_size,
    }
    checkpoint.update_metadata(
        user_request=user_request,
        explicit_route=domain_id,
        workload_size=workload_size,
    )
    trace_event("domain", "loaded", {
        "domain": domain_context.get("domain_id"),
        "param_count": len(domain_definition.get("params", {}).get("required", [])),
    })
    progress.kv("domain_id", domain_context.get("domain_id") or "<none>")

    # ── 2. 加载 domain 默认流程（直接从 domain flow 生成，不调用 LLM）────
    progress.stage("加载 domain 默认流程")
    llm_domain = domain_definition.get("llm_domain", {}) if isinstance(domain_definition.get("llm_domain"), dict) else {}
    coarse_plan = checkpoint.run(
        "03_coarse_decompose",
        {"domain_id": domain_id, "source": "domain_first"},
        lambda: {
            "user_request": user_request,
            "route": route_id,
            "purpose": "domain_flow",
            "stages": [
                {"name": str(stage), "needs": []}
                for stage in llm_domain.get("flow", [])
            ],
        },
    )
    progress.items("domain_flow", [stage.get("name", stage) for stage in coarse_plan.get("stages", [])])

    user_params: dict[str, Any] = checkpoint.saved_user_params() if checkpoint_dir else {}

    # ── 3. 规划并预览参数（直接从 domain params 生成，不调用 LLM）───────
    progress.stage("规划并预览参数")
    intent = checkpoint.run(
        "04_plan_intent",
        {"domain": domain_definition.get("id"), "source": "domain_first"},
        lambda: _domain_intent(route_decision, domain_definition, registry, coarse_plan),
    )
    try:
        param_preview = resolve_domain_params(
            user_request=user_request,
            route_decision=route_decision,
            domain=domain_definition,
            registry=registry,
            user_params=user_params,
        )
    except Exception as exc:
        progress.warn(f"参数预览失败：{type(exc).__name__}: {exc}")
        param_preview = {
            "required_params": intent.get("required_params", []),
            "params": {},
            "missing_params": intent.get("missing_params", []),
            "param_sources": {},
        }
    progress.items("required_params", param_preview.get("required_params", intent.get("required_params", [])))
    progress.mapping("known_params", param_preview.get("params", {}))
    progress.items("unknown_params", param_preview.get("missing_params", []))
    progress.mapping("param_sources", param_preview.get("param_sources", {}))
    progress.items("param_requirements", _param_detail_summary(intent.get("required_param_details", [])))

    # ── 4. 环境画像（domain_first 跳过 profile_loader，参数由 registry 管理）
    profiles: dict[str, Any] = checkpoint.run(
        "05_load_profiles",
        {"source": "domain_first_param_values"},
        lambda: {"domain_first": True, "profile_loader_report": {"available_top_level_keys": [], "still_missing": []}},
    )

    if workload_size == "small" or str(domain_definition.get("loop", "")).strip() == "small_loop":
        from core.small_loop import run_small_loop

        progress.stage("进入 small loop")
        return run_small_loop(
            user_request=user_request,
            domain_id=domain_id,
            workload_size=workload_size,
            interactive=interactive,
            max_attempts=max_attempts,
            checkpoint=checkpoint,
            progress=progress,
            route_decision=route_decision,
            coarse_plan=coarse_plan,
            intent=intent,
            domain_definition=domain_definition,
            registry=registry,
            domain_context=domain_context,
            checkpoint_dir=checkpoint_dir,
        )

    review_history = load_review_history(route_id)
    progress.kv("review_history_file", str(history_path(route_id)))
    progress.kv("review_history_loaded", len(review_history))

    repair_feedback: list[dict[str, Any]] = []
    previous_artifacts: list[dict[str, Any]] = _load_previous_artifacts_from_checkpoint(checkpoint, max_attempts)
    dropped_params: set[str] = set(checkpoint.saved_dropped_params() if checkpoint_dir else [])

    last_result: dict[str, Any] = {}
    planner_output_cache: dict[str, Any] | None = None

    for attempt in range(1, max_attempts + 1):
        loop_mode = "artifact_repair" if repair_feedback else "initial"
        progress.stage(f"解析当前参数 attempt={attempt}/{max_attempts}")
        progress.kv("loop_mode", loop_mode)
        progress.kv("repair_feedback_count", len(repair_feedback))

        # ── 5. 参数解析 ────────────────────────────────────────────────
        try:
            with progress.timed("resolve_params"):
                runtime_context = checkpoint.run(
                    f"06_resolve_params_attempt_{attempt}",
                    {
                        "user_request": user_request,
                        "domain_id": domain_id,
                        "user_params": user_params,
                        "repair_feedback": repair_feedback,
                    },
                    lambda: resolve_domain_params(
                        user_request=user_request,
                        route_decision=route_decision,
                        domain=domain_definition,
                        registry=registry,
                        user_params=user_params,
                    ),
                )
        except Exception as exc:
            progress.warn(f"解析当前参数失败：{type(exc).__name__}: {exc}")
            return checkpoint.fail(
                f"06_resolve_params_attempt_{attempt}",
                _stage_failed_result("resolve_params", exc, route_decision, coarse_plan, intent, attempt=attempt),
            )

        runtime_context["domain_context"] = domain_context
        runtime_context["review_history"] = review_history
        _filter_dropped_missing(runtime_context, dropped_params)
        progress.info(
            f"known={len(runtime_context.get('params', {}))} "
            f"unknown={len(runtime_context.get('missing_params', []))}"
        )
        progress.items("required_params", runtime_context.get("required_params", []))
        progress.mapping("known_params", runtime_context.get("params", {}))
        progress.items("unknown_params", runtime_context.get("missing_params", []))
        progress.mapping("param_sources", runtime_context.get("param_sources", {}))
        progress.items("dropped_params", sorted(dropped_params))

        # resume 模式：跳过旧 attempt 的缺参快照
        if (
            checkpoint.resume
            and runtime_context.get("missing_params")
            and checkpoint.failed_stage()
            and not checkpoint.failed_stage().startswith(f"06_resolve_params_attempt_{attempt}")
            and any(checkpoint.has_output(f"06_resolve_params_attempt_{later}") for later in range(attempt + 1, max_attempts + 1))
        ):
            progress.info("resume 跳过旧 attempt 的缺参快照，继续读取后续 checkpoint")
            continue

        # ── 6. 交互式补参 ──────────────────────────────────────────────
        if runtime_context.get("missing_params") and interactive:
            progress.stage("等待用户补充缺失信息")
            progress.warn(f"需要补充 {len(runtime_context['missing_params'])} 个参数")
            with progress.timed("clarifier.ask_missing_params"):
                clarification = ask_missing_params_with_metadata(
                    missing_params=runtime_context["missing_params"],
                    required_param_details=intent.get("required_param_details"),
                    user_request=user_request,
                    current_params=runtime_context.get("params", {}),
                )
            answered_params = clarification["answers"]
            progress.mapping("accepted_params", answered_params)
            progress.items("persistable_params", clarification["persistable_params"])
            progress.items("plan_dropped_params", clarification.get("dropped_params", []))
            dropped_params.update(clarification.get("dropped_params", []))
            project_id = str(runtime_context.get("project_id", "")).strip()
            if writeback_needs_project_id(registry, clarification["persistable_params"]):
                project_id = ask_project_id_for_writeback(project_id)
                if project_id:
                    user_params["project_id"] = project_id
            user_params.update(answered_params)
            checkpoint_inputs = dict(answered_params)
            if project_id:
                checkpoint_inputs["project_id"] = project_id
            checkpoint.update_runtime_inputs(user_params=checkpoint_inputs, dropped_params=dropped_params)
            progress.stage("沉淀可复用参数")
            if project_id:
                progress.kv("project_id", project_id)
            with progress.timed("converge_params"):
                convergence_report = converge_domain_params(
                    route_decision,
                    answered_params,
                    registry,
                    project_id=project_id,
                    persistable_params=clarification["persistable_params"],
                )
            _emit_convergence_report(progress, convergence_report)
            continue

        if runtime_context.get("missing_params") and not interactive:
            progress.warn("非交互模式发现缺失参数，停止执行，不进入产物生成")
            progress.items("missing_params", runtime_context.get("missing_params", []))
            return checkpoint.fail(
                f"06_resolve_params_attempt_{attempt}",
                _missing_params_result(
                    attempt=attempt,
                    route_decision=route_decision,
                    coarse_plan=coarse_plan,
                    intent=intent,
                    runtime_context=runtime_context,
                ),
            )

        # ── 7. 生成执行步骤 ─────────────────────────────────────────────
        progress.stage("生成执行步骤")
        if planner_output_cache is not None and repair_feedback:
            executable_steps = planner_output_cache
            progress.info("复用首次 step_planner 输出，仅重跑 executor repair batch")
        else:
            try:
                with progress.timed("plan_executable_steps"):
                    executable_steps = checkpoint.run(
                        f"07_plan_executable_steps_attempt_{attempt}",
                        {
                            "user_request": user_request,
                            "runtime_context": runtime_context,
                            "repair_feedback": [],
                        },
                        lambda: plan_executable_steps(
                            user_request,
                            route_decision,
                            runtime_context,
                            repair_feedback=[],
                        ),
                    )
            except Exception as exc:
                progress.warn(f"生成执行步骤失败：{type(exc).__name__}: {exc}")
                return checkpoint.fail(
                    f"07_plan_executable_steps_attempt_{attempt}",
                    _stage_failed_result("plan_executable_steps", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
                )
            planner_output_cache = executable_steps

        executable_steps["domain_id"] = intent.get("domain_id", "")
        executable_steps["selected_capabilities"] = intent.get("selected_capabilities", [])
        executable_steps["selected_flow"] = intent.get("selected_flow", [])
        executable_steps["selected_artifact_recipe"] = intent.get("selected_artifact_recipe", "")
        progress.items("planned_steps", executable_steps.get("steps", []))
        if repair_feedback:
            progress.items("repair_feedback", [
                f"{item.get('source')}:{item.get('type')} {item.get('reason')}"
                for item in repair_feedback
            ])

        progress.stage("planner 参数审计")
        planner_param_report = resolve_planner_params(
            executable_steps=executable_steps,
            runtime_context=runtime_context,
            route_decision=route_decision,
            user_params=user_params,
            interactive=interactive,
            progress=progress,
            checkpoint_dir=checkpoint.path,
            user_request=user_request,
        )
        progress.mapping("planner_param_answers", planner_param_report.get("answered_params", {}))
        progress.items("planner_param_candidates", planner_param_report.get("candidate_params", []))
        progress.items("planner_param_targets", planner_param_report.get("target_paths", []))
        if planner_param_report.get("candidate_pool_path"):
            progress.kv("planner_param_candidate_pool", planner_param_report.get("candidate_pool_path"))
        checkpoint_inputs = dict(planner_param_report.get("answered_params", {}))
        if planner_param_report.get("runtime_instructions"):
            checkpoint_inputs[PLANNER_PARAM_INSTRUCTIONS_KEY] = planner_param_report["runtime_instructions"]
        if planner_param_report.get("project_id"):
            checkpoint_inputs["project_id"] = planner_param_report["project_id"]
        if checkpoint_inputs:
            checkpoint.update_runtime_inputs(user_params=checkpoint_inputs, dropped_params=dropped_params)

        # ── 8. 规划执行方式 ─────────────────────────────────────────────
        progress.stage("规划执行方式")
        try:
            with progress.timed("route_execution"):
                execution_plan = checkpoint.run(
                    f"08_route_execution_attempt_{attempt}",
                    {"runtime_context": runtime_context},
                    lambda: route_execution(runtime_context),
                )
        except Exception as exc:
            progress.warn(f"规划执行方式失败：{type(exc).__name__}: {exc}")
            return checkpoint.fail(
                f"08_route_execution_attempt_{attempt}",
                _stage_failed_result("route_execution", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
            )
        progress.mapping("execution_plan", execution_plan)

        # ── 9. 生成预览产物 ─────────────────────────────────────────────
        progress.stage("生成预览产物")
        try:
            with progress.timed("execute"):
                artifact_result = checkpoint.run(
                    f"10_execute_attempt_{attempt}",
                    {
                        "runtime_context": runtime_context,
                        "executable_steps": executable_steps,
                        "execution_plan": execution_plan,
                        "repair_feedback": repair_feedback,
                        "previous_artifacts": compact_previous_artifacts(previous_artifacts),
                    },
                    lambda: run_executor_batches(
                        runtime_context=runtime_context,
                        planner_output=executable_steps,
                        repair_feedback=repair_feedback,
                        previous_artifacts=previous_artifacts,
                    ),
                )
        except Exception as exc:
            progress.warn(f"生成预览产物失败：{type(exc).__name__}: {exc}")
            try:
                from llm import last_raw_output_path
                raw_output_path = last_raw_output_path()
            except Exception:
                raw_output_path = ""
            if raw_output_path:
                progress.kv("LLM原始输出", raw_output_path)
            return checkpoint.fail(
                f"10_execute_attempt_{attempt}",
                _stage_failed_result("execute", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
            )

        artifact_result["domain_context"] = domain_context
        artifact_result["requirement"] = {
            "domain_id": intent.get("domain_id", ""),
            "operation": intent.get("operation", ""),
            "selected_capabilities": intent.get("selected_capabilities", []),
            "selected_flow": intent.get("selected_flow", []),
            "selected_artifact_recipe": intent.get("selected_artifact_recipe", ""),
            "assumptions": intent.get("assumptions", []),
        }
        _emit_artifact_summary(progress, artifact_result)

        # ── 10. Judge ───────────────────────────────────────────────────
        progress.stage("校验产物完整性")
        try:
            with progress.timed("judge"):
                judge_report = checkpoint.run(
                    f"11_judge_attempt_{attempt}",
                    {
                        "runtime_context": runtime_context,
                        "artifact_result": artifact_prompt_view(artifact_result),
                    },
                    lambda: judge(runtime_context, artifact_result),
                )
        except Exception as exc:
            progress.warn(f"校验产物完整性失败：{type(exc).__name__}: {exc}")
            return checkpoint.fail(
                f"11_judge_attempt_{attempt}",
                _stage_failed_result("judge", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
            )
        _emit_report(progress, "judge", judge_report)

        # ── 11. Critic ──────────────────────────────────────────────────
        if _report_verdict(judge_report) == "passed":
            progress.stage("审查产物风险")
            try:
                with progress.timed("critic"):
                    critic_report = checkpoint.run(
                        f"12_critic_attempt_{attempt}",
                        {
                            "runtime_context": runtime_context,
                            "artifact_result": artifact_prompt_view(artifact_result),
                        },
                        lambda: critic(runtime_context, artifact_result),
                    )
            except Exception as exc:
                progress.warn(f"审查产物风险失败：{type(exc).__name__}: {exc}")
                try:
                    from llm import last_raw_output_path
                    raw_output_path = last_raw_output_path()
                except Exception:
                    raw_output_path = ""
                if raw_output_path:
                    progress.kv("LLM原始输出", raw_output_path)
                return checkpoint.fail(
                    f"12_critic_attempt_{attempt}",
                    _stage_failed_result("critic", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
                )
            _emit_report(progress, "critic", critic_report)
        else:
            critic_report = {
                "verdict": "skipped",
                "status": "skipped",
                "module": "critic",
                "issues": [],
            }
            progress.warn("跳过 critic：judge 未通过，先处理完整性问题")

        last_result = {
            "workload_size": workload_size,
            "attempt": attempt,
            "route_decision": route_decision,
            "domain_context": domain_context,
            "requirement": intent,
            "coarse_plan": coarse_plan,
            "intent": intent,
            "runtime_context": runtime_context,
            "executable_steps": executable_steps,
            "artifact_result": artifact_result,
            "judge_report": judge_report,
            "critic_report": critic_report,
        }

        new_history_entries = append_review_errors(
            route=route_id,
            attempt=attempt,
            judge_report=judge_report,
            critic_report=critic_report,
        )
        if new_history_entries:
            progress.kv("review_history_appended", len(new_history_entries))
            review_history = load_review_history(route_id)
            runtime_context["review_history"] = review_history

        if _report_verdict(judge_report) == "passed" and _report_verdict(critic_report) == "passed":
            last_result["status"] = "passed"
            progress.done("流程完成")
            return checkpoint.complete(last_result)

        params_to_ask = _collect_user_input_params([judge_report, critic_report])
        if interactive and params_to_ask:
            progress.stage("根据审查结果补充参数")
            with progress.timed("clarifier.ask_repair_params"):
                clarification = ask_missing_params_with_metadata(
                    missing_params=params_to_ask,
                    user_request=user_request,
                    current_params=runtime_context.get("params", {}),
                )
            answered_params = clarification["answers"]
            progress.mapping("accepted_params", answered_params)
            progress.items("persistable_params", clarification["persistable_params"])
            progress.items("plan_dropped_params", clarification.get("dropped_params", []))
            dropped_params.update(clarification.get("dropped_params", []))
            project_id = str(runtime_context.get("project_id", "")).strip()
            if writeback_needs_project_id(registry, clarification["persistable_params"]):
                project_id = ask_project_id_for_writeback(project_id)
                if project_id:
                    user_params["project_id"] = project_id
            user_params.update(answered_params)
            progress.stage("沉淀审查补充参数")
            if project_id:
                progress.kv("project_id", project_id)
            with progress.timed("converge_repair_params"):
                convergence_report = converge_domain_params(
                    route_decision,
                    answered_params,
                    registry,
                    project_id=project_id,
                    persistable_params=clarification["persistable_params"],
                )
            _emit_convergence_report(progress, convergence_report)
            continue

        next_feedback = _repair_feedback_from_reports(attempt, judge_report, critic_report)
        if (
            next_feedback
            and attempt < max_attempts
            and not _needs_user_input(next_feedback)
        ):
            progress.stage("进入产物修复轮")
            progress.items("repair_feedback_next", [
                f"{item.get('source')}:{item.get('type')} {item.get('reason')}"
                for item in next_feedback
            ])
            previous_artifacts.append(_artifact_summary_for_repair(artifact_result))
            repair_feedback = next_feedback
            continue

        last_result["status"] = "failed"
        _emit_final_failure(progress, last_result, params_to_ask)
        return checkpoint.fail(f"attempt_{attempt}_final_quality_gate", last_result)

    last_result["status"] = "failed"
    last_result["reason"] = f"reached max_attempts={max_attempts}"
    progress.warn(f"达到最大尝试次数 max_attempts={max_attempts}")
    return checkpoint.fail("max_attempts", last_result)
