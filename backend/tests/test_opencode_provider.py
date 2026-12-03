import io
import json
import os
import subprocess
from unittest import TestCase
from unittest.mock import patch

from backend.app.planner.models import ProviderError
from backend.app.planner.providers import (
    HttpProvider,
    OpenCodeProvider,
    _extract_text_from_opencode_json,
)
from backend.workflow import live_llm_env_ready


class OpenCodeProviderTest(TestCase):
    def test_extract_text_from_ndjson_events(self):
        raw = "\n".join(
            [
                json.dumps({"type": "step_start"}),
                json.dumps({"type": "text", "part": {"type": "text", "text": "hello "}}),
                json.dumps({"type": "text", "part": {"type": "text", "text": "opencode"}}),
            ]
        )
        self.assertEqual(_extract_text_from_opencode_json(raw), "hello opencode")

    def test_extract_text_falls_back_to_plain_text(self):
        self.assertEqual(_extract_text_from_opencode_json("  plain reply  "), "plain reply")

    def test_cli_complete_parses_json_events(self):
        provider = OpenCodeProvider(model="anthropic/claude-sonnet-4", bin_path="opencode")
        ndjson = json.dumps({"type": "text", "part": {"type": "text", "text": "{\"ok\": true}"}})
        completed = subprocess.CompletedProcess(
            args=["opencode", "run"],
            returncode=0,
            stdout=ndjson,
            stderr="",
        )
        with (
            patch("backend.app.planner.providers.resolve_opencode_bin", return_value="opencode"),
            patch("backend.app.planner.providers.subprocess.run", return_value=completed) as run_mock,
        ):
            out = provider.complete(
                [
                    {"role": "system", "content": "你是架构师"},
                    {"role": "user", "content": "请输出 JSON"},
                ]
            )
        self.assertEqual(out, '{"ok": true}')
        cmd = run_mock.call_args.args[0]
        self.assertEqual(cmd, ["opencode", "run", "--standalone", "--format", "json", "--archived", "--model", "anthropic/claude-sonnet-4"])
        self.assertIn("[SYSTEM]\n你是架构师", run_mock.call_args.kwargs["input"])

    def test_cli_missing_binary_raises_provider_error(self):
        provider = OpenCodeProvider(bin_path="opencode")
        with patch("backend.app.planner.providers.resolve_opencode_bin", return_value=None):
            with self.assertRaises(ProviderError):
                provider.complete([{"role": "user", "content": "hi"}])

    def test_http_server_complete(self):
        provider = OpenCodeProvider(model="openai/gpt-4o", base_url="http://127.0.0.1:4096")
        responses = [
            io.BytesIO(json.dumps({"id": "ses_123"}).encode("utf-8")),
            io.BytesIO(json.dumps({"parts": [{"type": "text", "text": "server reply"}]}).encode("utf-8")),
        ]

        class FakeResp:
            def __init__(self, buf):
                self.buf = buf

            def read(self):
                return self.buf.read()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with patch("backend.app.planner.providers.urllib.request.urlopen", side_effect=[FakeResp(r) for r in responses]) as req_mock:
            out = provider.complete([{"role": "user", "content": "hello"}])
        self.assertEqual(out, "server reply")
        self.assertEqual(req_mock.call_count, 2)
        first_req = req_mock.call_args_list[0].args[0]
        second_req = req_mock.call_args_list[1].args[0]
        self.assertEqual(first_req.full_url, "http://127.0.0.1:4096/session")
        self.assertEqual(second_req.full_url, "http://127.0.0.1:4096/session/ses_123/message")

    def test_from_env_switches_to_opencode(self):
        env = {"LLM_PROVIDER": "opencode", "OPENCODE_MODEL": "deepseek/deepseek-chat"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("backend.app.planner.providers.resolve_opencode_bin", return_value="/usr/bin/opencode"),
        ):
            provider = HttpProvider.from_env()
            self.assertIsInstance(provider, OpenCodeProvider)
            self.assertEqual(provider.model, "deepseek/deepseek-chat")
            self.assertTrue(live_llm_env_ready())

    def test_from_env_switches_back_to_deepseek_http_provider(self):
        env = {
            "LLM_PROVIDER": "deepseek",
            "PM_BASE_URL": "https://api.deepseek.com/v1",
            "PM_API_KEY": "sk-test",
            "PM_MODEL": "deepseek-chat",
            "OPENCODE_MODEL": "opencode/mimo-v2.6-flash-free",
            "OPENCODE_BASE_URL": "http://127.0.0.1:4096",
        }
        with patch.dict(os.environ, env, clear=True):
            provider = HttpProvider.from_env()
            self.assertIsInstance(provider, HttpProvider)
            self.assertEqual(provider.base_url, "https://api.deepseek.com/v1")
            self.assertEqual(provider.model, "deepseek-chat")
            self.assertTrue(live_llm_env_ready())
