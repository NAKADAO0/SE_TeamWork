"""Unit tests for the controlled local Antigravity (`agy`) provider."""
import os
import unittest
from unittest.mock import MagicMock, patch

from backend.app.planner.models import ProviderError
from backend.app.planner.providers import AgyProvider, HttpProvider, resolve_agy_bin
from backend.studio import chat_models
from backend.workflow import live_llm_env_ready


class TestAgyProvider(unittest.TestCase):
    def test_resolve_agy_bin_with_explicit_env(self):
        with patch.dict(os.environ, {"AGY_BIN": __file__}, clear=False):
            self.assertEqual(resolve_agy_bin(), __file__)

    def test_live_llm_env_ready_for_agy(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": "agy"}, clear=False):
            with patch("backend.app.planner.providers.resolve_agy_bin", return_value="/usr/bin/agy"):
                self.assertTrue(live_llm_env_ready())
            with patch("backend.app.planner.providers.resolve_agy_bin", return_value=None):
                self.assertFalse(live_llm_env_ready())

    def test_http_provider_from_env_dispatches_agy(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": "agy", "AGY_TIMEOUT": "90"}, clear=False):
            with patch("backend.app.planner.providers.resolve_agy_bin", return_value="/usr/bin/agy"):
                provider = HttpProvider.from_env()
                self.assertIsInstance(provider, AgyProvider)
                self.assertEqual(provider.timeout, 90)

    def test_complete_uses_plan_mode_and_tempdir_isolation(self):
        proc = MagicMock(returncode=0, stdout='{"ok": true}\n', stderr="")
        provider = AgyProvider(model="test-model", bin_path="/usr/bin/agy", timeout=60, effort="medium")
        with patch("backend.app.planner.providers.resolve_agy_bin", return_value="/usr/bin/agy"), \
             patch("backend.app.planner.providers.subprocess.run", return_value=proc) as run_mock:
            out = provider.complete([{"role": "user", "content": "ping"}])
        self.assertEqual(out, '{"ok": true}')
        args, kwargs = run_mock.call_args
        cmd = args[0]
        self.assertIn("--mode", cmd)
        self.assertIn("plan", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertIn("--output-format", cmd)
        self.assertIn("text", cmd)
        self.assertIn("--model", cmd)
        self.assertIn("test-model", cmd)
        self.assertIn("--effort", cmd)
        self.assertIn("medium", cmd)
        self.assertIn("agy-run-", kwargs["cwd"])
        self.assertIn("[USER]\nping", kwargs["input"])

    def test_complete_raises_on_nonzero_exit(self):
        proc = MagicMock(returncode=1, stdout="", stderr="boom")
        provider = AgyProvider(bin_path="/usr/bin/agy", timeout=60)
        with patch("backend.app.planner.providers.resolve_agy_bin", return_value="/usr/bin/agy"), \
             patch("backend.app.planner.providers.subprocess.run", return_value=proc):
            with self.assertRaises(ProviderError) as ctx:
                provider.complete([{"role": "user", "content": "ping"}])
        self.assertIn("boom", str(ctx.exception))

    def test_chat_models_routes_agy_environment(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": "agy", "AGY_BIN": "agy", "AGY_TIMEOUT": "120", "AGY_EFFORT": "low"}, clear=False):
            route = chat_models._route("environment")
            self.assertEqual(route["executor"], "native")
            self.assertEqual(route["binary"], "agy")
            self.assertTrue(route["isolated"])
            with patch("backend.studio.chat_models.resolve_agy_bin", return_value="/usr/bin/agy"):
                backend = chat_models._build(route, factory=None)
                self.assertIsInstance(backend, AgyProvider)
                self.assertEqual(backend.effort, 'low')


if __name__ == "__main__":
    unittest.main()
