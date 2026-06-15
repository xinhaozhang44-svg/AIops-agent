from __future__ import annotations

import unittest

from core.terminal_input import _handle_escape


class TerminalInputTest(unittest.TestCase):
    def test_left_and_right_arrows_move_cursor(self) -> None:
        buffer = list("abc")
        cursor = 3

        cursor = _handle_escape("\x1b[D", buffer, cursor)
        cursor = _handle_escape("\x1b[D", buffer, cursor)
        self.assertEqual(cursor, 1)

        cursor = _handle_escape("\x1b[C", buffer, cursor)
        self.assertEqual(cursor, 2)
        self.assertEqual("".join(buffer), "abc")

    def test_delete_removes_character_at_cursor(self) -> None:
        buffer = list("abc")
        cursor = 1

        cursor = _handle_escape("\x1b[3~", buffer, cursor)

        self.assertEqual(cursor, 1)
        self.assertEqual("".join(buffer), "ac")

    def test_home_and_end_move_cursor(self) -> None:
        buffer = list("abc")

        self.assertEqual(_handle_escape("\x1b[H", buffer, 2), 0)
        self.assertEqual(_handle_escape("\x1b[F", buffer, 1), 3)


if __name__ == "__main__":
    unittest.main()
