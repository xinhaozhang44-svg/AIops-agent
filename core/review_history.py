from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from core.io_utils import read_json, write_json
from core.security import sanitize_for_log


HISTORY_DIR = Path("runtime/review_history")
MAX_PROMPT_HISTORY = 8
MAX_SUMMARY_CHARS = 24


def _short(value: Any, limit: int = MAX_SUMMARY_CHARS) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "..."


def _safe_route(route: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in str(route or "default"))
    return safe[:80] or "default"


def history_path(route: str) -> Path:
    return HISTORY_DIR / f"{_safe_route(route)}.json"


def _issue_entry(
    *,
    route: str,
    attempt: int,
    source: str,
    issue: dict[str, Any],
) -> dict[str, Any]:
    return {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "route": route,
        "attempt": attempt,
        "source": source,
        "type": issue.get("type", "issue"),
        "severity": issue.get("severity", ""),
        "file": issue.get("file") or issue.get("artifact_path") or None,
        "batch_id": issue.get("batch_id") or None,
        "param": issue.get("param") or None,
        "expected": _short(issue.get("expected")),
        "actual": _short(issue.get("actual")),
        "summary": _short(issue.get("reason") or issue.get("suggestion")),
        "need_user_input": bool(issue.get("need_user_input", False)),
    }


def load_review_history(route: str, limit: int = MAX_PROMPT_HISTORY) -> list[str]:
    data = read_json(history_path(route), default={"issues": []})
    issues = data.get("issues", []) if isinstance(data, dict) else []
    if not isinstance(issues, list):
        return []
    compact: list[str] = []
    for item in issues[-limit:]:
        if not isinstance(item, dict):
            continue
        source = _short(item.get("source"), 8)
        severity = _short(item.get("severity"), 6)
        file_name = _short(item.get("file"), 20)
        param = _short(item.get("param"), 20)
        summary = _short(item.get("summary") or item.get("reason") or item.get("suggestion"), 24)
        compact.append(":".join(part for part in (source, severity, file_name, param, summary) if part))
    return compact


def append_review_errors(
    *,
    route: str,
    attempt: int,
    judge_report: dict[str, Any],
    critic_report: dict[str, Any],
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for source, report in (("judge", judge_report), ("critic", critic_report)):
        for issue in report.get("issues", []):
            if isinstance(issue, dict):
                entries.append(_issue_entry(route=route, attempt=attempt, source=source, issue=issue))
    if not entries:
        return []

    path = history_path(route)
    data = read_json(path, default={"route": route, "issues": []})
    if not isinstance(data, dict):
        data = {"route": route, "issues": []}
    issues = data.get("issues", [])
    if not isinstance(issues, list):
        issues = []
    issues.extend(entries)
    data["route"] = route
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    data["issues"] = sanitize_for_log(issues)
    write_json(path, data)
    return entries
