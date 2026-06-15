from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from core.security import safe_error_message, sanitize_for_log


DEFAULT_PROVIDER = "deepseek"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-v4-pro"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL = "gemini-3.1-pro-preview"
DEFAULT_RETRY_DELAY_SECONDS = 15
DEFAULT_STREAM_ENABLED = "1"
LAST_RAW_OUTPUT_PATH = ""


class LLMError(RuntimeError):
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _log_enabled() -> bool:
    return _env("LLM_LOG", "1").lower() not in {"0", "false", "off", "disabled"}


def _log(message: str) -> None:
    if _log_enabled():
        print(message, file=sys.stderr, flush=True)


def _purpose_from_prompt(prompt: str) -> str:
    if "请规划完成这个任务需要收集哪些参数" in prompt:
        return "intent_planner"
    if "DevOps Agent 的执行规划器" in prompt:
        return "step_planner"
    if "你是 context agent" in prompt:
        return "context_agent"
    if "你是一个 DevOps executor" in prompt:
        return "executor"
    if "请根据用户需求" in prompt and "生成代码产物" in prompt:
        return "code_generation"
    if "DevOps Agent 的 judge" in prompt:
        return "judge"
    if "代码和运维产物审查员" in prompt:
        return "critic"
    return "unknown"


def _safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)[:80]


def _raw_log_dir() -> Path:
    return Path(_env("LLM_RAW_LOG_DIR", "runtime/llm_raw"))


def _raw_output_enabled() -> bool:
    return _env("LLM_SAVE_RAW_OUTPUT", "0").lower() not in {"0", "false", "off", "disabled"}


def _save_raw_output(purpose: str, provider: str, model: str, content: str) -> str:
    global LAST_RAW_OUTPUT_PATH
    if not _raw_output_enabled():
        LAST_RAW_OUTPUT_PATH = ""
        return ""
    target_dir = _raw_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = target_dir / f"{stamp}-{_safe_name(purpose)}-{_safe_name(provider)}-{_safe_name(model)}.txt"
    path.write_text(str(sanitize_for_log(content)), encoding="utf-8")
    LAST_RAW_OUTPUT_PATH = str(path)
    return LAST_RAW_OUTPUT_PATH


def last_raw_output_path() -> str:
    return LAST_RAW_OUTPUT_PATH


def _clear_raw_output_path() -> None:
    global LAST_RAW_OUTPUT_PATH
    LAST_RAW_OUTPUT_PATH = ""


