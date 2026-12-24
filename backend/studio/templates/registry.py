"""Registry for loading and validating declarative project orchestration templates."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .schema import ProjectTemplate, compute_template_digest

DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "templates" / "projects"


class TemplateRegistry:
    """In-memory catalog backed by JSON template manifests on disk."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = Path(directory) if directory else DEFAULT_TEMPLATES_DIR
        self._templates: dict[str, ProjectTemplate] = {}
        self.reload()

    def reload(self) -> None:
        loaded: dict[str, ProjectTemplate] = {}
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("*.json")):
                raw = json.loads(path.read_text(encoding="utf-8"))
                tpl = ProjectTemplate.model_validate(raw)
                if tpl.id in loaded:
                    raise ValueError(f"重复的项目模板 ID：{tpl.id} ({path.name})")
                loaded[tpl.id] = tpl
        self._templates = loaded

    def list_templates(self) -> list[ProjectTemplate]:
        return sorted(
            self._templates.values(),
            key=lambda t: (-t.routing_signals.base_priority, t.id),
        )

    def summaries(self) -> list[dict[str, Any]]:
        return [
            {
                "id": tpl.id,
                "version": tpl.version,
                "name": tpl.name,
                "category": tpl.category,
                "summary": tpl.summary,
                "runtime_backend": tpl.runtime_stack.backend,
                "artifact_type": tpl.runtime_stack.artifact_type,
                "default_parallelism": tpl.workflow_topology.default_parallelism,
                "max_retries": tpl.workflow_topology.max_retries,
                "coverage_threshold": tpl.workflow_topology.coverage_threshold,
                "preview_supported": tpl.delivery.preview_supported,
                "digest": compute_template_digest(tpl),
            }
            for tpl in self.list_templates()
        ]

    def get(self, template_id: str) -> ProjectTemplate:
        if template_id not in self._templates:
            raise KeyError(f"未找到项目编排模板：{template_id}")
        return self._templates[template_id]

    def default_template(self) -> ProjectTemplate:
        if "web-crud-mvp" in self._templates:
            return self._templates["web-crud-mvp"]
        if not self._templates:
            raise RuntimeError(f"模板目录为空：{self.directory}")
        return self.list_templates()[0]


TEMPLATE_REGISTRY = TemplateRegistry()
