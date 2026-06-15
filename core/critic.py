from __future__ import annotations

import json
import re
from typing import Any

from core.io_utils import read_json, write_json
from core.prompt_compactor import artifact_prompt_view


VALID_VERDICTS = {"passed", "failed"}
MAX_FILE_PREVIEW_CHARS = 1200
EXPLICIT_PARAM_RE = re.compile(r"(?P<key>[A-Za-z][A-Za-z0-9_.]*)\s*(?:=|:)")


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
        raise ValueError("critic response is not a JSON object")
    return data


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
            "type": str(item.get("type", "critic_issue")),
            "severity": str(item.get("severity", "medium")),
            "file": item.get("file") or item.get("artifact_path") or None,
            "expected": item.get("expected"),
            "actual": item.get("actual"),
            "reason": str(item.get("reason", "")),
            "suggestion": str(item.get("suggestion", "")),
            "need_user_input": bool(item.get("need_user_input", False)),
            "param": item.get("param") or None,
        })
    return issues


def _llm_critic(runtime_context: dict[str, Any], artifact_result: dict[str, Any]) -> dict[str, Any]:
    from llm import chat

    critic_input = {
        "route": runtime_context.get("route", ""),
        "params": _review_params(runtime_context),
        "required_params": runtime_context.get("required_params", []),
        "review_history": runtime_context.get("review_history", []),
        "artifact": _artifact_for_prompt(artifact_result),
    }
    prompt = f"""你是一个严谨的 DevOps 代码和运维产物审查员。

请审查 executor 的最终产物是否存在明显逻辑错误、遗漏步骤、风险操作或不可执行问题。

你必须给出总体判决 verdict，只能是 passed 或 failed。
如果产物无法达成用户目标、明显无效、关键文件缺失、存在高风险操作，verdict 必须为 failed。
如果产物可以作为可审核的 dry-run 或预览产物满足用户目标，verdict 才能为 passed。

只报告确定的问题，不要吹毛求疵。不要因为没有真实执行而报错；本项目默认生成 dry-run 或待用户审核的产物。
如果只是改进建议或预览产物的执行化建议，severity 使用 low。
只有会导致危险变更、明显生成错误、或用户目标完全无法达成的问题，才使用 high。
产物中的 PROMPT_PREVIEW_TRUNCATED 只表示提示词预览被截断，不等于真实文件被截断；判断文件是否缺少结尾时必须结合 generated_file_meta 和预览尾部。

审查输入(JSON)：
{json.dumps(critic_input, ensure_ascii=False, indent=2)}

审查要求：
1. 必须扫描 artifact.generated_file_previews 中所有文件，以及 artifact_manifest/generated_file_meta/param_bindings。
2. 一次性返回所有确定问题，不要只返回第一个问题；最多返回 10 个最高风险问题。
3. 对跨文件不一致必须报出具体 file。例如 Jenkinsfile 使用 kubectl apply 但 deployment.yaml 仍有未渲染变量。
4. params 是事实源，但不是待办清单；不要因为某个参数未被使用就 failed，除非用户明确要求使用该参数，或不使用会导致产物不可执行。
5. review_history 只是历史提醒，不是新的需求来源；如果历史错误与当前 params/required_params/产物无关，必须忽略。
6. 如果历史错误在当前产物中仍然存在，必须继续报告；如果已修复，不要重复报告。
7. 每个 issue 尽量填写 file、expected、actual，方便 executor 精确修复。

返回 JSON，不要有任何其它内容：
{{
  "verdict": "passed/failed",
  "issues": [
    {{
      "type": "logic_error/risk/missing_step/invalid_artifact/other",
      "severity": "low/medium/high",
      "file": "相关文件路径或空",
      "expected": "期望内容或空",
      "actual": "实际内容或空",
      "reason": "问题原因",
      "suggestion": "建议如何修正",
      "need_user_input": false,
      "param": ""
    }}
  ]
}}
"""
    data = _load_json_object(chat(prompt))
    return {
        "verdict": _normalize_verdict(data.get("verdict")),
        "issues": _normalize_issues(data.get("issues", [])),
    }


def critic(runtime_context: dict[str, Any], artifact_result: dict[str, Any]) -> dict[str, Any]:
    artifact = artifact_result.get("artifact", {})
    issues: list[dict[str, Any]] = []
    verdict = "passed"

    if not artifact.get("steps"):
        issues.append({
            "type": "empty_steps",
            "severity": "high",
            "reason": "executor artifact has no planned steps",
            "suggestion": "ensure step_planner output is passed into executor",
            "need_user_input": False,
            "param": None,
        })
        verdict = "failed"

    if not issues:
        critic_result = _llm_critic(runtime_context, artifact_result)
        verdict = critic_result["verdict"]
        issues.extend(critic_result["issues"])

    verdict = _normalize_verdict(verdict)
    report = {
        "verdict": verdict,
        "status": verdict,
        "module": "critic",
        "issues": issues,
    }
    error_state = read_json("runtime/error_state.json", default={})
    error_state["critic"] = report
    write_json("runtime/error_state.json", error_state)
    return report
