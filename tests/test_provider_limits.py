"""真实模型适配层的边界测试：输出上限、截断识别与“无意义回应”清理。"""

from __future__ import annotations

import io
import json
import os
import unittest
from unittest.mock import patch

from backend.app.planner.models import ProviderError
from backend.app.planner.providers import HttpProvider
from backend.studio.runtime import extract_json, normalize_proposal, validate_proposal


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _completion(content: str, finish_reason: str = "stop") -> dict:
    return {
        "choices": [
            {"message": {"content": content}, "finish_reason": finish_reason}
        ]
    }


class HttpProviderLimitTest(unittest.TestCase):
    def _provider(self, **kwargs) -> HttpProvider:
        return HttpProvider("https://model.invalid", "key", "model", **kwargs)

    def test_request_carries_default_max_tokens(self) -> None:
        captured: dict = {}

        def fake_urlopen(request, timeout=None):
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _Response(json.dumps(_completion("{}")).encode("utf-8"))

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            self._provider().complete([{"role": "user", "content": "hi"}])

        self.assertEqual(captured["body"]["max_tokens"], 8192)

    def test_env_overrides_max_tokens(self) -> None:
        captured: dict = {}

        def fake_urlopen(request, timeout=None):
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _Response(json.dumps(_completion("{}")).encode("utf-8"))

        with patch.dict(os.environ, {"PM_MAX_TOKENS": "1024"}), patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            self._provider().complete([{"role": "user", "content": "hi"}])

        self.assertEqual(captured["body"]["max_tokens"], 1024)

    def test_length_finish_reason_reports_truncation(self) -> None:
        payload = _completion('{"a": 1', finish_reason="length")

        with patch(
            "urllib.request.urlopen",
            return_value=_Response(json.dumps(payload).encode("utf-8")),
        ):
            with self.assertRaises(ProviderError) as raised:
                self._provider().complete([{"role": "user", "content": "hi"}])

        self.assertIn("截断", str(raised.exception))
        self.assertIn("finish_reason=length", str(raised.exception))

    def test_empty_content_is_rejected(self) -> None:
        payload = _completion("   ")

        with patch(
            "urllib.request.urlopen",
            return_value=_Response(json.dumps(payload).encode("utf-8")),
        ):
            with self.assertRaises(ProviderError):
                self._provider().complete([{"role": "user", "content": "hi"}])


class ProposalNormalizationTest(unittest.TestCase):
    def test_replies_cleared_without_peer_proposals(self) -> None:
        value = {"replies": [{"proposal_id": "P-1", "position": "agree", "reason": "x"}]}
        context = {"reply_targets": [], "discussion_round": False}
        normalize_proposal(value, context)
        self.assertEqual(value["replies"], [])

    def test_invalid_reply_dropped_and_valid_kept(self) -> None:
        value = {
            "replies": [
                {"proposal_id": "P-1", "position": "agree", "reason": "ok"},
                {"proposal_id": "P-404", "position": "object", "reason": "ghost"},
            ]
        }
        context = {
            "reply_targets": [{"id": "P-1"}],
            "discussion_round": True,
        }
        normalize_proposal(value, context)
        self.assertEqual([reply["proposal_id"] for reply in value["replies"]], ["P-1"])
        validate_proposal(value, context)

    def test_discussion_round_still_requires_a_reply(self) -> None:
        value = {"replies": []}
        context = {"reply_targets": [{"id": "P-1"}], "discussion_round": True}
        with self.assertRaises(ValueError):
            validate_proposal(value, context)


class JsonExtractionTest(unittest.TestCase):
    """真实模型常在 JSON 前后加说明，必须截出第一个完整 JSON 值。"""

    def test_trailing_commentary_is_ignored(self) -> None:
        self.assertEqual(extract_json('{"a": 1}\n\n以上是结果，请确认。'), '{"a": 1}')

    def test_fenced_block_with_trailing_text(self) -> None:
        raw = '```json\n{"a": 1}\n```\n补充说明'
        self.assertEqual(extract_json(raw), '{"a": 1}')

    def test_braces_inside_strings_do_not_break_balance(self) -> None:
        self.assertEqual(extract_json('{"a": "} not end"}'), '{"a": "} not end"}')

    def test_array_root_is_supported(self) -> None:
        self.assertEqual(extract_json('[{"a": 1}] 说明'), '[{"a": 1}]')

    def test_truncated_payload_is_returned_for_validation_to_reject(self) -> None:
        self.assertEqual(extract_json('说明：{"a": 1'), '{"a": 1')


class PlanningLimitTest(unittest.TestCase):
    def run_plan(self, outputs, limit=None):
        from pathlib import Path
        from backend.app.planner.service import generate

        fixtures = Path(__file__).resolve().parents[1] / "backend/tests/fixtures"
        spec = json.loads((fixtures / "spec_chat.json").read_text())
        requests = []

        def respond(request, timeout=None):
            requests.append(json.loads(request.data))
            name = outputs[len(requests)-1]
            if name == "timeout":
                raise TimeoutError("timeout")
            payload = (_completion("{", "length") if name == "length" else
                       _completion((fixtures / name).read_text()))
            return _Response(json.dumps(payload).encode())

        with patch.dict(os.environ, {"PM_MAX_TOKENS": limit or ""}), patch(
            "urllib.request.urlopen", side_effect=respond
        ):
            provider = HttpProvider("https://model.invalid", "key", "model")
            result = generate(spec, {"allowed_roles": ["backend", "frontend", "qa"],
                                     "require_verification": True}, {"max_concurrency": 2}, provider)
            self.assertEqual(provider.max_tokens, int(limit or 8192))
            self.assertEqual(result.trace.attempts, len(requests))
        return result, requests

    def test_truncated_plan_and_repair(self):
        for outputs, limits in [
            (["length", "good_plan.json"], [16384, 32768]),
            (["bad_plan.json", "length", "good_plan.json"], [16384, 16384, 32768]),
        ]:
            result, requests = self.run_plan(outputs)
            self.assertEqual(result.status, "ok", result.issues)
            self.assertEqual([r["max_tokens"] for r in requests], limits)
            self.assertIn("完整紧凑", requests[-1]["messages"][-1]["content"])

    def test_bounded_retry_and_explicit_limit(self):
        result, requests = self.run_plan(["length", "length"], "12000")
        self.assertEqual(result.status, "failed")
        self.assertEqual([r["max_tokens"] for r in requests], [12000, 12000])
        result, requests = self.run_plan(["timeout"])
        self.assertEqual(result.status, "failed")
        self.assertEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
