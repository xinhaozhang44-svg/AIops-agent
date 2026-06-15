from __future__ import annotations

import json
import os
import re
from typing import Any

from core.io_utils import write_json
from core.prompt_compactor import artifact_prompt_view


PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
SHELL_DEFAULT_RE = re.compile(r"\$\{(?P<var>[A-Za-z_][A-Za-z0-9_]*)(?P<op>:-|-)[^}]*\}")
SHELL_VAR_RE = re.compile(r"\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|\$(?P<plain>[A-Za-z_][A-Za-z0-9_]*)")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
EXPLICIT_PARAM_RE = re.compile(r"(?P<key>[A-Za-z][A-Za-z0-9_.]*)\s*(?:=|:)")
DIAGNOSTIC_ONLY_FILES = {"README.md", "params.json"}
VALID_VERDICTS = {"passed", "failed"}
BLOCKING_LOCAL_ISSUES = {
    "missing_param",
    "generation_fallback",
    "diagnostic_only_artifact",
    "docker_registry_has_scheme",
    "jenkins_apply_gate_inverted",
    "jenkins_apply_missing_dual_gate",
    "invalid_generated_files",
    "manifest_embedded_namespace",
    "unknown_variable",
    "known_param_not_materialized",
}


def _stringify_artifact(artifact_result: dict[str, Any]) -> str:
    parts: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, dict):
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(artifact_result)
    return "\n".join(parts)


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
        raise ValueError("judge response is not a JSON object")
    return data


def _normalize_verdict(value: Any) -> str:
    verdict = str(value or "").strip().lower()
    return verdict if verdict in VALID_VERDICTS else "failed"


def _normalize_issues(raw_issues: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_issues, list):
        return []

    issues: list[dict[str, Any]] = []
    for item in raw_issues:
        if not isinstance(item, dict):
            continue
        issues.append({
            "type": str(item.get("type", "semantic_judge_issue")),
            "severity": str(item.get("severity", "medium")),
            "param": item.get("param") or None,
            "expected": item.get("expected"),
            "actual": item.get("actual"),
            "file": item.get("file") or None,
            "reason": str(item.get("reason", "")),
            "suggestion": str(item.get("suggestion", "")),
            "need_user_input": bool(item.get("need_user_input", False)),
        })
    return issues


def _has_real_mutating_deploy_command(content: str) -> bool:
    for line in content.splitlines():
        if "kubectl apply" in line and "--dry-run" not in line:
            return True
        if re.search(r"\bkubectl\s+set\s+image\b", line):
            return True
        if re.search(r"\bhelm\s+upgrade\b", line):
            return True
    return False


def _has_apply_changes_gate(content: str) -> bool:
    return bool(
        re.search(r"params\.APPLY_CHANGES", content)
        or re.search(r"\bAPPLY_CHANGES\b\s*(?:==|=)\s*['\"]?true['\"]?", content, flags=re.IGNORECASE)
        or re.search(r"['\"]?\$\{?APPLY_CHANGES\}?['\"]?\s*=\s*['\"]true['\"]", content, flags=re.IGNORECASE)
    )


def _has_jenkins_input(content: str) -> bool:
    return bool(re.search(r"\binput\s*(?:\(|message\b|['\"])", content))


def _has_inverted_apply_input_gate(content: str) -> bool:
    return bool(re.search(r"!\s*params\.APPLY_CHANGES[\s\S]{0,800}\binput\b", content))


def _artifact_for_prompt(artifact_result: dict[str, Any]) -> dict[str, Any]:
    view = artifact_prompt_view(
        artifact_result,
        file_preview_chars=3000,
        total_preview_chars=18000,
    )
    return {
        "kind": view.get("kind"),
        "generation_status": view.get("generation_status"),
        "written_files": view.get("written_files", []),
        "artifact_manifest": view.get("artifact_manifest", {}),
        "generated_file_meta": view.get("generated_file_meta", []),
        "generated_file_previews": view.get("generated_file_previews", {}),
        "param_bindings": view.get("param_bindings", []),
    }


def _review_params(runtime_context: dict[str, Any]) -> dict[str, Any]:
    params = runtime_context.get("params", {})
    if not isinstance(params, dict):
        return {}
    required = {str(name) for name in runtime_context.get("required_params", []) if str(name).strip()}
    user_request = str(runtime_context.get("user_request", ""))
    explicit = {match.group("key") for match in EXPLICIT_PARAM_RE.finditer(user_request)}
    keep = required | explicit
    if not keep:
        return dict(params)
    return {key: value for key, value in params.items() if key in keep}



SENSITIVE_MATERIALIZATION_MARKERS = (
    "password",
    "token",
    "private_key",
    "kubeconfig",
)
PREFIXES_FOR_ENV_ALIAS = (
    "k8s_",
    "app_",
    "harbor_",
    "gitlab_",
    "jenkins_",
    "docker_",
    "mysql_",
    "redis_",
    "nginx_",
    "tls_",
    "monitoring_",
    "linux_",
)
RUNTIME_CONTROL_PARAMS = {"apply_changes"}


def _param_env_aliases(param_name: str) -> set[str]:
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", str(param_name)).strip("_")
    candidates = {normalized}
    if "." in str(param_name):
        candidates.add(str(param_name).split(".")[-1])
    lowered = normalized.lower()
    for prefix in PREFIXES_FOR_ENV_ALIAS:
        if lowered.startswith(prefix):
            candidates.add(normalized[len(prefix):])
    return {candidate.upper() for candidate in candidates if candidate}


def _should_check_materialized_param(name: str, value: Any) -> bool:
    if value in (None, "", [], {}):
        return False
    lowered = str(name).lower()
    if lowered in RUNTIME_CONTROL_PARAMS:
        return False
    if any(marker in lowered for marker in SENSITIVE_MATERIALIZATION_MARKERS):
        return False
    if isinstance(value, (dict, list)):
        return False
    return len(str(value)) <= 500


def _has_literal_shell_assignment(content: str, var_name: str, value: Any) -> bool:
    literal = re.escape(str(value))
    pattern = rf"(?m)^\s*(?:export\s+)?{re.escape(var_name)}=(['\"]?){literal}\1\s*(?:#.*)?$"
    return bool(re.search(pattern, content))


def _has_shell_assignment(content: str, var_name: str) -> bool:
    pattern = rf"(?m)^\s*(?:export\s+)?{re.escape(var_name)}="
    return bool(re.search(pattern, content))


