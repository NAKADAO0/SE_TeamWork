import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.store import PlanStore
from backend.studio import storage
from backend.studio.execution_core import ExecutionCore
from backend.studio.iteration_api import iteration_router
from backend.studio.workspace_git import (
    parse_github_repo,
    validate_branch_name,
    validate_remote_url,
    validate_tag_name,
)


def _bare_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--bare", str(path)], check=True, capture_output=True)
    return path


def test_validate_remote_branch_tag_and_github_parser(tmp_path):
    bare = _bare_repo(tmp_path / "remote.git")
    assert validate_remote_url("https://github.com/acme/erp.git") == "https://github.com/acme/erp.git"
    assert validate_remote_url("git@github.com:acme/erp.git") == "git@github.com:acme/erp.git"
    assert validate_remote_url("ssh://git@gitlab.example.com:2222/team/app.git") == "ssh://git@gitlab.example.com:2222/team/app.git"
    assert validate_remote_url(str(bare)) == str(bare.resolve())

    for bad in (
        "",
        "   ",
        "-uext::evil",
        "https://token@github.com/acme/erp.git",
        "https://user:pass@github.com/acme/erp.git",
        "https://github.com/acme/erp.git --upload-pack=evil",
        "http://github.com/acme/erp.git",
        str(tmp_path / "missing.git"),
    ):
        with pytest.raises(ValueError):
            validate_remote_url(bad)

    assert validate_branch_name("studio/release-v1") == "studio/release-v1"
    for bad_branch in ("", "..", "a..b", "a//b", "feat/", "feat.", "feat.lock", "bad branch"):
        with pytest.raises(ValueError):
            validate_branch_name(bad_branch)

    assert validate_tag_name("v1.0.0-rc1") == "v1.0.0-rc1"
    for bad_tag in ("", "v1/0", "v1..0", "v1.", "v1.lock"):
        with pytest.raises(ValueError):
            validate_tag_name(bad_tag)

    assert parse_github_repo("https://github.com/acme/erp.git") == "acme/erp"
    assert parse_github_repo("git@github.com:acme/erp.git") == "acme/erp"
    assert parse_github_repo("ssh://git@github.com:22/acme/erp") == "acme/erp"
    assert parse_github_repo("https://gitlab.com/acme/erp.git") is None


def test_workspace_git_routes_and_real_bare_push(tmp_path, monkeypatch):
    store = PlanStore(tmp_path / "state" / "studio.sqlite3")
    store.initialize()
    storage.initialize(store)
    parent = storage.create(store, "ERP Desktop", "requirements", {})
    rid = parent["id"]
    storage.change(
        store,
        rid,
        "ready",
        mutate=lambda s: s.update(status="complete", spec={"product": "ERP Desktop"}, plan_ref={"plan_id": "P1", "revision": 1}),
    )

    engine = ExecutionCore(tmp_path / "state")
    store._execution_core = engine
    bare = _bare_repo(tmp_path / "origin.git")

    class Adapter:
        def validate(self, ref):
            return dict(errors=[])

        def compile(self, ref):
            return dict(compiled=True)

    app = FastAPI()
    app.include_router(iteration_router(store, Adapter()))

    try:
        root = engine.workspace(rid)
        root.initialize()
        (root.root / "app.py").write_text("print('ok')\n", encoding="utf8")
        sha = root.commit("verified build")
        monkeypatch.setattr(engine, "read", lambda _: dict(status="complete", report=dict(passed=True, commit_sha=sha)))

        with TestClient(app) as client:
            base_url = f"/runs/{rid}"
            st = client.get(base_url + "/git-status")
            assert st.status_code == 200
            assert st.json()["configured"] is False
            assert st.json()["ready_to_publish"] is False

            # Guardrails on remote binding
            assert (
                client.put(base_url + "/git-remote", json=dict(remote=str(bare))).status_code
                == 403
            )
            assert (
                client.put(
                    base_url + "/git-remote",
                    json=dict(remote="https://tok@github.com/acme/erp.git"),
                    headers={"x-studio-intent": "bind-workspace-git"},
                ).status_code
                == 422
            )

            bound = client.put(
                base_url + "/git-remote",
                json=dict(remote=str(bare), base_branch="develop", branch_prefix="delivery"),
                headers={"x-studio-intent": "bind-workspace-git"},
            )
            assert bound.status_code == 200, bound.text
            assert bound.json()["git_delivery"]["base_branch"] == "develop"

            st2 = client.get(base_url + "/git-status").json()
            assert st2["configured"] is True
            assert st2["ready_to_publish"] is True
            assert st2["verified_commit"] == sha

            # Dirty workspace blocks publish
            dirty_file = root.root / "scratch.txt"
            dirty_file.write_text("uncommitted\n", encoding="utf8")
            assert (
                client.post(
                    base_url + "/git-publish",
                    json=dict(commit_sha=sha),
                    headers={"x-studio-intent": "publish-workspace-git"},
                ).status_code
                == 409
            )
            dirty_file.unlink()

            # Auth header required
            assert (
                client.post(base_url + "/git-publish", json=dict(commit_sha=sha)).status_code
                == 403
            )

            # Real push to bare repo with branch + tag
            pub = client.post(
                base_url + "/git-publish",
                json=dict(commit_sha=sha, tag="v1.0.0", note="P0 实测发布"),
                headers={"x-studio-intent": "publish-workspace-git"},
            )
            assert pub.status_code == 200, pub.text
            rel = pub.json()
            expected_branch = f"delivery/{rid.lower()}-v1"
            assert rel["branch"] == expected_branch
            assert rel["tag"] == "v1.0.0"
            assert rel["commit_sha"] == sha

            pushed_branch_sha = subprocess.run(
                ["git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{expected_branch}"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            pushed_tag_sha = subprocess.run(
                ["git", "--git-dir", str(bare), "rev-parse", "refs/tags/v1.0.0"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            assert pushed_branch_sha == sha
            assert pushed_tag_sha == sha

            st3 = client.get(base_url + "/git-status").json()
            assert len(st3["releases"]) == 1
            assert st3["releases"][0]["tag"] == "v1.0.0"

            # GitHub PR creation check (mocking network git push & gh CLI)
            client.put(
                base_url + "/git-remote",
                json=dict(remote="https://github.com/acme/erp.git", base_branch="develop"),
                headers={"x-studio-intent": "bind-workspace-git"},
            )
            from backend.studio import workspace_git as wg

            pushed_cmds = []
            gh_cmds = []
            orig_run_git = wg._run_git

            def fake_run_git(cwd, *args, network=False, timeout=120):
                if network:
                    pushed_cmds.append(args)
                    return ""
                return orig_run_git(cwd, *args, network=network, timeout=timeout)

            monkeypatch.setattr(wg, "_run_git", fake_run_git)
            monkeypatch.setattr(
                wg,
                "_run_command",
                lambda cwd, *args, **kw: (gh_cmds.append(args), "https://github.com/acme/erp/pull/42")[1],
            )
            pr_pub = client.post(
                base_url + "/git-publish",
                json=dict(commit_sha=sha, branch="release/erp-1", create_pr=True, pr_title="ERP v1"),
                headers={"x-studio-intent": "publish-workspace-git"},
            )
            assert pr_pub.status_code == 200, pr_pub.text
            assert pr_pub.json()["pr"] == "https://github.com/acme/erp/pull/42"
            assert any("push" in cmd for cmd in pushed_cmds)
            assert gh_cmds and gh_cmds[0][gh_cmds[0].index("--base") + 1] == "develop"
    finally:
        engine.close()
