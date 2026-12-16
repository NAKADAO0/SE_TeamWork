import json
from unittest.mock import patch

from backend.ai_code_review import generate_code_review, review_batches


def test_review_batches_cover_the_complete_diff():
    diff = "diff --git a/one b/one\n" + "+x\n" * 20 + "diff --git a/two b/two\n" + "y" * 70
    batches = review_batches(diff, size=64)
    assert "".join(batches) == diff
    assert all(0 < len(batch) <= 64 for batch in batches)


def test_combined_review_retains_blocking_findings():
    def complete(messages, *, json_object):
        assert json_object
        batch = json.loads(messages[-1]["content"])["batch_context"]["batch"]
        findings = [{"message": "Issue", "severity": "high" if batch == 2 else "low", "evidence": "Line"}]
        return json.dumps({check: {"note": "Reviewed", "findings": findings}
                           for check in ("quality", "logic", "dependencies")})

    with patch("backend.ai_code_review.HttpProvider.from_env") as provider:
        provider.return_value.complete.side_effect = complete
        review = generate_code_review("+line\n" * 9000, [])
    assert provider.return_value.complete.call_count == 3
    assert review["quality"]["findings"] == [{"message": "Issue", "severity": "high", "evidence": "Line"}]
