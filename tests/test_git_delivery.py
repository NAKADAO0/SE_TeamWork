import json
import pytest
from backend.studio import git_delivery as gd


def feature(**kwargs):
    return gd.Feature(**dict({"goal":"reject blank names","source":"backend/sample.py","test":"tests/test_sample.py"},**kwargs))


def test_dependency_order():
    changes=gd.Change(title="increment",features=[
        feature(),feature(source="backend/b.py",test="tests/test_b.py"),
        feature(test="tests/test_c.py",depends_on=["F2"])])
    assert [n["deps"] for n in gd.plan(changes)]==[[],[],["F1","F2"]]


@pytest.mark.parametrize("invalid",[dict(source="backend/../secrets.py"),dict(test="tests/conftest.py"),dict(depends_on=["F1"])])
def test_reject_invalid_plan(invalid):
    with pytest.raises(ValueError):
        gd.plan(gd.Change(title="increment",features=[feature(**invalid)]))


@pytest.mark.parametrize("states,expected",[
    ([], "ci"),(["SUCCESS","IN_PROGRESS"],"ci"),(["FAILURE","SUCCESS"],"failed"),
    (["SUCCESS","SKIPPED"],"passed"),(["SKIPPED"],"ci")])
def test_ci(states,expected):
    info=dict(headRefOid="abc",baseRefName="main",statusCheckRollup=[dict(name="test",conclusion=s) for s in states])
    assert gd.check_results(dict(head="abc"),info)[0]==expected
    assert gd.check_results(dict(head="other"),info)==("stale",[])


def test_router_with_real_git_and_pytest(tmp_path,monkeypatch):
    monkeypatch.setattr(gd,"DATA",tmp_path)
    repo=tmp_path/"repo"
    repo.mkdir()
    box=gd.Sandbox(repo)
    box.initialize()
    for directory in ("backend","tests"):
        (repo/directory).mkdir()
    (repo/"backend/sample.py").write_text("def valid(s):\n    return True\n")
    (repo/"tests/test_sample.py").write_text("from backend.sample import valid\n\ndef test_old():\n    assert valid('a')\n")
    for target in ("test_agent_routes","test_sandbox_flow"):
        (repo/f"tests/{target}.py").write_text("def test_ok():\n    assert True\n")
    box.git("add",".")
    box.git("commit","-m","baseline")
    monkeypatch.setattr(gd,"checkout",lambda job:box)
    change=gd.Change(title="increment",features=[feature()])
    job=dict(id="123abc",base=box.git("rev-parse","HEAD"),nodes=gd.plan(change),events=[])
    responses=iter([
        dict(code="def test_compat_existing():\n    assert False\ndef test_new_behavior():\n    assert not valid('')"),
        dict(code="def test_compat_existing():\n    assert valid('a')\ndef test_new_behavior():\n    assert not valid('')"),
        dict(edits=[dict(path="backend/sample.py",before="return True",after="return bool(s)")])])
    monkeypatch.setattr(gd,"model",lambda *args:next(responses))
    gd.run(job)
    stored=json.loads((tmp_path/job["id"]/"run.json").read_text(encoding="utf8"))
    assert stored["status"]=="verified",stored["events"][-1]
    assert [e["passed"] for e in stored["events"] if e["action"]=="compatibility"]==[False,True]
    assert box.git("rev-list","--count",job["base"]+"..HEAD")=="2"
    box.git("commit","--allow-empty","-m","stale")
    with pytest.raises(ValueError,match="变化"):
        gd.publish(job,box)


@pytest.mark.parametrize("events", [[], [{"action":"Gate","commit":"old"}], [{"action":"commit","commit":"new"}]])
def test_publish_requires_matching_gate_before_network(events):
    with pytest.raises(ValueError,match="审查证据"):
        gd.publish(dict(events=events,head="new"),None)


def test_branch_validation_and_custom_targets():
    valid = gd.Change(
        title="multi-branch",
        base_branch="feat/studio-git-router",
        target_branch="release/v2",
        features=[feature()],
    )
    assert len(gd.plan(valid)) == 1
    for bad_branch in ("../main", "main..dev", "feat//x", "feat.lock", ""):
        with pytest.raises(ValueError):
            gd.plan(gd.Change(title="invalid", base_branch=bad_branch, features=[feature()]))
    with pytest.raises(ValueError):
        gd.plan(gd.Change(title="invalid-target", target_branch="bad..target", features=[feature()]))


