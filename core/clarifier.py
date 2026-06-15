from __future__ import annotations

import json
import re
from typing import Any

from core.terminal_input import read_line


PARAM_QUESTIONS = {
    "project_name": "项目名是什么？",
    "branch": "要使用哪个 Git 分支？",
    "build_method": "构建方式是什么？例如 maven、docker、fastapi。",
    "image_name": "镜像名是什么？",
    "image_tag": "镜像 tag 或版本号是什么？",
    "harbor_registry": "Harbor Docker registry host 是什么？例如 harbor.example.com:8443，不要包含 http:// 或 https://。",
    "namespace": "Kubernetes namespace 是什么？",
    "service_type": "Service 类型是什么？ClusterIP、NodePort 还是 LoadBalancer？",
    "container_port": "容器服务端口是多少？",
    "script_language": "脚本语言是什么？例如 bash 或 python。",
    "source_path": "源路径是什么？",
    "output_path": "输出或备份路径是什么？",
    "target_name": "要诊断的目标名称是什么？",
    "allowed_tools": "允许使用哪些工具？用逗号分隔，例如 kubectl,journalctl。",
}


USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
KEY_VALUE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_-]*)\s*[:=]\s*(.*?)\s*$")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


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
        raise ValueError("input is not a JSON object")
    return data


def _details_by_name(required_params: list[dict[str, Any]] | None) -> dict[str, dict[str, str]]:
    details: dict[str, dict[str, str]] = {}
    for item in required_params or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        details[name] = {
            "name": name,
            "description": str(item.get("description", "")).strip(),
            "missing_reason": str(item.get("missing_reason", "")).strip(),
            "example": str(item.get("example", "")).strip(),
        }
    return details


def build_questions_from_required(required_params: list[dict[str, Any]]) -> list[dict[str, str]]:
    questions: list[dict[str, str]] = []
    for item in _details_by_name(required_params).values():
        description = item["description"] or item["name"]
        missing_reason = item.get("missing_reason", "")
        example = item["example"]
        question = f"请提供 {item['name']}。\n说明：{description}"
        if missing_reason:
            question = f"{question}\n为什么需要：{missing_reason}"
        if example:
            question = f"{question}\n示例：{example}"
        questions.append({
            "param": item["name"],
            "question": question,
            "description": description,
            "missing_reason": missing_reason,
            "example": example,
        })
    return questions


