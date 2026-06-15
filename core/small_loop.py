from __future__ import annotations

from typing import Any

from core.checkpoint import PipelineCheckpoint
from core.clarifier import ask_missing_params_with_metadata, ask_project_id_for_writeback
from core.critic import critic
from core.domain_param_loader import (
    converge_domain_params,
    resolve_domain_params,
    writeback_needs_project_id,
)
from core.execution_router import route_execution
from core.executor import execute
from core.judge import judge
from core.prompt_compactor import artifact_prompt_view, compact_previous_artifacts
from core.planner_param_gate import PLANNER_PARAM_INSTRUCTIONS_KEY, resolve_planner_params
from core.progress import ProgressReporter
from core.step_planner import plan_executable_steps


def _report_verdict(report: dict[str, Any]) -> str:
    return str(report.get("status") or report.get("verdict") or "").lower()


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


def _artifact_summary_for_repair(artifact_result: dict[str, Any]) -> dict[str, Any]:
    artifact = artifact_result.get("artifact", {})
    generated_files = artifact.get("generated_files", {})
    return {
        "generated_files": generated_files if isinstance(generated_files, dict) else {},
        "artifact_manifest": artifact.get("artifact_manifest", {}),
        "notes": artifact.get("notes", [])[:8] if isinstance(artifact.get("notes", []), list) else [],
        "param_bindings": artifact.get("param_bindings", [])[:20] if isinstance(artifact.get("param_bindings", []), list) else [],
        "compliance": artifact.get("compliance", [])[:20] if isinstance(artifact.get("compliance", []), list) else [],
    }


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
                "param": issue.get("param"),
                "expected": issue.get("expected"),
                "actual": issue.get("actual"),
                "file": issue.get("file"),
                "artifact_path": issue.get("artifact_path") or issue.get("file"),
                "batch_id": issue.get("batch_id"),
                "reason": issue.get("reason", ""),
                "suggestion": issue.get("suggestion", ""),
                "need_user_input": bool(issue.get("need_user_input", False)),
            })
    return feedback


def _needs_user_input(feedback: list[dict[str, Any]]) -> bool:
    return any(bool(item.get("need_user_input")) for item in feedback)


def _collect_user_input_params(reports: list[dict[str, Any]]) -> list[str]:
    params: list[str] = []
    seen: set[str] = set()
    for report in reports:
        for issue in report.get("issues", []):
            if not isinstance(issue, dict) or not issue.get("need_user_input"):
                continue
            param = str(issue.get("param") or "").strip()
            if param and param not in seen:
                params.append(param)
                seen.add(param)
    return params


def _stage_failed_result(
    stage: str,
    exc: Exception,
    route_decision: dict[str, Any],
    coarse_plan: dict[str, Any],
    intent: dict[str, Any],
    runtime_context: dict[str, Any] | None = None,
    attempt: int = 0,
) -> dict[str, Any]:
    return {
        "status": "failed",
        "reason": "stage_failed",
        "failed_stage": stage,
        "stage_error": f"{type(exc).__name__}: {exc}",
        "attempt": attempt,
        "route_decision": route_decision,
        "coarse_plan": coarse_plan,
        "intent": intent,
        "runtime_context": runtime_context or {},
    }


