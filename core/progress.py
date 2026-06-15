from __future__ import annotations

import sys
import time
from contextlib import contextmanager
from typing import Any, Iterator, TextIO


SECRET_MARKERS = ("token", "password", "secret", "passwd", "credential", "api_key")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, nested in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in SECRET_MARKERS):
                result[key] = "***"
            else:
                result[key] = _redact(nested)
        return result
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _format_value(value: Any, max_length: int = 160) -> str:
    value = _redact(value)
    if isinstance(value, (dict, list, tuple, set)):
        text = repr(value)
    else:
        text = str(value)
    text = " ".join(text.split())
    if len(text) > max_length:
        return text[: max_length - 3] + "..."
    return text


class ProgressReporter:
    def __init__(self, enabled: bool = True, stream: TextIO | None = None) -> None:
        self.enabled = enabled
        self.stream = stream or sys.stderr
        self._index = 0

    def stage(self, message: str, detail: str = "") -> None:
        if not self.enabled:
            return
        self._index += 1
        self._emit("")
        self._emit("────────────────────────────────────────")
        self._emit(f"阶段 {self._index:02d}｜{message}")
        self._emit("────────────────────────────────────────")
        if detail:
            self.info(detail)

    def info(self, message: str) -> None:
        if not self.enabled:
            return
        self._emit(f"  {message}")

    def kv(self, key: str, value: Any) -> None:
        if not self.enabled:
            return
        self.info(f"{key}：{_format_value(value)}")

    def items(self, title: str, values: list[Any] | tuple[Any, ...] | set[Any]) -> None:
        if not self.enabled:
            return
        self.info(f"{title}：")
        if not values:
            self.info("    - 无")
            return
        for value in values:
            self.info(f"    - {_format_value(value)}")

    def mapping(self, title: str, values: dict[str, Any]) -> None:
        if not self.enabled:
            return
        self.info(f"{title}：")
        if not values:
            self.info("    - 无")
            return
        for key in sorted(values):
            self.info(f"    - {key}：{_format_value(values[key])}")

    def warn(self, message: str) -> None:
        if not self.enabled:
            return
        self._emit(f"  注意：{message}")

    def done(self, message: str = "完成") -> None:
        if not self.enabled:
            return
        self._emit(f"  {message}")

    def _emit(self, message: str) -> None:
        print(message, file=self.stream, flush=True)

    @contextmanager
    def timed(self, label: str) -> Iterator[None]:
        start = time.monotonic()
        self.info(f"开始：{label}")
        try:
            yield
        except Exception as exc:
            elapsed = time.monotonic() - start
            self.warn(f"失败：{label}，耗时 {elapsed:.2f}s，错误 {type(exc).__name__}: {exc}")
            raise
        else:
            elapsed = time.monotonic() - start
            self.info(f"完成：{label}，耗时 {elapsed:.2f}s")