def build_questions(
    missing_params: list[str],
    required_param_details: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    dynamic_questions = {
        item["param"]: item
        for item in build_questions_from_required(required_param_details or [])
    }
    return [
        {
            "param": name,
            "question": dynamic_questions.get(name, {}).get(
                "question",
                PARAM_QUESTIONS.get(name, f"请补充参数 {name} 的值。"),
            ),
            "description": dynamic_questions.get(name, {}).get("description", ""),
            "missing_reason": dynamic_questions.get(name, {}).get("missing_reason", ""),
            "example": dynamic_questions.get(name, {}).get("example", ""),
        }
        for name in missing_params
    ]


def _read_line(prompt: str) -> str:
    return read_line(prompt)


def _validate_or_allow(item: dict[str, str], value: str) -> dict[str, Any]:
    name = item["param"]
    lowered = name.lower()
    if lowered.endswith("_user") or lowered.endswith("_username") or lowered in {"user", "username"}:
        if value and not USERNAME_RE.match(value):
            return {"valid": False, "reason": "用户名只能包含字母、数字、下划线或中划线，并且必须以字母开头"}
    return {"valid": True, "reason": "local validation passed"}


def _coerce_value(param: str, value: str) -> Any:
    if param == "allowed_tools":
        return [part.strip() for part in value.split(",") if part.strip()]
    if param in {"container_port", "node_port"} and value.isdigit():
        return int(value)
    return value


def _parse_batch_answer(raw_value: str) -> dict[str, Any]:
    value = raw_value.strip()
    if not value:
        return {}
    try:
        parsed = _load_json_object(value)
        return {str(key).strip(): nested for key, nested in parsed.items() if str(key).strip() and nested not in (None, "")}
    except Exception:
        pass

    result: dict[str, Any] = {}
    chunks: list[str] = []
    for line in value.splitlines():
        chunks.extend(part for part in re.split(r"[;；]", line) if part.strip())
    for chunk in chunks:
        match = KEY_VALUE_RE.match(chunk)
        if not match:
            continue
        key, nested = match.groups()
        if nested.strip():
            result[key.strip()] = nested.strip()
    return result


def _looks_like_batch_answer(raw_value: str) -> bool:
    value = raw_value.strip()
    if not value:
        return False
    if value.startswith("{"):
        return True
    chunks: list[str] = []
    for line in value.splitlines():
        chunks.extend(part for part in re.split(r"[;；]", line) if part.strip())
    return any(KEY_VALUE_RE.match(chunk) for chunk in chunks)


def _parse_param_name_list(raw_value: str, allowed_params: set[str]) -> set[str]:
    value = raw_value.strip()
    if not value:
        return set()
    normalized = value
    for sep in ["，", "；", ";", "\n", "\t"]:
        normalized = normalized.replace(sep, ",")
    result: set[str] = set()
    for chunk in normalized.split(","):
        name = chunk.strip()
        if name in allowed_params:
            result.add(name)
    return result


def _coerce_batch_values(values: dict[str, Any], allowed_params: set[str]) -> dict[str, Any]:
    coerced: dict[str, Any] = {}
    for key, value in values.items():
        param = str(key).strip()
        if param not in allowed_params:
            continue
        coerced_value = _coerce_interpreted_value(param, value)
        if coerced_value not in (None, "", []):
            coerced[param] = coerced_value
    return coerced


def _coerce_interpreted_value(param: str, value: Any) -> Any:
    if isinstance(value, str):
        return _coerce_value(param, value)
    return value


def _fallback_validate(item: dict[str, str], value: str) -> dict[str, Any]:
    validation = _validate_or_allow(item, value)
    if validation["valid"]:
        return {
            "status": "accepted",
            "value": _coerce_value(item["param"], value),
            "drop_params": [],
            "set_params": {},
            "reason": "",
            "followup_question": "",
            "should_persist": True,
        }
    return {
        "status": "rejected",
        "value": None,
        "drop_params": [],
        "set_params": {},
        "reason": validation.get("reason") or "这个值看起来不合理",
        "followup_question": "",
        "should_persist": False,
    }


def _interpret_locally(
    item: dict[str, str],
    raw_value: str,
) -> dict[str, Any]:
    return _fallback_validate(item, raw_value)


def ask_missing_params_with_metadata(
    missing_params: list[str],
    required_param_details: list[dict[str, Any]] | None = None,
    user_request: str = "",
    current_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    answers: dict[str, Any] = {}
    persistable_params: set[str] = set()
    dropped_params: set[str] = set()
    questions = build_questions(missing_params, required_param_details)
    prefetched_values: dict[str, str] = {}
    if len(questions) > 1:
        print(f"需要补充 {len(questions)} 个参数。")
        print("可以直接输入第一个参数的值并回车逐项填写；也可以一次性用分号分隔 key=value。")
        for item in questions:
            print(f"- {item['param']}: {item['description'] or item['question'].splitlines()[0]}")
            if item.get("example"):
                print(f"  示例：{item['example']}")
        batch_raw = _read_line("请输入：").strip()
        if batch_raw:
            if _looks_like_batch_answer(batch_raw):
                batch_values = _coerce_batch_values(
                    _parse_batch_answer(batch_raw),
                    {item["param"] for item in questions},
                )
                if batch_values:
                    answers.update(batch_values)
                    persistable_params.update(batch_values)
                else:
                    prefetched_values[questions[0]["param"]] = batch_raw
            else:
                prefetched_values[questions[0]["param"]] = batch_raw

    for item in questions:
        if item["param"] in answers:
            continue
        if item["param"] in dropped_params:
            continue
        retries = 0
        question = item["question"]
        while retries <= 2:
            if item["param"] in prefetched_values:
                raw = prefetched_values.pop(item["param"])
            else:
                print(question.rstrip())
                raw = _read_line("请输入：")
            value = raw.strip()
            if not value:
                break

            interpretation = _interpret_locally(
                item=item,
                raw_value=value,
            )
            status = interpretation.get("status")
            if status == "accepted":
                answers[item["param"]] = _coerce_interpreted_value(
                    item["param"],
                    interpretation.get("value"),
                )
                if interpretation.get("should_persist"):
                    persistable_params.add(item["param"])
                break

            if status == "plan_revision":
                for name in interpretation.get("drop_params", []):
                    dropped_params.add(str(name))
                set_params = interpretation.get("set_params", {})
                if isinstance(set_params, dict):
                    answers.update(set_params)
                if not interpretation.get("drop_params"):
                    dropped_params.add(item["param"])
                reason = interpretation.get("reason")
                if reason:
                    print(f"已调整参数计划：{reason}")
                break

            retries += 1
            reason = interpretation.get("reason") or "这个值看起来不合理"
            followup_question = str(interpretation.get("followup_question") or "").strip()
            if followup_question:
                question = followup_question
            if retries <= 2:
                print(f"{reason}，请重新输入。")
            else:
                print(f"{reason}，已达到最大重试次数。")
    if persistable_params:
        print("以下参数默认会写回可复用配置：")
        for name in sorted(persistable_params):
            print(f"- {name}")
        raw_non_persist = _read_line("如有不写入 config、仅本次使用的参数，请输入参数名（逗号或分号分隔）；直接回车表示全部写回：").strip()
        runtime_only = _parse_param_name_list(raw_non_persist, persistable_params)
        persistable_params.difference_update(runtime_only)
    return {
        "answers": answers,
        "persistable_params": sorted(persistable_params),
        "dropped_params": sorted(dropped_params),
    }


def ask_project_id_for_writeback(current_project_id: str = "") -> str:
    current = current_project_id.strip()
    print("本次包含项目级参数写回。")
    if current:
        prompt = f"将写入 project_id={current}；直接回车确认，或输入新的 project_id："
    else:
        print("project_id 用于保存可复用项目配置，例如：xzs、payment-service、hanshuaishuai。")
        prompt = "请提供 project_id："

    for _attempt in range(3):
        value = _read_line(prompt).strip()
        if not value and current:
            return current
        if PROJECT_ID_RE.match(value):
            return value
        print("project_id 只能包含字母、数字、下划线、中划线或点，且不能以符号开头。")
        prompt = "请重新输入 project_id："
    return current


def ask_missing_params(
    missing_params: list[str],
    required_param_details: list[dict[str, Any]] | None = None,
    user_request: str = "",
    current_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = ask_missing_params_with_metadata(
        missing_params=missing_params,
        required_param_details=required_param_details,
        user_request=user_request,
        current_params=current_params,
    )
    return result["answers"]


def summarize_missing(
    missing_params: list[str],
    required_param_details: list[dict[str, Any]] | None = None,
) -> str:
    if not missing_params:
        return "没有缺失参数。"
    questions = build_questions(missing_params, required_param_details)
    lines = ["需要补充这些参数："]
    lines.extend(f"- {item['param']}: {item['question']}" for item in questions)
    return "\n".join(lines)
