from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from core.io_utils import resolve_path
from core.security import sanitize_for_log


def trace_event(stage: str, event: str, data: dict[str, Any] | None = None) -> None:
    path = resolve_path("runtime/domain_trace.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "stage": stage,
        "event": event,
        "data": sanitize_for_log(data or {}),
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