def test_check_results_uses_custom_target_branch():
    job = dict(head="abc", base_branch="feat/dev", target_branch="release/v2")
    ok_info = dict(headRefOid="abc", baseRefName="release/v2", statusCheckRollup=[dict(name="test", conclusion="SUCCESS")])
    wrong_base = dict(headRefOid="abc", baseRefName="main", statusCheckRollup=[dict(name="test", conclusion="SUCCESS")])
    assert gd.check_results(job, ok_info)[0] == "passed"
    assert gd.check_results(job, wrong_base) == ("stale", [])


def test_checkout_and_publish_non_main_branch(tmp_path, monkeypatch):
    bare = tmp_path / "remote.git"
    gd.command(tmp_path, "git", "init", "--bare", str(bare))
    src = tmp_path / "upstream"
    src.mkdir()
    src_box = gd.Sandbox(src)
    src_box.initialize()
    (src / "backend").mkdir()
    (src / "tests").mkdir()
    (src / "backend/sample.py").write_text("def valid(s):\n    return True\n", encoding="utf8")
    (src / "tests/test_sample.py").write_text("def test_ok():\n    assert True\n", encoding="utf8")
    src_box.git("add", ".")
    src_box.git("commit", "-m", "init-main")
    src_box.git("checkout", "-b", "feat/demo")
    (src / "backend/sample.py").write_text("def valid(s):\n    return len(s) > 0\n", encoding="utf8")
    src_box.git("add", ".")
    feat_sha = src_box.commit("feature-base")
    src_box.git("remote", "add", "origin", str(bare))
    gd.command(src, "git", "push", "origin", "feat/demo")

    monkeypatch.setattr(gd, "ROOT", src)
    monkeypatch.setattr(gd, "DATA", tmp_path / "delivery-data")
    monkeypatch.setattr(gd, "binding", lambda: "https://github.com/org/repo")

    real_cmd = gd.command
    gh_calls = []

    def fake_command(folder, *args, **kwargs):
        if args and args[0] == "gh":
            gh_calls.append(args)
            return 0, "https://github.com/org/repo/pull/99"
        rewritten = tuple(str(bare) if a == "https://github.com/org/repo.git" else a for a in args)
        return real_cmd(folder, *rewritten, **kwargs)

    monkeypatch.setattr(gd, "command", fake_command)

    orig_git = gd.Sandbox.git

    def wrapped_sandbox_git(self, *args, **kwargs):
        if args == ("remote", "get-url", "--push", "origin"):
            return "https://github.com/org/repo.git"
        rewritten = tuple(str(bare) if a == "https://github.com/org/repo.git" else a for a in args)
        return orig_git(self, *rewritten, **kwargs)

    monkeypatch.setattr(gd.Sandbox, "git", wrapped_sandbox_git)

    job = dict(
        id="beefcafe1234",
        remote="https://github.com/org/repo",
        branch="studio/beefcafe1234",
        base_branch="feat/demo",
        target_branch="release/v2",
        title="non-main delivery",
        nodes=gd.plan(gd.Change(title="non-main", base_branch="feat/demo", target_branch="release/v2", features=[feature()])),
        events=[],
    )
    box = gd.checkout(job)
    assert job["base"] == feat_sha
    assert box.git("rev-parse", "HEAD") == feat_sha

    (box.root / "backend/sample.py").write_text("def valid(s):\n    return bool(s and s.strip())\n", encoding="utf8")
    head = gd.commit(box, ["backend/sample.py"], "fix: strip")
    job["head"] = head
    gd.record(job, "Gate", "回归通过", commit=head, diff="stat")

    gd.publish(job, box)
    assert job["pr"] == "https://github.com/org/repo/pull/99"
    assert gh_calls and "--base" in gh_calls[0]
    assert gh_calls[0][gh_calls[0].index("--base") + 1] == "release/v2"
    assert real_cmd(bare, "git", "rev-parse", "refs/heads/studio/beefcafe1234")[1] == head

    # Advancing remote base branch blocks duplicate publish with stale base
    (src / "backend/sample.py").write_text("def valid(s):\n    return False\n", encoding="utf8")
    src_box.commit("upstream-moved")
    gd.command(src, "git", "push", "origin", "feat/demo")
    job["events"][-1] = {"action": "Gate", "commit": head}
    with pytest.raises(ValueError, match="远端基线"):
        gd.publish(job, box)