def _is_retryable_error(error: Exception) -> bool:
    if isinstance(error, (TimeoutError, ConnectionError, OSError)):
        return True
    message = str(error).lower()
    non_retryable_markers = (
        "api_key",
        "unsupported llm_provider",
        "http 400",
        "http 401",
        "http 403",
        "http 404",
        "not found",
    )
    if any(marker in message for marker in non_retryable_markers):
        return False
    retryable_markers = (
        "connection failed",
        "unexpected_eof",
        "eof occurred",
        "timed out",
        "timeout",
        "connection reset",
        "temporarily unavailable",
    )
    return any(marker in message for marker in retryable_markers)


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> dict[str, Any]:
    request = urllib.request.Request(
        url=url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise LLMError(f"LLM HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"LLM connection failed: {exc.reason}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError("LLM response is not valid JSON") from exc
    if not isinstance(data, dict):
        raise LLMError("LLM response is not a JSON object")
    return data


def _stream_enabled() -> bool:
    return _env("LLM_STREAM", DEFAULT_STREAM_ENABLED).lower() not in {"0", "false", "off", "disabled"}


def _echo_stream_enabled() -> bool:
    return _stream_enabled() and _log_enabled() and _env("LLM_ECHO_STREAM", "1").lower() not in {"0", "false", "off", "disabled"}


def _echo_stream_chunk(chunk: str) -> None:
    if not chunk or not _echo_stream_enabled():
        return
    print(chunk, file=sys.stderr, end="", flush=True)


def _post_sse_events(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: int,
    on_event: Any | None = None,
) -> list[dict[str, Any]]:
    request = urllib.request.Request(
        url=url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    events: list[dict[str, Any]] = []
    start = time.monotonic()
    first_event_elapsed: float | None = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except json.JSONDecodeError as exc:
                    raise LLMError("LLM stream event is not valid JSON") from exc
                if isinstance(event, dict):
                    if first_event_elapsed is None:
                        first_event_elapsed = time.monotonic() - start
                        _log(f"  stream首包耗时：{first_event_elapsed:.2f}s")
                    events.append(event)
                    if on_event is not None:
                        on_event(event)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise LLMError(f"LLM HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"LLM connection failed: {exc.reason}") from exc
    if not events:
        raise LLMError("LLM stream response is empty")
    _log(f"  stream事件数：{len(events)}，总读取耗时：{time.monotonic() - start:.2f}s")
    return events


def _deepseek_event_text(event: dict[str, Any]) -> str:
    parts: list[str] = []
    choices = event.get("choices")
    if not isinstance(choices, list):
        return ""
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if isinstance(delta, dict) and isinstance(delta.get("content"), str):
            parts.append(delta["content"])
        message = choice.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            parts.append(message["content"])
    return "".join(parts)


def _deepseek_stream_chat(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> str:
    stream_payload = dict(payload)
    stream_payload["stream"] = True
    parts: list[str] = []

    def on_event(event: dict[str, Any]) -> None:
        chunk = _deepseek_event_text(event)
        if chunk:
            parts.append(chunk)
            _echo_stream_chunk(chunk)

    _post_sse_events(url, stream_payload, headers, timeout, on_event=on_event)
    text = "".join(parts).strip()
    if _echo_stream_enabled() and parts:
        print("", file=sys.stderr, flush=True)
    if not text:
        raise LLMError("DeepSeek stream content is empty")
    return text


def _gemini_event_text(event: dict[str, Any]) -> str:
    parts: list[str] = []
    candidates = event.get("candidates")
    if not isinstance(candidates, list):
        return ""
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content")
        content_parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(content_parts, list):
            continue
        for part in content_parts:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
    return "".join(parts)


def _gemini_stream_chat(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> str:
    parts: list[str] = []

    def on_event(event: dict[str, Any]) -> None:
        chunk = _gemini_event_text(event)
        if chunk:
            parts.append(chunk)
            _echo_stream_chunk(chunk)

    _post_sse_events(url, payload, headers, timeout, on_event=on_event)
    text = "".join(parts).strip()
    if _echo_stream_enabled() and parts:
        print("", file=sys.stderr, flush=True)
    if not text:
        raise LLMError("Gemini stream content is empty")
    return text


def _deepseek_chat(prompt: str) -> str:
    api_key = _env("DEEPSEEK_API_KEY")
    if not api_key:
        raise LLMError("DEEPSEEK_API_KEY is not set")

    base_url = _env("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL).rstrip("/")
    model = _env("DEEPSEEK_MODEL", DEFAULT_DEEPSEEK_MODEL)
    timeout = int(_env("LLM_TIMEOUT_SECONDS", "120"))
    payload = {
        "model": model,
        "messages": [
            {"role": "user", "content": prompt},
        ],
        "stream": False,
    }
    if _env("DEEPSEEK_THINKING", "enabled").lower() not in {"0", "false", "off", "disabled"}:
        payload["thinking"] = {"type": "enabled"}
        payload["reasoning_effort"] = _env("DEEPSEEK_REASONING_EFFORT", "high")

    url = f"{base_url}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    if _stream_enabled():
        return _deepseek_stream_chat(url, payload, headers, timeout)

    data = _post_json(
        url=url,
        payload=payload,
        headers=headers,
        timeout=timeout,
    )
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMError("DeepSeek response has no choices")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise LLMError("DeepSeek response has no message")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise LLMError("DeepSeek response content is empty")
    return content


def _gemini_chat(prompt: str) -> str:
    api_key = _env("GEMINI_API_KEY")
    if not api_key:
        raise LLMError("GEMINI_API_KEY is not set")
    model = _env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    base_url = _env("GEMINI_BASE_URL", DEFAULT_GEMINI_BASE_URL).rstrip("/")
    timeout = int(_env("LLM_TIMEOUT_SECONDS", "120"))
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": prompt},
                ],
            }
        ],
    }
    headers = {
        "Content-Type": "application/json",
    }
    if _stream_enabled():
        return _gemini_stream_chat(
            url=f"{base_url}/models/{urllib.parse.quote(model, safe='')}:streamGenerateContent?key={urllib.parse.quote(api_key, safe='')}&alt=sse",
            payload=payload,
            headers=headers,
            timeout=timeout,
        )

    data = _post_json(
        url=f"{base_url}/models/{urllib.parse.quote(model, safe='')}:generateContent?key={urllib.parse.quote(api_key, safe='')}",
        payload=payload,
        headers=headers,
        timeout=timeout,
    )

    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise LLMError("Gemini response has no candidates")
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        raise LLMError("Gemini response has no content parts")
    text_parts = [
        part.get("text")
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ]
    text = "".join(text_parts).strip()
    if not text:
        raise LLMError("Gemini response content is empty")
    return text


def chat(prompt: str) -> str:
    provider = _env("LLM_PROVIDER", DEFAULT_PROVIDER).lower()
    purpose = _purpose_from_prompt(prompt)
    model = _env("DEEPSEEK_MODEL", DEFAULT_DEEPSEEK_MODEL) if provider == "deepseek" else _env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    retries = int(_env("LLM_RETRIES", "2"))
    retry_delay_seconds = int(_env("LLM_RETRY_DELAY_SECONDS", str(DEFAULT_RETRY_DELAY_SECONDS)))
    start = time.monotonic()
    _log(
        f"  start: LLM call purpose={purpose}, provider={provider}, model={model}, "
        f"stream={_stream_enabled()}, prompt_chars={len(prompt)}"
    )
    if _echo_stream_enabled():
        _log("  LLM stream output begin:")
    _clear_raw_output_path()
    for attempt in range(1, retries + 2):
        try:
            if provider == "deepseek":
                result = _deepseek_chat(prompt)
            elif provider == "gemini":
                result = _gemini_chat(prompt)
            else:
                raise LLMError(f"unsupported LLM_PROVIDER: {provider}")
            break
        except Exception as exc:
            elapsed = time.monotonic() - start
            if attempt <= retries and _is_retryable_error(exc):
                _log(
                    f"  note: LLM call failed purpose={purpose}, attempt={attempt}/{retries + 1}, "
                    f"elapsed={elapsed:.2f}s, retry_after={retry_delay_seconds}s, "
                    f"error={type(exc).__name__}: {safe_error_message(exc)}"
                )
                time.sleep(retry_delay_seconds)
                continue
            _log(
                f"  note: LLM call failed purpose={purpose}, elapsed={elapsed:.2f}s, "
                f"error={type(exc).__name__}: {safe_error_message(exc)}"
            )
            raise
    elapsed = time.monotonic() - start
    raw_path = _save_raw_output(purpose, provider, model, result)
    if _echo_stream_enabled():
        _log("  LLM stream output end")
    _log(f"  done: LLM call purpose={purpose}, elapsed={elapsed:.2f}s")
    if raw_path:
        _log(f"  LLM raw output: {raw_path}")
    return result
