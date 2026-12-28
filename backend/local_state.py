"""Resolve a writable local state directory for Studio/LangGraph checkpoints."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _ensure_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-probe-{os.getpid()}"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def state_dir() -> Path:
    """Return a writable state directory without assuming ``repo/.local`` is writable.

    Priority:
    1. ``STUDIO_STATE_DIR`` (explicit override; used by the local build script);
    2. ``repo/.local`` when writable (the historical default);
    3. the parent directory of ``PLAN_DB`` when that path is writable;
    4. a temp-directory fallback for restricted Windows sandboxes.
    """
    explicit = (os.getenv("STUDIO_STATE_DIR") or "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path

    preferred = REPO_ROOT / ".local"
    if _ensure_writable(preferred):
        return preferred

    plan_db = (os.getenv("PLAN_DB") or "").strip()
    if plan_db:
        candidate = Path(plan_db).expanduser().resolve().parent
        if _ensure_writable(candidate):
            return candidate

    fallback = Path(tempfile.gettempdir()) / "se-teamwork-state"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback
