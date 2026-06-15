from __future__ import annotations

import re
from typing import Any


SECRET_MARKERS = (
    "api_key",
    "apikey",
    "authorization",
    "bearer",
    "credential",
    "password",
    "passwd",
    "secret",
    "token",
)
REDACTED = "***REDACTED***"


def is_sensitive_name(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in SECRET_MARKERS)


def registry_sensitive_names(registry: dict[str, dict[str, Any]] | None) -> set[str]:
    names: set[str] = set()
    if not isinstance(registry, dict):
        return names
    for param_id, spec in registry.items():
        if not isinstance(spec, dict):
            continue
        if spec.get("sensitive"):
            names.add(str(param_id))
            short_name = spec.get("short_name")
            if short_name:
                names.add(str(short_name))
            for alias in spec.get("aliases", []) or []:
                names.add(str(alias))
    return names


def sanitize_for_log(value: Any, sensitive_names: set[str] | None = None) -> Any:
    sensitive_names = sensitive_names or set()
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        local_sensitive_names = set(sensitive_names)
        registry = value.get("registry")
        if isinstance(registry, dict):
            local_sensitive_names |= registry_sensitive_names(registry)
        for key, nested in value.items():
            key_text = str(key)
            if key_text in local_sensitive_names or is_sensitive_name(key_text):
                redacted[key] = REDACTED
            else:
                redacted[key] = sanitize_for_log(nested, local_sensitive_names)
        return redacted
    if isinstance(value, list):
        return [sanitize_for_log(item, sensitive_names) for item in value]
    if isinstance(value, str):
        return safe_error_message(value)
    return value


def safe_error_message(error: BaseException | str) -> str:
    text = str(error)
    patterns = (
        r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+",
        r"(?i)(key=)[^&\s]+",
        r"(?i)((?:api[_-]?key|token|password|passwd|secret)\s*[:=]\s*)[^\s,;]+",
    )
    for pattern in patterns:
        text = re.sub(pattern, lambda match: match.group(1) + REDACTED, text)
    return text
