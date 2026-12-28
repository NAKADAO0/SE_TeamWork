"""Bounded, resumable V3 generation, without mutating provider or run budgets.

Inspired by fxy's operation-local output handling. A length-limited response is
not a design artifact. Split exactly one known group at its declared schema
boundary; all calls still enter the caller's ordinary metering and checkpoints.
"""
from collections.abc import Callable
import re
from typing import Any

from pydantic import BaseModel, create_model

from ..app.planner.models import ProviderError
from .design_preview import LogicalDesign, Strict

_GROUPS = {
    "v3_domain": ("v3_data_model", "v3_states"),
    "v3_interactions": ("v3_contracts", "v3_flows"),
}
_FIELDS = {
    "v3_data_model": ("entities", "shared_types", "enums"),
    "v3_states": ("state_machines", "invariants"),
    "v3_contracts": ("api_contracts",),
    "v3_flows": ("flows",),
}
# Same field types and bounds as the final logical preflight. Require every
# field (explicit empty is valid where the final schema permits it).
def _schema(name, fields):
    return create_model(
        name.removeprefix("v3_").title().replace("_", "") + "Section",
        __base__=Strict,
        **{key: (LogicalDesign.model_fields[key].rebuild_annotation(), ...) for key in fields},
    )

SECTION_SCHEMAS = {k: _schema(k, fields) for k, fields in _FIELDS.items()}
SECTION_SCHEMAS.update({k: _schema(k, [f for child in children for f in _FIELDS[child]])
                        for k, children in _GROUPS.items()})


def sections_for(group: str) -> tuple[str, str]:
    """No arbitrary or recursive fan-out."""
    return _GROUPS[group]


def is_truncated(exc: BaseException) -> bool:
    """Only a provider's explicit output-finish reason; never JSON, input, quota or timeout errors."""
    if not isinstance(exc, ProviderError):
        return False
    reason = getattr(exc, "finish_reason", None)
    if reason is not None:
        return reason in ("length", "max_tokens", "max_output_tokens")
    return bool(re.search(r"\bfinish_reason\s*=\s*(?:length|max_tokens|max_output_tokens)\b",
                          str(exc), re.IGNORECASE))


def split_sections(
    group: str,
    invoke: Callable[[str], Any],
    *,
    checkpoint=None,
    on_split=None,
) -> dict:
    """Return typed group JSON. At most one grouped and two isolated child requests.

    checkpoint(key, producer) must persist successful outputs per operation
    within *this immutable design revision*. The split marker is written by
    this function; it cannot be manufactured by untrusted model JSON.
    invoke() is the ordinary metered typed model call, not another checkpoint.
    """
    children = sections_for(group)
    run = checkpoint if checkpoint is not None else lambda key, fn: fn()

    def checked(key, value):
        if isinstance(value, BaseModel):
            value = value.model_dump(by_alias=True)
        return SECTION_SCHEMAS[key].model_validate(value).model_dump(mode="json", by_alias=True)

    def attempt():
        try:
            raw = invoke(group)
        except ProviderError as exc:
            if not is_truncated(exc):
                raise
            return {"action": "split", "reason": "output_length", "sections": list(children)}
        return {"action": "complete", "section": checked(group, raw)}

    result = run(group, attempt)
    if isinstance(result, dict) and set(result) == {"action", "section"} and result["action"] == "complete":
        return checked(group, result["section"])
    if result != {"action": "split", "reason": "output_length", "sections": list(children)}:
        raise ValueError("无效的 V3 章节分拆记录：" + group)
    if on_split is not None:
        on_split(group, children)
    merged = {}
    for key in children:
        payload = run(key, lambda key=key: checked(key, invoke(key)))
        merged.update(checked(key, payload))
    return checked(group, merged)
