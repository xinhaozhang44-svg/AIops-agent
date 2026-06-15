from __future__ import annotations

import json
import re
from typing import Any

from core.prompt_compactor import preview_text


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
        raise ValueError("context agent response is not a JSON object")
    return data


def _short(value: Any, limit: int = 240) -> str:
    return preview_text(str(value), limit)


def _short_list(value: Any, *, item_limit: int, text_limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = _short(item, text_limit).strip()
        if text:
            result.append(text)
        if len(result) >= item_limit:
            break
    return result


def _normalize_memory(value: Any) -> list[dict[str, Any]]:
    items = value if isinstance(value, list) else []
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        file_name = str(item.get("file") or item.get("path") or "").strip()
        if not file_name:
            continue
        result.append({
            "file": file_name,
            "facts": _short_list(item.get("facts", []), item_limit=5, text_limit=180),
        })
        if len(result) >= 12:
            break
    return result


def _normalize_contracts(value: Any) -> list[dict[str, Any]]:
    items = value if isinstance(value, list) else []
    result: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        contract_id = str(item.get("id") or f"contract-{index}").strip()
        rule = str(item.get("rule") or item.get("description") or "").strip()
        if not rule:
            continue
        files = item.get("files", [])
        result.append({
            "id": _short(contract_id, 80),
            "rule": _short(rule, 220),
            "files": _short_list(files, item_limit=6, text_limit=120),
        })
        if len(result) >= 12:
            break
    return result


def _normalize_executor_context(value: Any) -> dict[str, Any]:
    context = value if isinstance(value, dict) else {}
    return {
        "progress": _short(context.get("progress", ""), 220),
        "must_keep": _short_list(context.get("must_keep", []), item_limit=8, text_limit=180),
        "related_files": _short_list(context.get("related_files", []), item_limit=8, text_limit=160),
        "warnings": _short_list(context.get("warnings", []), item_limit=5, text_limit=180),
    }


def _normalize_state(data: dict[str, Any], fallback_state: dict[str, Any]) -> dict[str, Any]:
    progress = data.get("progress") if isinstance(data.get("progress"), dict) else fallback_state.get("progress", {})
    if not isinstance(progress, dict):
        progress = {}
    state = {
        "progress": {
            "current": _short(progress.get("current", ""), 120),
            "completed_batches": _short_list(progress.get("completed_batches", []), item_limit=20, text_limit=80),
            "pending_batches": _short_list(progress.get("pending_batches", []), item_limit=20, text_limit=80),
        },
        "memory": _normalize_memory(data.get("memory", fallback_state.get("memory", []))),
        "contracts": _normalize_contracts(data.get("contracts", fallback_state.get("contracts", []))),
        "executor_context": _normalize_executor_context(data.get("executor_context", {})),
    }
    return state


def _artifact_previews(generated_files: dict[str, str], paths: list[str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for path in paths:
        content = generated_files.get(path)
        if not isinstance(content, str):
            continue
        result[path] = {
            "chars": len(content),
            "preview": preview_text(content, 600),
        }
    return result


def update_context(
    *,
    user_request: str,
    planner_output: dict[str, Any],
    batches: list[dict[str, Any]],
    current_batch: dict[str, Any] | None,
    artifact_specs: list[dict[str, Any]],
    generated_files: dict[str, str],
    state: dict[str, Any] | None = None,
    last_batch_result: dict[str, Any] | None = None,
    feedback: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from llm import chat

    state = state or {}
    current_batch = current_batch or {}
    current_paths = [
        str(path)
        for path in current_batch.get("artifact_paths", [])
        if str(path).strip()
    ] if isinstance(current_batch.get("artifact_paths", []), list) else []
    relevant_paths = sorted(set(current_paths + [
        str(dep)
        for spec in artifact_specs
        if spec.get("path") in current_paths
        for dep in spec.get("depends_on", [])
        if str(dep).strip()
    ]))
    prompt = f"""你是 context agent。你不生成文件，只维护短记忆、跨文件契约、下一轮 executor 上下文。

要求：
1. 输出必须很短，避免浪费 token
2. memory 只记录已经生成文件的关键事实，不要粘贴文件全文
3. contracts 只记录跨文件必须一致的约定
4. executor_context 是给下一轮 executor 看的短提示，只写当前 batch 相关信息
5. 不要规划 README；当前版本不生成 README
6. 只返回 JSON

用户需求：
{user_request}

planner 摘要(JSON)：
{json.dumps({
    "steps": planner_output.get("steps", [])[:12],
    "artifacts": planner_output.get("artifacts", [])[:20],
    "batches": batches,
}, ensure_ascii=False, indent=2)}

当前 context state(JSON)：
{json.dumps(state, ensure_ascii=False, indent=2)}

当前/下一 batch(JSON)：
{json.dumps(current_batch, ensure_ascii=False, indent=2)}

相关产物预览(JSON)：
{json.dumps(_artifact_previews(generated_files, relevant_paths), ensure_ascii=False, indent=2)}

上一轮 executor 结果(JSON)：
{json.dumps(last_batch_result or {}, ensure_ascii=False, indent=2)}

反馈(JSON)：
{json.dumps(feedback or [], ensure_ascii=False, indent=2)}

返回格式：
{{
  "progress": {{
    "current": "当前进度一句话",
    "completed_batches": ["batch id"],
    "pending_batches": ["batch id"]
  }},
  "memory": [
    {{"file": "path", "facts": ["每条不超过一句话"]}}
  ],
  "contracts": [
    {{"id": "短 id", "rule": "跨文件约定一句话", "files": ["path"]}}
  ],
  "executor_context": {{
    "progress": "给 executor 的进度一句话",
    "must_keep": ["必须保持的一致性"],
    "related_files": ["相关文件及关系"],
    "warnings": ["容易出错点"]
  }}
}}
"""
    data = _load_json_object(chat(prompt))
    return _normalize_state(data, state)
