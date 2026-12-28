"""Two-stage project template router: deterministic signal scoring + optional LLM tie-break."""
from __future__ import annotations

import json
import re
from typing import Any

from ...app.planner.providers import HttpProvider
from ...workflow import live_llm_env_ready
from .registry import TEMPLATE_REGISTRY, TemplateRegistry
from .schema import (
    ProjectTemplate,
    RouteCandidate,
    RouteDecision,
    TemplateBinding,
    compute_template_digest,
)

_HIGH_CONF_SCORE = 4.0
_HIGH_CONF_GAP = 2.0


def _combine_text(source: str, attachments: list[dict[str, Any]] | None = None) -> str:
    parts = [str(source or "")]
    for item in attachments or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "")
            text = str(item.get("text") or "")[:4000]
            if name:
                parts.append(name)
            if text:
                parts.append(text)
    return "\n".join(parts).lower()


def _score_template(tpl: ProjectTemplate, haystack: str) -> RouteCandidate:
    sig = tpl.routing_signals
    score = 0.0
    matched: list[str] = []

    for kw in sig.strong_keywords:
        token = kw.strip().lower()
        if token and token in haystack:
            score += 3.0
            matched.append(f"+{kw}")
    for kw in sig.support_keywords:
        token = kw.strip().lower()
        if token and token in haystack:
            score += 1.0
            matched.append(f"+{kw}")
    for kw in sig.negative_keywords:
        token = kw.strip().lower()
        if token and token in haystack:
            score -= 4.0
            matched.append(f"-{kw}")

    if tpl.id == "threejs-web" and any(k.lower() in haystack for k in sig.strong_keywords) and score > 0:
        score += 10
    return RouteCandidate(
        template_id=tpl.id,
        name=tpl.name,
        backend=tpl.runtime_stack.backend,
        score=round(score, 2),
        matched_signals=matched[:10],
    )


def _extract_json_block(raw: str) -> str:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


class ProjectRouter:
    """Route natural-language requirements into the best matching ProjectTemplate."""

    def __init__(self, registry: TemplateRegistry | None = None) -> None:
        self.registry = registry or TEMPLATE_REGISTRY

    def route(
        self,
        source: str,
        attachments: list[dict[str, Any]] | None = None,
        *,
        use_llm: bool = False,
        provider: Any = None,
    ) -> RouteDecision:
        templates = self.registry.list_templates()
        if not templates:
            raise RuntimeError("未加载任何项目编排模板")

        haystack = _combine_text(source, attachments)
        by_id = {tpl.id: tpl for tpl in templates}
        scored = [_score_template(tpl, haystack) for tpl in templates]
        scored.sort(
            key=lambda c: (c.score, by_id[c.template_id].routing_signals.base_priority, c.template_id),
            reverse=True,
        )
        top_candidates = scored[:3]
        top1 = top_candidates[0]
        top2 = top_candidates[1] if len(top_candidates) > 1 else None
        gap = top1.score - (top2.score if top2 else 0.0)

        if top1.score <= 0:
            fallback = self.registry.default_template()
            ordered = [c for c in top_candidates if c.template_id == fallback.id]
            ordered.extend(c for c in top_candidates if c.template_id != fallback.id)
            return RouteDecision(
                selected_template_id=fallback.id,
                confidence=0.45,
                low_confidence=True,
                auto_proceed=True,
                method="fallback",
                reason="未命中明确技术栈或领域信号，置信度偏低，已按默认轻量 Web 模板启动，可随时手动切换。",
                candidates=ordered[:3],
            )

        high_conf = top1.score >= _HIGH_CONF_SCORE and gap >= _HIGH_CONF_GAP
        if high_conf:
            confidence = min(0.96, round(0.78 + 0.03 * gap, 2))
            hits = "、".join(top1.matched_signals[:6]) or top1.template_id
            return RouteDecision(
                selected_template_id=top1.template_id,
                confidence=confidence,
                low_confidence=False,
                auto_proceed=True,
                method="deterministic",
                reason=f"命中强特征信号（{hits}），已自动匹配「{top1.name}」。",
                candidates=top_candidates,
            )

        confidence = min(0.74, round(0.50 + 0.05 * max(top1.score, 0.0) + 0.03 * max(gap, 0.0), 2))
        base_hits = "、".join(top1.matched_signals[:5]) or "弱信号"
        base_reason = (
            f"命中弱特征（{base_hits}），置信度偏低，已按最接近模板「{top1.name}」启动，可随时手动切换。"
        )

        if use_llm and (provider is not None or live_llm_env_ready()):
            llm_decision = self._llm_tie_break(source, top_candidates, by_id, provider=provider)
            if llm_decision is not None:
                return llm_decision

        return RouteDecision(
            selected_template_id=top1.template_id,
            confidence=confidence,
            low_confidence=True,
            auto_proceed=True,
            method="deterministic",
            reason=base_reason,
            candidates=top_candidates,
        )

    def _llm_tie_break(
        self,
        source: str,
        top_candidates: list[RouteCandidate],
        by_id: dict[str, ProjectTemplate],
        *,
        provider: Any = None,
    ) -> RouteDecision | None:
        allowed_ids = {c.template_id for c in top_candidates}
        options = [
            {
                "id": c.template_id,
                "name": c.name,
                "backend": c.backend,
                "summary": by_id[c.template_id].summary,
                "score": c.score,
                "matched_signals": c.matched_signals,
            }
            for c in top_candidates
        ]
        prompt = [
            {
                "role": "system",
                "content": (
                    "你是项目编排路由助手。只能从 candidates 中选择一个最贴合需求的模板 ID。"
                    '严格返回 JSON：{"template_id":"...","confidence":0.8,"reason":"一句话依据"}。'
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {"requirement": str(source or "")[:2000], "candidates": options},
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            client = provider or HttpProvider.from_env()
            raw = client.complete(prompt)
            data = json.loads(_extract_json_block(raw))
            chosen = str(data.get("template_id") or "")
            if chosen not in allowed_ids:
                return None
            conf = max(0.0, min(1.0, float(data.get("confidence", 0.7))))
            reason = str(data.get("reason") or "").strip() or f"语义裁决选择「{by_id[chosen].name}」。"
            if conf < 0.75 and "可随时手动切换" not in reason:
                reason += "（置信度偏低，可随时手动切换。）"
            return RouteDecision(
                selected_template_id=chosen,
                confidence=round(conf, 2),
                low_confidence=conf < 0.75,
                auto_proceed=True,
                method="llm",
                reason=reason,
                candidates=top_candidates,
            )
        except Exception:
            return None

    def build_binding(
        self,
        template: ProjectTemplate,
        *,
        selection_source: str,
        confidence: float,
        reason: str,
        alternatives: list[str] | None = None,
        low_confidence: bool = False,
        status: str = "draft",
    ) -> dict[str, Any]:
        binding = TemplateBinding(
            template_id=template.id,
            template_name=template.name,
            template_version=template.version,
            template_digest=compute_template_digest(template),
            runtime_backend=template.runtime_stack.backend,
            selection_source=selection_source,  # type: ignore[arg-type]
            confidence=round(max(0.0, min(1.0, float(confidence))), 2),
            low_confidence=bool(low_confidence),
            reason=str(reason or ""),
            alternatives=[aid for aid in (alternatives or []) if aid != template.id][:3],
            status=status,  # type: ignore[arg-type]
        )
        return binding.model_dump()


PROJECT_ROUTER = ProjectRouter(TEMPLATE_REGISTRY)