def test_definition_reports_git_delivery_capability(monkeypatch):
    from backend.studio.api import definitions

    monkeypatch.delenv("STUDIO_CHAT_ENABLED", raising=False)
    monkeypatch.delenv("STUDIO_CHAT_SANDBOX", raising=False)
    assert definitions()["capabilities"]["git_delivery"] is False

    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    assert definitions()["capabilities"]["git_delivery"] is True

    monkeypatch.delenv("STUDIO_CHAT_ENABLED", raising=False)
    monkeypatch.setenv("STUDIO_CHAT_SANDBOX", "1")
    assert definitions()["capabilities"]["git_delivery"] is True


def test_resume_blocked_job_preserves_frozen_test_and_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(gd, "DATA", tmp_path)
    key = "abc123def456"
    repo = tmp_path / key / "repo"
    repo.mkdir(parents=True)
    box = gd.Sandbox(repo)
    box.initialize()
    (repo / "backend").mkdir()
    (repo / "tests").mkdir()
    (repo / "backend/sample.py").write_text("def valid(s):\n    return True\n", encoding="utf8")
    (repo / "tests/test_sample.py").write_text(
        "from backend.sample import valid\n\ndef test_old():\n    assert valid('a')\n", encoding="utf8"
    )
    for target in ("test_agent_routes", "test_sandbox_flow"):
        (repo / f"tests/{target}.py").write_text("def test_ok():\n    assert True\n", encoding="utf8")
    box.git("add", ".")
    base_sha = box.commit("baseline")

    monkeypatch.setattr(gd, "checkout", lambda job: gd.Sandbox(tmp_path / job["id"] / "repo"))
    change = gd.Change(title="resume test", features=[feature()])
    job = dict(
        id=key,
        created="2026-12-18T00:00:00+00:00",
        remote="https://github.com/org/repo",
        branch="studio/" + key,
        base_branch="main",
        target_branch="main",
        base=base_sha,
        nodes=gd.plan(change),
        events=[],
    )

    fail_responses = iter([
        dict(code="def test_compat_existing():\n    assert valid('a')\ndef test_new_behavior():\n    assert not valid('')"),
        dict(edits=[dict(path="backend/sample.py", before="return True", after="return True  # fail1")]),
        dict(edits=[dict(path="backend/sample.py", before="return True  # fail1", after="return True  # fail2")]),
        dict(edits=[dict(path="backend/sample.py", before="return True  # fail2", after="return True  # fail3")]),
    ])
    monkeypatch.setattr(gd, "model", lambda *args: next(fail_responses))
    gd.run(job)
    assert job["status"] == "blocked"
    frozen_test_commit = job["nodes"][0]["test_commit"]
    assert frozen_test_commit

    dirty_scratch = repo / "dirty_leftover.py"
    dirty_scratch.write_text("broken = True\n", encoding="utf8")

    resume_roles = []

    def resume_model(_job, _node, role, _prompt, _ctx):
        resume_roles.append(role)
        return dict(edits=[dict(path="backend/sample.py", before="return True", after="return bool(s)")])

    monkeypatch.setattr(gd, "model", resume_model)
    gd.resume_run(job, note="空字符串应当返回 False", extra_attempts=2)

    assert not dirty_scratch.exists()
    assert job["status"] == "verified", job["events"][-1]
    assert resume_roles == ["DEV Agent"]
    assert job["nodes"][0]["test_commit"] == frozen_test_commit
    assert any(e["action"] == "人工批注" and "空字符串" in e["reason"] for e in job["events"])


def test_rebase_updates_base_and_handles_conflict(tmp_path, monkeypatch):
    monkeypatch.setattr(gd, "DATA", tmp_path)
    bare = tmp_path / "origin.git"
    gd.command(tmp_path, "git", "init", "--bare", str(bare))

    src = tmp_path / "upstream"
    src.mkdir()
    src_box = gd.Sandbox(src)
    src_box.initialize()
    (src / "backend").mkdir()
    (src / "tests").mkdir()
    (src / "backend/sample.py").write_text("def valid(s):\n    return True\n", encoding="utf8")
    (src / "backend/other.py").write_text("VALUE = 1\n", encoding="utf8")
    (src / "tests/test_sample.py").write_text(
        "from backend.sample import valid\n\ndef test_old():\n    assert valid('a')\n", encoding="utf8"
    )
    for target in ("test_agent_routes", "test_sandbox_flow"):
        (src / f"tests/{target}.py").write_text("def test_ok():\n    assert True\n", encoding="utf8")
    src_box.git("add", ".")
    base_sha = src_box.commit("init")
    src_box.git("remote", "add", "origin", str(bare))
    gd.command(src, "git", "push", "origin", "main")

    key = "112233445566"
    work = tmp_path / key / "repo"
    gd.command(tmp_path, "git", "clone", "-b", "main", str(bare), str(work))
    box = gd.Sandbox(work)
    box.git("checkout", "-b", "studio/" + key)
    (work / "backend/sample.py").write_text("def valid(s):\n    return bool(s)\n", encoding="utf8")
    (work / "tests/test_sample.py").write_text(
        "from backend.sample import valid\n\ndef test_old():\n    assert valid('a') and not valid('')\n", encoding="utf8"
    )
    box.git("add", ".")
    feat_head = box.commit("feat: validate non-empty")

    (src / "backend/other.py").write_text("VALUE = 2\n", encoding="utf8")
    new_main = src_box.commit("upstream: non-conflicting change")
    gd.command(src, "git", "push", "origin", "main")

    job = dict(
        id=key,
        created="2026-12-18T00:00:00+00:00",
        remote="https://github.com/org/repo",
        branch="studio/" + key,
        base_branch="main",
        target_branch="main",
        base=base_sha,
        head=feat_head,
        status="verified",
        title="rebase test",
        nodes=gd.plan(gd.Change(title="rebase test", features=[feature()])),
        events=[],
    )
    res = gd.rebase_job(job, box)
    assert res["status"] == "verified"
    assert res["base"] == new_main
    assert res["head"] != feat_head
    assert gd._is_ancestor(box, new_main)

    # Conflicting upstream change aborts cleanly and reports conflict files
    (src / "backend/sample.py").write_text("def valid(s):\n    return s is not None\n", encoding="utf8")
    src_box.commit("upstream: conflicting change")
    gd.command(src, "git", "push", "origin", "main")

    with pytest.raises(ValueError, match="冲突"):
        gd.rebase_job(job, box)
    assert job["status"] == "blocked"
    assert not (work / ".git/rebase-merge").exists()
    assert job["events"][-1]["action"] == "变基冲突"
    assert "backend/sample.py" in job["events"][-1]["conflicts"]


