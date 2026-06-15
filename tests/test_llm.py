from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import llm


class _Response:
    def __init__(self, payload: dict[str, object], lines: list[str] | None = None) -> None:
        self.payload = payload
        self.lines = lines or []
        self.status = 200

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __iter__(self):
        return iter(line.encode("utf-8") for line in self.lines)


class LLMProviderTest(unittest.TestCase):
    def test_deepseek_chat_uses_env_key_and_default_model(self) -> None:
        captured = {}

        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["timeout"] = timeout
            captured["headers"] = dict(request.header_items())
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return _Response({
                "choices": [
                    {"message": {"content": "ok"}},
                ],
            })

        with patch.dict("os.environ", {
            "DEEPSEEK_API_KEY": "test-key",
            "LLM_LOG": "0",
            "LLM_STREAM": "0",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                result = llm.chat("hello")

        self.assertEqual(result, "ok")
        self.assertEqual(captured["url"], "https://api.deepseek.com/chat/completions")
        self.assertEqual(captured["timeout"], 120)
        self.assertEqual(captured["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(captured["payload"]["model"], "deepseek-v4-pro")
        self.assertEqual(captured["payload"]["messages"], [{"role": "user", "content": "hello"}])
        self.assertFalse(captured["payload"]["stream"])
        self.assertEqual(captured["payload"]["thinking"], {"type": "enabled"})
        self.assertEqual(captured["payload"]["reasoning_effort"], "high")

    def test_deepseek_chat_requires_api_key(self) -> None:
        with patch.dict("os.environ", {"LLM_LOG": "0"}, clear=True):
            with self.assertRaisesRegex(llm.LLMError, "DEEPSEEK_API_KEY"):
                llm.chat("hello")

    def test_deepseek_thinking_can_be_disabled(self) -> None:
        captured = {}

        def fake_urlopen(request, timeout):
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return _Response({
                "choices": [
                    {"message": {"content": "ok"}},
                ],
            })

        with patch.dict("os.environ", {
            "DEEPSEEK_API_KEY": "test-key",
            "DEEPSEEK_THINKING": "disabled",
            "LLM_LOG": "0",
            "LLM_STREAM": "0",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                llm.chat("hello")

        self.assertNotIn("thinking", captured["payload"])
        self.assertNotIn("reasoning_effort", captured["payload"])

    def test_chat_saves_raw_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict("os.environ", {
                "DEEPSEEK_API_KEY": "test-key",
                "LLM_LOG": "0",
                "LLM_RAW_LOG_DIR": tmpdir,
                "LLM_SAVE_RAW_OUTPUT": "1",
                "LLM_STREAM": "0",
            }, clear=True):
                with patch("urllib.request.urlopen", return_value=_Response({
                    "choices": [
                        {"message": {"content": "raw model output"}},
                    ],
                })):
                    result = llm.chat("hello")
                    raw_path = Path(llm.last_raw_output_path())

            self.assertEqual(result, "raw model output")
            self.assertTrue(raw_path.exists())
            self.assertEqual(raw_path.read_text(encoding="utf-8"), "raw model output")
            self.assertEqual(raw_path.parent, Path(tmpdir))

    def test_chat_retries_transient_llm_failure(self) -> None:
        calls = {"count": 0}

        def fake_urlopen(request, timeout):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("temporary eof")
            return _Response({
                "choices": [
                    {"message": {"content": "retried ok"}},
                ],
            })

        with patch.dict("os.environ", {
            "DEEPSEEK_API_KEY": "test-key",
            "LLM_LOG": "0",
            "LLM_RETRIES": "1",
            "LLM_STREAM": "0",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                with patch("time.sleep") as sleep_mock:
                    result = llm.chat("hello")

        self.assertEqual(result, "retried ok")
        self.assertEqual(calls["count"], 2)
        sleep_mock.assert_called_once_with(15)

    def test_chat_clears_stale_raw_output_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict("os.environ", {
                "DEEPSEEK_API_KEY": "test-key",
                "LLM_LOG": "0",
                "LLM_RAW_LOG_DIR": tmpdir,
                "LLM_SAVE_RAW_OUTPUT": "1",
                "LLM_STREAM": "0",
            }, clear=True):
                with patch("urllib.request.urlopen", return_value=_Response({
                    "choices": [
                        {"message": {"content": "raw model output"}},
                    ],
                })):
                    llm.chat("hello")
                    self.assertTrue(llm.last_raw_output_path())

            with patch.dict("os.environ", {
                "DEEPSEEK_API_KEY": "test-key",
                "LLM_LOG": "0",
                "LLM_RETRIES": "0",
                "LLM_STREAM": "0",
            }, clear=True):
                with patch("urllib.request.urlopen", side_effect=OSError("down")):
                    with self.assertRaises(OSError):
                        llm.chat("hello")

        self.assertEqual(llm.last_raw_output_path(), "")

    def test_gemini_chat_uses_rest_api_and_default_model(self) -> None:
        captured = {}

        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["timeout"] = timeout
            captured["headers"] = dict(request.header_items())
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return _Response({
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "gemini ok"},
                            ],
                        }
                    }
                ],
            })

        with patch.dict("os.environ", {
            "LLM_PROVIDER": "gemini",
            "GEMINI_API_KEY": "test-key",
            "LLM_LOG": "0",
            "LLM_STREAM": "0",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                result = llm.chat("hello")

        self.assertEqual(result, "gemini ok")
        self.assertEqual(
            captured["url"],
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-pro-preview:generateContent?key=test-key",
        )
        self.assertEqual(captured["timeout"], 120)
        self.assertEqual(captured["payload"]["contents"][0]["parts"][0]["text"], "hello")

    def test_deepseek_stream_chat_uses_sse_chunks(self) -> None:
        captured = {}

        def fake_urlopen(request, timeout):
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return _Response({}, lines=[
                'data: {"choices":[{"delta":{"content":"stream "}}]}\n',
                'data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                "data: [DONE]\n",
            ])

        with patch.dict("os.environ", {
            "DEEPSEEK_API_KEY": "test-key",
            "LLM_LOG": "0",
            "LLM_STREAM": "1",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                result = llm.chat("hello")

        self.assertEqual(result, "stream ok")
        self.assertTrue(captured["payload"]["stream"])

    def test_gemini_stream_chat_uses_sse_chunks(self) -> None:
        captured = {}

        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return _Response({}, lines=[
                'data: {"candidates":[{"content":{"parts":[{"text":"gemini "}]}}]}\n',
                'data: {"candidates":[{"content":{"parts":[{"text":"stream"}]}}]}\n',
            ])

        with patch.dict("os.environ", {
            "LLM_PROVIDER": "gemini",
            "GEMINI_API_KEY": "test-key",
            "LLM_LOG": "0",
            "LLM_STREAM": "1",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                result = llm.chat("hello")

        self.assertEqual(result, "gemini stream")
        self.assertIn(":streamGenerateContent", captured["url"])
        self.assertEqual(captured["payload"]["contents"][0]["parts"][0]["text"], "hello")

    def test_deepseek_stream_echoes_chunks_when_enabled(self) -> None:
        def fake_urlopen(request, timeout):
            return _Response({}, lines=[
                'data: {"choices":[{"delta":{"content":"stream "}}]}\n',
                'data: {"choices":[{"delta":{"content":"visible"}}]}\n',
                "data: [DONE]\n",
            ])

        with patch.dict("os.environ", {
            "DEEPSEEK_API_KEY": "test-key",
            "LLM_LOG": "1",
            "LLM_STREAM": "1",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                with patch("sys.stderr") as stderr_mock:
                    result = llm.chat("hello")

        self.assertEqual(result, "stream visible")
        written = "".join(str(call.args[0]) for call in stderr_mock.write.call_args_list if call.args)
        self.assertIn("LLM stream output begin", written)
        self.assertIn("stream ", written)
        self.assertIn("visible", written)
        self.assertIn("LLM stream output end", written)

    def test_deepseek_stream_echo_can_be_disabled(self) -> None:
        def fake_urlopen(request, timeout):
            return _Response({}, lines=[
                'data: {"choices":[{"delta":{"content":"hidden"}}]}\n',
                "data: [DONE]\n",
            ])

        with patch.dict("os.environ", {
            "DEEPSEEK_API_KEY": "test-key",
            "LLM_LOG": "1",
            "LLM_STREAM": "1",
            "LLM_ECHO_STREAM": "0",
        }, clear=True):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                with patch("sys.stderr") as stderr_mock:
                    result = llm.chat("hello")

        self.assertEqual(result, "hidden")
        written = "".join(str(call.args[0]) for call in stderr_mock.write.call_args_list if call.args)
        self.assertNotIn("hidden", written)
        self.assertNotIn("LLM stream output begin", written)


if __name__ == "__main__":
    unittest.main()
