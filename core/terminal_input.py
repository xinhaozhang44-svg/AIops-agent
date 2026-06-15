from __future__ import annotations

import codecs
import os
import select
import sys
import unicodedata

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - Windows fallback
    termios = None
    tty = None


def _display_width(char: str) -> int:
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1


def _text_width(text: str) -> int:
    return sum(_display_width(char) for char in text)


def _read_decoded_char(fd: int, decoder: codecs.IncrementalDecoder) -> str:
    while True:
        chunk = os.read(fd, 1)
        if not chunk:
            raise EOFError
        char = decoder.decode(chunk)
        if char:
            return char


def _read_escape_sequence(fd: int) -> str:
    sequence = b"\x1b"
    # Arrow keys arrive as ANSI sequences such as ESC [ D. Read exactly one
    # sequence so fast repeated arrows do not consume normal input or Enter.
    if not select.select([fd], [], [], 0.08)[0]:
        return sequence.decode("ascii", errors="ignore")
    sequence += os.read(fd, 1)
    if sequence[-1:] not in {b"[", b"O"}:
        return sequence.decode("ascii", errors="ignore")
    if not select.select([fd], [], [], 0.02)[0]:
        return sequence.decode("ascii", errors="ignore")
    sequence += os.read(fd, 1)
    if sequence[1:2] == b"[" and sequence[-1:].isdigit():
        while select.select([fd], [], [], 0.02)[0]:
            sequence += os.read(fd, 1)
            if sequence[-1:] in b"~ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz":
                break
    return sequence.decode("ascii", errors="ignore")


def _redraw_line(prompt: str, buffer: list[str], cursor: int) -> None:
    text = "".join(buffer)
    suffix = "".join(buffer[cursor:])
    sys.stdout.write("\r\x1b[2K")
    sys.stdout.write(prompt)
    sys.stdout.write(text)
    suffix_width = _text_width(suffix)
    if suffix_width:
        sys.stdout.write(f"\x1b[{suffix_width}D")
    sys.stdout.flush()


def _handle_escape(sequence: str, buffer: list[str], cursor: int) -> int:
    if sequence in {"\x1b[D", "\x1bOD"}:
        return max(0, cursor - 1)
    if sequence in {"\x1b[C", "\x1bOC"}:
        return min(len(buffer), cursor + 1)
    if sequence in {"\x1b[H", "\x1b[1~", "\x1bOH"}:
        return 0
    if sequence in {"\x1b[F", "\x1b[4~", "\x1bOF"}:
        return len(buffer)
    if sequence == "\x1b[3~" and cursor < len(buffer):
        del buffer[cursor]
    return cursor


def read_line(prompt: str) -> str:
    if not sys.stdin.isatty() or termios is None or tty is None:
        return input(prompt)

    try:
        fd = sys.stdin.fileno()
        original_attrs = termios.tcgetattr(fd)
    except Exception:
        return input(prompt)

    buffer: list[str] = []
    cursor = 0
    decoder = codecs.getincrementaldecoder(sys.stdin.encoding or "utf-8")()
    sys.stdout.write(prompt)
    sys.stdout.flush()
    try:
        tty.setraw(fd)
        while True:
            char = _read_decoded_char(fd, decoder)
            if char in {"\r", "\n"}:
                sys.stdout.write("\r\n")
                sys.stdout.flush()
                return "".join(buffer)
            if char == "\x03":
                sys.stdout.write("\r\n")
                sys.stdout.flush()
                raise KeyboardInterrupt
            if char == "\x04":
                if not buffer:
                    sys.stdout.write("\r\n")
                    sys.stdout.flush()
                    raise EOFError
                continue
            if char in {"\x7f", "\b"}:
                if cursor > 0:
                    cursor -= 1
                    del buffer[cursor]
                    _redraw_line(prompt, buffer, cursor)
                continue
            if char == "\x1b":
                old_cursor = cursor
                sequence = _read_escape_sequence(fd)
                cursor = _handle_escape(sequence, buffer, cursor)
                if cursor != old_cursor or sequence == "\x1b[3~":
                    _redraw_line(prompt, buffer, cursor)
                continue
            if unicodedata.category(char).startswith("C"):
                continue
            buffer.insert(cursor, char)
            cursor += 1
            _redraw_line(prompt, buffer, cursor)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, original_attrs)
