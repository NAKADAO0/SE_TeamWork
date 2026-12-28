from fastapi.testclient import TestClient

from backend.api import create_app


def test_saved_worker_can_be_switched_and_cleared_without_losing_other_options(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    with TestClient(create_app(tmp_path / "studio.sqlite3")) as client:
        run = client.post("/studio/samples/xiaohongshu/load")
        run.raise_for_status()
        base = "/studio/runs/" + run.json()["id"]
        url = base + "/orchestration-dsl"
        def update(payload):
            client.put(url, json=payload).raise_for_status()
            return client.get(base).json()["orchestration_config"]["WP2"]
        old = {"coding_worker": "cli", "max_local_repairs": 1, "lane_timeout_s": 60, "max_retries": 2}
        assert update({"nodes": {"WP2": old}}) == old
        assert update({"nodes": {"WP2": {"max_retries": 1}}}) == {**old, "max_retries": 1}
        assert update({"nodes": {"WP2": {"coding_worker": "codex_workspace"}}}) == {
            "max_retries": 1, "coding_worker": "codex_workspace"}
        assert update({"node_id": "WP2", "config": {"coding_worker": None}}) == {"max_retries": 1}