def _materialization_issues(params: dict[str, Any], generated_files: dict[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    checked: set[tuple[str, str, str]] = set()
    env_to_param: dict[str, tuple[str, Any]] = {}
    for name, value in params.items():
        if not _should_check_materialized_param(str(name), value):
            continue
        for alias in _param_env_aliases(str(name)):
            env_to_param.setdefault(alias, (str(name), value))

    for file_name, raw_content in generated_files.items():
        if not isinstance(raw_content, str):
            continue
        content = raw_content
        for placeholder in sorted(set(PLACEHOLDER_RE.findall(content))):
            if placeholder not in params or not _should_check_materialized_param(placeholder, params.get(placeholder)):
                continue
            key = (str(file_name), placeholder, "template_placeholder")
            if key in checked:
                continue
            checked.add(key)
            issues.append({
                "type": "known_param_not_materialized",
                "severity": "high",
                "param": placeholder,
                "expected": str(params.get(placeholder)),
                "actual": "{{ " + placeholder + " }}",
                "file": str(file_name),
                "reason": "artifact uses a template placeholder for a known runtime param instead of materializing the resolved value",
                "suggestion": "write the resolved value directly, or explain and require an actually unknown runtime variable without a default",
                "need_user_input": False,
            })
        for match in SHELL_DEFAULT_RE.finditer(content):
            var_name = match.group("var")
            mapped = env_to_param.get(var_name.upper())
            if not mapped:
                continue
            param_name, value = mapped
            key = (str(file_name), param_name, "shell_default")
            if key in checked:
                continue
            checked.add(key)
            issues.append({
                "type": "known_param_not_materialized",
                "severity": "high",
                "param": param_name,
                "expected": str(value),
                "actual": match.group(0),
                "file": str(file_name),
                "reason": "artifact turns a known runtime param into an environment-variable fallback",
                "suggestion": "materialize the resolved value directly; if the value is truly unknown, require the variable and fail when it is absent instead of using a fallback",
                "need_user_input": False,
            })
        for match in SHELL_VAR_RE.finditer(content):
            var_name = (match.group("braced") or match.group("plain") or "").upper()
            mapped = env_to_param.get(var_name)
            if not mapped:
                continue
            param_name, value = mapped
            if _has_literal_shell_assignment(content, var_name, value):
                continue
            if _has_shell_assignment(content, var_name):
                continue
            key = (str(file_name), param_name, "shell_variable")
            if key in checked:
                continue
            checked.add(key)
            issues.append({
                "type": "known_param_not_materialized",
                "severity": "medium",
                "param": param_name,
                "expected": str(value),
                "actual": match.group(0),
                "file": str(file_name),
                "reason": "artifact references an environment variable for a known runtime param without assigning the resolved value in the same file",
                "suggestion": "assign the resolved value explicitly or write it directly into the command/configuration",
                "need_user_input": False,
            })
    return issues


def _local_precheck(runtime_context: dict[str, Any], artifact_result: dict[str, Any]) -> list[dict[str, Any]]:
    params = runtime_context.get("params", {})
    artifact = artifact_result.get("artifact", {})
    issues: list[dict[str, Any]] = []

    for missing in runtime_context.get("missing_params", []):
        issues.append({
            "type": "missing_param",
            "param": missing,
            "reason": f"required param {missing} is missing",
            "need_user_input": True,
        })

    generated_files = artifact.get("generated_files", {})
    if not isinstance(generated_files, dict) or not generated_files:
        issues.append({
            "type": "invalid_generated_files",
            "param": None,
            "reason": "artifact has no generated_files object with at least one file",
            "need_user_input": False,
        })
    elif runtime_context.get("route") == "cicd" or str(runtime_context.get("domain_id", "")).startswith("cicd/"):
        for file_name, content in generated_files.items():
            if not isinstance(content, str):
                continue
            lowered_name = str(file_name).lower()
            if not lowered_name.endswith((".yaml", ".yml")):
                continue
            if not re.search(r"(?m)^\s*kind:\s*(Deployment|Service)\s*$", content):
                continue
            if re.search(r"(?m)^\s*namespace\s*:", content):
                issues.append({
                    "type": "manifest_embedded_namespace",
                    "param": "namespace",
                    "file": file_name,
                    "reason": "CICD Deployment/Service manifests must not set metadata.namespace; deploy commands should pass the converged namespace with kubectl -n.",
                    "need_user_input": False,
                })
            if re.search(r"(?m)^\s*image\s*:\s*https?://", content):
                issues.append({
                    "type": "docker_registry_has_scheme",
                    "param": "harbor_registry",
                    "file": file_name,
                    "reason": "Kubernetes image references must use harbor_registry without http:// or https://.",
                    "need_user_input": False,
                })
        for file_name, content in generated_files.items():
            if not isinstance(content, str):
                continue
            lowered_name = str(file_name).lower()
            if lowered_name.endswith("jenkinsfile") and _has_real_mutating_deploy_command(content):
                if _has_inverted_apply_input_gate(content):
                    issues.append({
                        "type": "jenkins_apply_gate_inverted",
                        "param": "APPLY_CHANGES",
                        "file": file_name,
                        "reason": "Jenkins input approval must not be guarded by !params.APPLY_CHANGES; APPLY_CHANGES=false should stop after dry-run.",
                        "need_user_input": False,
                    })
                if not _has_jenkins_input(content) or not _has_apply_changes_gate(content):
                    issues.append({
                        "type": "jenkins_apply_missing_dual_gate",
                        "param": "APPLY_CHANGES",
                        "file": file_name,
                        "reason": "Jenkins mutating deploy commands must require both params.APPLY_CHANGES == true and Jenkins input approval.",
                        "need_user_input": False,
                    })
            if lowered_name.endswith((".md", ".txt")):
                continue
            if re.search(r"\bdocker\s+(?:login|build|push|pull)\b[^\n]*https?://", content):
                issues.append({
                    "type": "docker_registry_has_scheme",
                    "param": "harbor_registry",
                    "file": file_name,
                    "reason": "Docker registry commands must use harbor_registry without http:// or https://.",
                    "need_user_input": False,
                })

    generation_status = artifact.get("generation_status")
    if generation_status == "fallback":
        issues.append({
            "type": "generation_fallback",
            "param": None,
            "reason": f"artifact generation failed and produced diagnostic fallback only: {artifact.get('generation_error', '')}",
            "need_user_input": False,
        })

    generated_names = {str(name) for name in generated_files} if isinstance(generated_files, dict) else set()
    if generation_status == "fallback" and generated_names and generated_names.issubset(DIAGNOSTIC_ONLY_FILES):
        issues.append({
            "type": "diagnostic_only_artifact",
            "param": None,
            "reason": "artifact contains only diagnostic files and no executable or deployable output",
            "need_user_input": False,
        })

    generated_for_unknowns = artifact.get("generated_files", {})
    text = _stringify_artifact({"generated_files": generated_for_unknowns})
    for name in sorted(set(PLACEHOLDER_RE.findall(text))):
        if not params.get(name):
            issues.append({
                "type": "unknown_variable",
                "param": name,
                "reason": f"artifact references {name}, but runtime context has no value",
                "need_user_input": True,
            })

    if isinstance(generated_for_unknowns, dict) and isinstance(params, dict):
        issues.extend(_materialization_issues(params, generated_for_unknowns))

    declared_values = [str(value) for value in params.values()]
    for ip in sorted(set(IP_RE.findall(text))):
        if not any(ip in value for value in declared_values):
            issues.append({
                "type": "hardcoded_ip",
                "value": ip,
                "reason": "artifact contains an IP that is not declared in runtime params",
                "need_user_input": False,
            })

    return issues


def _has_blocking_local_issue(issues: list[dict[str, Any]]) -> bool:
    return any(issue.get("type") in BLOCKING_LOCAL_ISSUES for issue in issues)


def _llm_credentials_available() -> bool:
    provider = os.getenv("LLM_PROVIDER", "deepseek").strip().lower()
    if provider == "gemini":
        return bool(os.getenv("GEMINI_API_KEY", "").strip())
    if provider == "deepseek":
        return bool(os.getenv("DEEPSEEK_API_KEY", "").strip())
    return bool(os.getenv("DEEPSEEK_API_KEY", "").strip() or os.getenv("GEMINI_API_KEY", "").strip())


def _should_run_llm_judge(artifact_result: dict[str, Any]) -> bool:
    mode = os.getenv("AIOPS_JUDGE_MODE", "auto").strip().lower()
    if mode in {"0", "false", "off", "disabled", "local"}:
        return False
    if mode in {"1", "true", "on", "enabled", "required", "llm"}:
        return True

    artifact = artifact_result.get("artifact", {})
    if artifact.get("generation_status") == "fallback":
        return False
    has_llm_evidence = bool(artifact.get("param_bindings") or artifact.get("compliance"))
    return has_llm_evidence and _llm_credentials_available()


def _llm_judge(
    runtime_context: dict[str, Any],
    artifact_result: dict[str, Any],
    local_issues: list[dict[str, Any]],
) -> dict[str, Any]:
    from llm import chat

    judge_input = {
        "route": runtime_context.get("route", ""),
        "params": _review_params(runtime_context),
        "required_params": runtime_context.get("required_params", []),
        "local_precheck_issues": local_issues,
        "review_history": runtime_context.get("review_history", []),
        "artifact": _artifact_for_prompt(artifact_result),
    }
    prompt = f"""你是一个 DevOps Agent 的 judge。你负责审计 executor 生成的产物是否忠实满足输入，而不是提出泛泛建议。

judge 输入(JSON)：
{json.dumps(judge_input, ensure_ascii=False, indent=2)}

审计原则：
1. params 是事实源，但不是待办清单；只有用户显式要求、required_params、或产物已经引用的参数才必须检查。
2. 检查 artifact.generated_file_previews、artifact_manifest、generated_file_meta、param_bindings。
3. 检查生成文件之间是否自相矛盾，例如 Jenkinsfile、脚本、Kubernetes manifest 使用了不同参数值或未渲染变量。
4. 不要因为某个参数未被使用就 failed，除非用户明确要求使用该参数，或不使用会导致产物不可执行。
5. review_history 只是历史提醒，不是新的需求来源；如果历史错误与当前 params/required_params/产物无关，必须忽略。
6. 如果历史错误在当前产物中仍存在，必须继续报告；如果已修复，不要重复报告。
7. 不要因为产物是 dry-run 或待用户审核就报错；只有与事实源冲突、关键遗漏、不可执行、危险越界、或明显不能达成目标时才 failed。
8. 一次性返回所有确定问题，不要只返回第一个问题；最多返回 10 个最高风险问题。
9. 每个 issue 尽量填写 file、expected、actual，方便 executor 精确修复。
10. 缺少用户输入才把 need_user_input 设为 true；executor 应自行修复的问题设为 false。
11. 已知 params 的非空值如果被写成模板变量、环境变量默认值或未实体化变量，应报告 known_param_not_materialized；这类问题由 executor 修复，不需要用户输入。

返回 JSON，不要有任何其它内容：
{{
  "verdict": "passed/failed",
  "issues": [
    {{
      "type": "param_value_mismatch/known_param_not_materialized/missing_requirement/inconsistent_artifact/unsafe_action/invalid_artifact/other",
      "severity": "low/medium/high",
      "param": "相关参数名或空",
      "expected": "事实源期望值或空",
      "actual": "产物中的实际值或空",
      "file": "相关文件路径或空",
      "reason": "为什么这是确定问题",
      "suggestion": "如何修复",
      "need_user_input": false
    }}
  ]
}}
"""
    data = _load_json_object(chat(prompt))
    return {
        "verdict": _normalize_verdict(data.get("verdict")),
        "issues": _normalize_issues(data.get("issues", [])),
    }


def judge(runtime_context: dict[str, Any], artifact_result: dict[str, Any]) -> dict[str, Any]:
    issues = _local_precheck(runtime_context, artifact_result)
    semantic_verdict = "skipped"

    if not _has_blocking_local_issue(issues) and _should_run_llm_judge(artifact_result):
        judge_result = _llm_judge(runtime_context, artifact_result, issues)
        semantic_verdict = judge_result["verdict"]
        semantic_issues = judge_result["issues"]
        if semantic_verdict == "failed" and not semantic_issues:
            semantic_issues = [{
                "type": "semantic_judge_failed",
                "severity": "high",
                "param": None,
                "expected": None,
                "actual": None,
                "file": None,
                "reason": "LLM judge returned failed without issue details",
                "suggestion": "rerun judge or regenerate artifact with explicit param_bindings and compliance evidence",
                "need_user_input": False,
            }]
        issues.extend(semantic_issues)

    status = "passed"
    if issues or semantic_verdict == "failed":
        status = "failed"

    report = {
        "status": status,
        "module": "judge",
        "semantic_verdict": semantic_verdict,
        "issues": issues,
    }
    write_json("runtime/error_state.json", {"judge": report})
    return report