def _missing_params_result(
    *,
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


def _emit_report(progress: ProgressReporter, name: str, report: dict[str, Any]) -> None:
    progress.kv(f"{name}_status", report.get("status") or report.get("verdict"))
    issues = report.get("issues", [])
    if isinstance(issues, list) and issues:
        progress.items(f"{name}_issues", [
            f"{item.get('type')} {item.get('file') or item.get('param') or ''}: {item.get('reason')}"
            for item in issues
            if isinstance(item, dict)
        ])


def run_small_loop(
    *,
    user_request: str,
    domain_id: str,
    workload_size: str,
    interactive: bool,
    max_attempts: int,
    checkpoint: PipelineCheckpoint,
    progress: ProgressReporter,
    route_decision: dict[str, Any],
    coarse_plan: dict[str, Any],
    intent: dict[str, Any],
    domain_definition: dict[str, Any],
    registry: dict[str, Any],
    domain_context: dict[str, Any],
    checkpoint_dir: str | None = None,
) -> dict[str, Any]:
    """Run the small one-shot loop with at most one executor repair attempt."""
    small_max_attempts = max(1, min(max_attempts, 2))
    user_params: dict[str, Any] = checkpoint.saved_user_params() if checkpoint_dir else {}
    dropped_params: set[str] = set(checkpoint.saved_dropped_params() if checkpoint_dir else [])
    repair_feedback: list[dict[str, Any]] = []
    previous_artifacts: list[dict[str, Any]] = []
    planner_output_cache: dict[str, Any] | None = None
    last_result: dict[str, Any] = {}

    for attempt in range(1, small_max_attempts + 1):
        loop_mode = "executor_repair" if repair_feedback else "initial"
        progress.stage(f"small loop 解析当前参数 attempt={attempt}/{small_max_attempts}")
        progress.kv("loop_mode", loop_mode)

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
            return checkpoint.fail(
                f"06_resolve_params_attempt_{attempt}",
                _stage_failed_result("resolve_params", exc, route_decision, coarse_plan, intent, attempt=attempt),
            )

        runtime_context["domain_context"] = domain_context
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

        if runtime_context.get("missing_params") and interactive:
            progress.stage("small loop 等待用户补充缺失信息")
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
            convergence_report = converge_domain_params(
                route_decision,
                answered_params,
                registry,
                project_id=project_id,
                persistable_params=clarification["persistable_params"],
            )
            progress.kv("converger_status", convergence_report.get("status"))
            progress.kv("project_id", convergence_report.get("project_id") or "未设置")
            progress.items("target_paths", convergence_report.get("target_paths", []))
            progress.items("written_params", convergence_report.get("written_params", []))
            progress.items("skipped_params", [
                f"{item.get('name')}: {item.get('reason')}"
                for item in convergence_report.get("skipped_params", [])
                if isinstance(item, dict)
            ])
            continue

        if runtime_context.get("missing_params") and not interactive:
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

        progress.stage("small loop 生成执行步骤")
        if planner_output_cache is not None and repair_feedback:
            executable_steps = planner_output_cache
            progress.info("small loop 复用首次 planner 输出，仅重跑 executor")
        else:
            try:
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
                return checkpoint.fail(
                    f"07_plan_executable_steps_attempt_{attempt}",
                    _stage_failed_result("plan_executable_steps", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
                )
            planner_output_cache = executable_steps

        executable_steps["domain_id"] = intent.get("domain_id", "")
        executable_steps["selected_capabilities"] = intent.get("selected_capabilities", [])
        executable_steps["selected_flow"] = intent.get("selected_flow", [])
        executable_steps["selected_artifact_recipe"] = intent.get("selected_artifact_recipe", "")

        progress.stage("small loop planner 参数审计")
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

        progress.stage("small loop 规划执行方式")
        try:
            execution_plan = checkpoint.run(
                f"08_route_execution_attempt_{attempt}",
                {"runtime_context": runtime_context},
                lambda: route_execution(runtime_context),
            )
        except Exception as exc:
            return checkpoint.fail(
                f"08_route_execution_attempt_{attempt}",
                _stage_failed_result("route_execution", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
            )

        progress.stage("small loop 生成产物")
        try:
            artifact_result = checkpoint.run(
                f"10_execute_attempt_{attempt}",
                {
                    "runtime_context": runtime_context,
                    "executable_steps": executable_steps,
                    "execution_plan": execution_plan,
                    "repair_feedback": repair_feedback,
                    "previous_artifacts": compact_previous_artifacts(previous_artifacts),
                },
                lambda: execute(
                    runtime_context=runtime_context,
                    executable_steps=executable_steps,
                    execution_plan=execution_plan,
                    repair_feedback=repair_feedback,
                    previous_artifacts=previous_artifacts,
                ),
            )
        except Exception as exc:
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

        progress.stage("small loop 校验产物完整性")
        try:
            judge_report = checkpoint.run(
                f"11_judge_attempt_{attempt}",
                {
                    "runtime_context": runtime_context,
                    "artifact_result": artifact_prompt_view(artifact_result),
                },
                lambda: judge(runtime_context, artifact_result),
            )
        except Exception as exc:
            return checkpoint.fail(
                f"11_judge_attempt_{attempt}",
                _stage_failed_result("judge", exc, route_decision, coarse_plan, intent, runtime_context, attempt),
            )
        _emit_report(progress, "judge", judge_report)

        if _report_verdict(judge_report) == "passed":
            progress.stage("small loop 审查产物风险")
            try:
                critic_report = checkpoint.run(
                    f"12_critic_attempt_{attempt}",
                    {
                        "runtime_context": runtime_context,
                        "artifact_result": artifact_prompt_view(artifact_result),
                    },
                    lambda: critic(runtime_context, artifact_result),
                )
            except Exception as exc:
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

        last_result = {
            "workload_size": workload_size,
            "loop": "small",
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

        if _report_verdict(judge_report) == "passed" and _report_verdict(critic_report) == "passed":
            last_result["status"] = "passed"
            progress.done("small loop 完成")
            return checkpoint.complete(last_result)

        next_feedback = _repair_feedback_from_reports(attempt, judge_report, critic_report)
        if (
            next_feedback
            and attempt < small_max_attempts
            and not _needs_user_input(next_feedback)
        ):
            progress.stage("small loop 进入 executor 修复轮")
            previous_artifacts.append(_artifact_summary_for_repair(artifact_result))
            repair_feedback = next_feedback
            continue

        params_to_ask = _collect_user_input_params([judge_report, critic_report])
        last_result["status"] = "failed"
        last_result["params_to_ask"] = params_to_ask
        return checkpoint.fail(f"small_attempt_{attempt}_final_quality_gate", last_result)

    last_result["status"] = "failed"
    last_result["reason"] = f"reached small max_attempts={small_max_attempts}"
    return checkpoint.fail("small_max_attempts", last_result)
