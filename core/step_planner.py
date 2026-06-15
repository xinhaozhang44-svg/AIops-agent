from __future__ import annotations

import json
import re
from typing import Any

from core.prompt_compactor import compact_domain_context


def _load_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise
        data = json.loads(cleaned[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("step planner response is not a JSON object")
    return data


def _normalize_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        str(item).strip()
        for item in value
        if str(item).strip()
    ]


def _normalize_dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [
        item
        for item in value
        if isinstance(item, dict)
    ]


def _normalize_artifact_specs(value: Any) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in _normalize_dict_list(value):
        path = str(item.get("path", "")).strip()
        if not path or path in seen:
            continue
        artifacts.append({
            "path": path,
            "type": str(item.get("type", "artifact")).strip() or "artifact",
            "purpose": str(item.get("purpose", "")).strip() or path,
            "depends_on": _normalize_string_list(item.get("depends_on", [])),
            "acceptance_refs": _normalize_string_list(item.get("acceptance_refs", [])),
            "param_refs": _normalize_string_list(item.get("param_refs", [])),
        })
        seen.add(path)
    return artifacts


def _normalize_batches(value: Any, artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    batches: list[dict[str, Any]] = []
    artifact_paths = {str(item.get("path")) for item in artifacts if item.get("path")}
    for index, item in enumerate(_normalize_dict_list(value), start=1):
        raw_paths = _normalize_string_list(item.get("artifact_paths", []))
        paths = [path for path in raw_paths if path in artifact_paths] or raw_paths
        if not paths:
            continue
        batches.append({
            "batch_id": str(item.get("batch_id") or f"batch-{index}"),
            "purpose": str(item.get("purpose", "")).strip() or "generate artifacts",
            "artifact_paths": paths,
            "depends_on_batches": _normalize_string_list(item.get("depends_on_batches", [])),
            "param_refs": _normalize_string_list(item.get("param_refs", [])),
        })
    if not batches and artifacts:
        for index, artifact in enumerate(artifacts, start=1):
            batches.append({
                "batch_id": f"batch-{index}",
                "purpose": str(artifact.get("purpose") or artifact.get("path")),
                "artifact_paths": [str(artifact["path"])],
                "depends_on_batches": [],
                "param_refs": artifact.get("param_refs", []),
            })
    return batches


def _cicd_prompt_contract(runtime_context: dict[str, Any]) -> dict[str, Any]:
    domain_context = runtime_context.get("domain_context", {})
    if not isinstance(domain_context, dict):
        return {}
    if runtime_context.get("route") != "cicd" and not str(runtime_context.get("domain_id", "")).startswith("cicd/"):
        return {}

    recipe_name = str(runtime_context.get("selected_artifact_recipe", ""))
    return compact_domain_context(domain_context, recipe_name)


def _llm_plan_executable_steps(
    user_request: str,
    route_decision: dict[str, Any],
    runtime_context: dict[str, Any],
    repair_feedback: list[dict[str, Any]],
) -> dict[str, Any]:
    from llm import chat

    params = runtime_context.get("params", {})
    requirement_directives = {
        "domain_id": runtime_context.get("domain_id", ""),
        "selected_capabilities": runtime_context.get("selected_capabilities", []),
        "selected_flow": runtime_context.get("selected_flow", []),
        "selected_artifact_recipe": runtime_context.get("selected_artifact_recipe", ""),
        "assumptions": runtime_context.get("assumptions", []),
    }
    review_history = runtime_context.get("review_history", [])
    domain_context = compact_domain_context(
        runtime_context.get("domain_context", {}),
        str(runtime_context.get("selected_artifact_recipe", "")),
    )
    cicd_contract = _cicd_prompt_contract(runtime_context)
    prompt = f"""你是一个 DevOps Agent 的执行规划器。参数已经收敛完成，你现在要把用户目标拆成 executor 可生成、judge 可审计的结构化执行计划。

用户需求：
{user_request}

路由决策(JSON)：
{json.dumps(route_decision, ensure_ascii=False, indent=2)}

运行上下文(JSON)：
{json.dumps({
    "route": runtime_context.get("route"),
    "operation": runtime_context.get("operation"),
    "execution_mode": runtime_context.get("execution_mode"),
    "params": params,
    "required_params": runtime_context.get("required_params", []),
    "requirement_directives": requirement_directives,
    "review_history": review_history,
    "cicd_contract": cicd_contract,
    "cicd_planning_rules": [
        "For CICD, translate selected_flow into concrete enterprise release steps instead of one generic deploy step.",
        "For Kubernetes release, keep deploy_dry_run, show_deploy_diff, manual_apply_gate, apply_deployment, verify_rollout, observability_check, and rollback_on_failure as separate steps when present in the selected recipe.",
        "Dry-run criteria must require non-mutating commands such as kubectl apply --dry-run=server and kubectl diff.",
        "Jenkins real apply criteria must require both APPLY_CHANGES=true and Jenkins input approval; dry-run must not execute mutating commands.",
        "For large CICD workloads, required_artifacts should follow the selected recipe files and prefer separate Dockerfile, k8s manifests, validation scripts, deploy scripts, and rollback script. Do not generate README in the current version.",
        "Executable release requirements must be proven by files or commands; README-only evidence is not enough for image tag validation, dry-run, apply, rollout verification, or rollback.",
    ],
}, ensure_ascii=False, indent=2)}

领域能力地图(JSON，可能为空)：
{json.dumps(domain_context, ensure_ascii=False, indent=2)}

上一轮修复反馈(JSON)：
{json.dumps(repair_feedback, ensure_ascii=False, indent=2)}

要求：
1. steps 必须按用户目标语义拆解，不能只写"生成脚本草稿"这种泛化步骤
2. steps 必须具体可执行，覆盖用户需求里的每个对象和约束
3. acceptance_criteria 是 judge 的验收标准，必须具体、可检查，覆盖用户需求里的每个对象和约束
4. required_artifacts 必须列出 executor 应输出的文件或资源类型
5. risk_controls 必须列出安全控制，例如 dry-run、凭据处理、禁止真实变更、版本锁定、依赖检查
6. 如果用户需求包含"全方位/企业级/生产级"，必须把这些词拆成具体能力清单，不允许用空泛形容词代替
7. params 是事实源，计划中的版本、路径、命名、部署模式等必须和 params 一致
8. 如果 repair_feedback 非空，计划必须包含针对反馈的修复步骤和验收标准
9. 如果 requirement_directives.selected_flow/selected_capabilities 非空，steps 和 acceptance_criteria 必须覆盖这些被选中的流程和能力；不要重新选择另一套流程
10. 只返回 JSON，不要有任何其它内容
11. artifacts 必须列出 executor 要生成的最终真实文件；不要只写概念性资源
12. batches 必须把 artifacts 分批交给 executor；每个 artifact_path 必须来自 artifacts.path
13. param_refs 只列本 artifact/batch 需要的参数名，executor 会拿到这些参数的真实值
14. param_refs 必须优先使用运行上下文 params 中已有的参数名，或 domain/registry 已声明参数的 short_name/稳定 snake_case 名；不要为已有语义自由发明同义参数
15. 如果用户需求确实需要一个 domain/registry/params 都没有覆盖的新参数，才允许新增稳定 snake_case param_ref，让后续参数收敛模块统一收集
16. 当前版本不要生成 README.md，也不要把 README.md 放进 artifacts 或 batches
15. 如果领域能力地图 selected_recipe.template_mode=fill_domain_templates，artifacts 必须优先使用 selected_recipe.template_files/files 中的文件，不要发明新的 CI/CD 架构；batches 只负责按依赖顺序拆分这些模板文件

返回格式：
{{
  "steps": ["可执行步骤"],
  "acceptance_criteria": [
    {{
      "id": "短标识",
      "description": "具体验收标准",
      "severity": "low/medium/high",
      "evidence": "judge 应该在产物中查找什么证据"
    }}
  ],
  "required_artifacts": [
    {{
      "path": "建议文件路径或资源名",
      "purpose": "为什么需要这个产物"
    }}
  ],
  "risk_controls": [
    {{
      "control": "控制项",
      "reason": "为什么需要"
    }}
  ],
  "artifacts": [
    {{
      "path": "相对文件路径",
      "type": "jenkinsfile/dockerfile/yaml/script/markdown/other",
      "purpose": "该产物负责什么",
      "depends_on": ["依赖的产物路径"],
      "acceptance_refs": ["关联验收标准 id"],
      "param_refs": ["该产物需要的参数名"]
    }}
  ],
  "batches": [
    {{
      "batch_id": "batch-1",
      "purpose": "本批生成目标",
      "artifact_paths": ["本批生成的产物路径"],
      "depends_on_batches": ["前置 batch id"],
      "param_refs": ["本批需要的参数名"]
    }}
  ]
}}
"""
    data = _load_json_object(chat(prompt))
    steps = _normalize_string_list(data.get("steps"))
    if not steps:
        raise ValueError("LLM step planner returned no executable steps")

    artifacts = _normalize_artifact_specs(data.get("artifacts"))
    if not artifacts:
        artifacts = _normalize_artifact_specs(data.get("required_artifacts"))
    batches = _normalize_batches(data.get("batches"), artifacts)
    return {
        "steps": steps,
        "acceptance_criteria": _normalize_dict_list(data.get("acceptance_criteria")),
        "required_artifacts": _normalize_dict_list(data.get("required_artifacts")),
        "risk_controls": _normalize_dict_list(data.get("risk_controls")),
        "artifacts": artifacts,
        "batches": batches,
    }


def plan_executable_steps(
    user_request: str,
    route_decision: dict[str, Any],
    runtime_context: dict[str, Any],
    repair_feedback: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create executable steps after parameters have been resolved."""
    params = runtime_context.get("params", {})
    repair_feedback = repair_feedback or []
    llm_plan = _llm_plan_executable_steps(
        user_request,
        route_decision,
        runtime_context,
        repair_feedback,
    )

    return {
        "user_request": user_request,
        "route": route_decision["route"],
        "purpose": "executable_steps",
        "params_snapshot": sorted(params.keys()),
        "repair_feedback_count": len(repair_feedback),
        "domain_id": runtime_context.get("domain_id", ""),
        "selected_capabilities": runtime_context.get("selected_capabilities", []),
        "selected_flow": runtime_context.get("selected_flow", []),
        "selected_artifact_recipe": runtime_context.get("selected_artifact_recipe", ""),
        "steps": llm_plan["steps"],
        "acceptance_criteria": llm_plan["acceptance_criteria"],
        "required_artifacts": llm_plan["required_artifacts"],
        "risk_controls": llm_plan["risk_controls"],
        "artifacts": llm_plan["artifacts"],
        "batches": llm_plan["batches"],
    }