def test_fix_ci_and_update_existing_pr_and_merge(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(gd, "DATA", tmp_path)
    bare = tmp_path / "origin.git"
    gd.command(tmp_path, "git", "init", "--bare", str(bare))

    key = "aabbccddeeff"
    repo = tmp_path / key / "repo"
    repo.mkdir(parents=True)
    box = gd.Sandbox(repo)
    box.initialize()
    (repo / "backend").mkdir()
    (repo / "tests").mkdir()
    (repo / "backend/sample.py").write_text("def valid(s):\n    return True\n", encoding="utf8")
    (repo / "tests/test_sample.py").write_text(
        "from backend.sample import valid\n\ndef test_old():\n    assert valid('a') and not valid('')\n", encoding="utf8"
    )
    for target in ("test_agent_routes", "test_sandbox_flow"):
        (repo / f"tests/{target}.py").write_text("def test_ok():\n    assert True\n", encoding="utf8")
    box.git("add", ".")
    base_sha = box.commit("init")
    box.git("remote", "add", "origin", str(bare))
    gd.command(repo, "git", "push", "origin", "main")

    box.git("checkout", "-b", "studio/" + key)
    (repo / "backend/sample.py").write_text("def valid(s):\n    return s != 'x'\n", encoding="utf8")
    bad_head = box.commit("buggy fix")

    job = dict(
        id=key,
        created="2026-12-18T00:00:00+00:00",
        remote="https://github.com/org/repo",
        branch="studio/" + key,
        base_branch="main",
        target_branch="main",
        base=base_sha,
        head=bad_head,
        pr="https://github.com/org/repo/pull/77",
        status="failed",
        title="ci fix test",
        checks=[dict(name="test", state="FAILURE", url="https://github.com/org/repo/actions/runs/98765/job/1")],
        nodes=gd.plan(gd.Change(title="ci fix test", features=[feature()])),
        events=[],
    )
    gd.save(job)

    monkeypatch.setattr(gd, "ROOT", repo)
    monkeypatch.setattr(gd, "binding", lambda: "https://github.com/org/repo")
    real_cmd = gd.command
    gh_calls = []

    def fake_command(folder, *args, **kwargs):
        if args and args[0] == "gh":
            gh_calls.append(args)
            if args[:2] == ("gh", "run"):
                return 0, "AssertionError: blank must fail"
            if args[:2] == ("gh", "pr") and "merge" in args:
                return 0, "merged"
            raise AssertionError(f"Unexpected gh command: {args}")
        return real_cmd(folder, *args, **kwargs)

    monkeypatch.setattr(gd, "command", fake_command)
    orig_git = gd.Sandbox.git
    monkeypatch.setattr(
        gd.Sandbox,
        "git",
        lambda self, *args, **kw: "https://github.com/org/repo.git"
        if args == ("remote", "get-url", "--push", "origin")
        else orig_git(self, *args, **kw),
    )
    monkeypatch.setattr(
        gd,
        "model",
        lambda *args: dict(edits=[dict(path="backend/sample.py", before="return s != 'x'", after="return bool(s)")]),
    )

    gd.fix_ci_run(job, note="修复空串判断")
    assert job["status"] == "verified"
    assert job["head"] != bad_head
    assert any(e["action"] == "CI 诊断" and "AssertionError: blank must fail" in e["log"] for e in job["events"])

    gd.publish(job, box)
    assert job["status"] == "ci"
    assert any(e["action"] == "PR 更新" for e in job["events"])
    assert not any("create" in c for c in gh_calls)
    assert real_cmd(bare, "git", "rev-parse", f"refs/heads/studio/{key}")[1] == job["head"]

    app = FastAPI()
    app.include_router(gd.delivery_router())
    with TestClient(app) as client:
        assert (
            client.post(
                f"/git-delivery/{key}/merge?head={job['head']}",
                headers={"x-studio-intent": "approve-merge"},
            ).status_code
            == 409
        )
        job["status"] = "passed"
        gd.save(job)
        merged = client.post(
            f"/git-delivery/{key}/merge?head={job['head']}",
            headers={"x-studio-intent": "approve-merge"},
        )
        assert merged.status_code == 200, merged.text
        assert merged.json()["status"] == "merged"
        assert any("merge" in c and "--squash" in c for c in gh_calls)


def test_cleanup_repo_keeps_evidence_and_prunes_old(tmp_path, monkeypatch):
    import os
    import stat
    from datetime import datetime, timedelta, timezone
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(gd, "DATA", tmp_path)
    old_key = "001122334455"
    new_key = "667788990011"

    for key, age_days, status in ((old_key, 10, "merged"), (new_key, 0, "blocked")):
        repo = tmp_path / key / "repo"
        pack = repo / ".git/objects/pack"
        pack.mkdir(parents=True)
        idx = pack / "sample.idx"
        idx.write_text("ro", encoding="utf8")
        os.chmod(idx, stat.S_IREAD)
        created = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat()
        gd.save(dict(id=key, created=created, status=status, events=[], nodes=[], title=key))

    pruned = gd.prune_old_repos(keep_days=7)
    assert pruned == [old_key]
    assert not (tmp_path / old_key / "repo").exists()
    assert (tmp_path / old_key / "run.json").exists()
    assert (tmp_path / new_key / "repo").exists()

    monkeypatch.setenv("STUDIO_GIT_MAX_CONCURRENT", "1")
    ev = gd._claim_slot(new_key)
    try:
        app = FastAPI()
        app.include_router(gd.delivery_router())
        with TestClient(app) as client:
            assert (
                client.delete(
                    f"/git-delivery/{new_key}",
                    headers={"x-studio-intent": "cleanup-run"},
                ).status_code
                == 409
            )
            with pytest.raises(gd.HTTPException) as exc:
                gd._claim_slot(old_key)
            assert exc.value.status_code == 409
            cancel_resp = client.post(
                f"/git-delivery/{new_key}/cancel",
                headers={"x-studio-intent": "cancel-run"},
            )
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["status"] == "cancelling"
            assert ev.is_set()
    finally:
        gd._release_slot(new_key)

    app = FastAPI()
    app.include_router(gd.delivery_router())
    with TestClient(app) as client:
        res = client.delete(
            f"/git-delivery/{new_key}?keep_evidence=true",
            headers={"x-studio-intent": "cleanup-run"},
        )
        assert res.status_code == 200
        assert not (tmp_path / new_key / "repo").exists()
        assert (tmp_path / new_key / "run.json").exists()
        res_full = client.delete(
            f"/git-delivery/{new_key}?keep_evidence=false",
            headers={"x-studio-intent": "cleanup-run"},
        )
        assert res_full.status_code == 200
        assert not (tmp_path / new_key).exists()
