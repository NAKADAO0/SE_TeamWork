"""Git remote binding and verified release publishing for generated Studio workspaces."""
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .sandbox import clean_env

_HTTPS_REMOTE = re.compile(r"^https://[A-Za-z0-9._-]+(?::\d+)?/[A-Za-z0-9._/-]+(?:\.git)?$")
_SSH_REMOTE = re.compile(r"^(?:ssh://)?git@[A-Za-z0-9._-]+(?::\d+)?[:/][A-Za-z0-9._/-]+(?:\.git)?$")
_BRANCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_TAG_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_GITHUB_HTTPS = re.compile(r"^https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?$")
_GITHUB_SSH = re.compile(r"^(?:ssh://)?git@github\.com(?::\d+)?[:/]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?$")


def _local_repo_path(candidate: str) -> Path | None:
    if candidate.startswith("file://"):
        parsed = urlsplit(candidate)
        if parsed.netloc not in ("", "localhost"):
            return None
        path_text = url2pathname(parsed.path)
        return Path(path_text)
    return Path(candidate)


def _is_git_repo_dir(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return (
        resolved.is_dir()
        and (resolved / "HEAD").is_file()
        and (resolved / "objects").is_dir()
    )


def validate_remote_url(url: str) -> str:
    """Validate an HTTPS, SSH, or existing local Git/bare repository remote."""
    raw = (url or "").strip()
    if (
        not raw
        or raw.startswith("-")
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw)
        or re.search(r"\s", raw)
    ):
        raise ValueError("Git 远端地址格式无效，禁止包含空白、控制字符或前缀短横线")

    if raw.startswith("https://"):
        authority = raw[len("https://"):].split("/", 1)[0]
        if "@" in authority:
            raise ValueError("禁止在 HTTPS 远端地址中内嵌用户名、密码或令牌")
        if not _HTTPS_REMOTE.fullmatch(raw) or ".." in raw.split("://", 1)[1].split("/"):
            raise ValueError("仅支持标准无凭据的 HTTPS Git 地址")
        return raw

    if raw.startswith(("ssh://", "git@")):
        if not _SSH_REMOTE.fullmatch(raw) or ".." in re.split(r"[:/]", raw):
            raise ValueError("SSH Git 远端地址格式无效")
        return raw

    if "://" in raw and not raw.startswith("file://"):
        raise ValueError("不支持的 Git 远端协议，请使用 HTTPS、SSH 或本地裸仓库路径")

    local_path = _local_repo_path(raw)
    if local_path and _is_git_repo_dir(local_path):
        return raw if raw.startswith("file://") else str(local_path.resolve())
    raise ValueError("Git 远端地址无效，或指向的本地 Git/bare 仓库不存在")


def validate_branch_name(name: str) -> str:
    """Validate a safe Git branch name without path traversal or ref edge cases."""
    branch = (name or "").strip()
    if (
        not _BRANCH_NAME.fullmatch(branch)
        or ".." in branch
        or "//" in branch
        or branch.endswith(("/", ".", ".lock"))
        or any(part in ("", ".", "..") or part.endswith(".lock") for part in branch.split("/"))
    ):
        raise ValueError(f"Git 分支名无效：{name!r}")
    return branch


def validate_tag_name(name: str) -> str:
    """Validate a safe Git tag name."""
    tag = (name or "").strip()
    if (
        not _TAG_NAME.fullmatch(tag)
        or ".." in tag
        or tag.endswith((".", ".lock"))
    ):
        raise ValueError(f"Git 标签名无效：{name!r}")
    return tag


def parse_github_repo(remote: str) -> str | None:
    """Extract owner/repo when remote points to github.com; return None otherwise."""
    raw = (remote or "").strip()
    match = _GITHUB_HTTPS.fullmatch(raw) or _GITHUB_SSH.fullmatch(raw)
    return match.group(1) if match else None


def _run_git(cwd: Path, *args: str, network: bool = False, timeout: int = 120) -> str:
    proc = subprocess.run(
        ["git", "-c", f"core.hooksPath={os.devnull}", *args],
        cwd=str(Path(cwd).resolve()),
        capture_output=True,
        encoding="utf8",
        errors="replace",
        timeout=timeout,
        env=None if network else clean_env(),
    )
    if proc.returncode:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(detail[-1300:] or f"git 命令退出码 {proc.returncode}")
    return proc.stdout.strip()


def _run_command(cwd: Path, *args: str, timeout: int = 120) -> str:
    proc = subprocess.run(
        list(args),
        cwd=str(Path(cwd).resolve()),
        capture_output=True,
        encoding="utf8",
        errors="replace",
        timeout=timeout,
        env=None,
    )
    if proc.returncode:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(detail[-1300:] or f"命令退出码 {proc.returncode}")
    return proc.stdout.strip()


def _same_remote(actual: str, expected: str) -> bool:
    a, e = actual.strip(), expected.strip()
    if a == e:
        return True
    la, le = _local_repo_path(a), _local_repo_path(e)
    if la and le and "://" not in a and "://" not in e:
        try:
            return la.resolve() == le.resolve()
        except OSError:
            return False
    return False


def workspace_git_status(state: dict, execution: dict | None, workspace) -> dict:
    """Summarize remote binding, local HEAD verification match, and past Git releases."""
    raw = dict(state.get("git_delivery") or {})
    config = (
        {
            key: raw[key]
            for key in ("remote", "base_branch", "branch_prefix", "updated_at")
            if key in raw
        }
        if raw.get("remote")
        else None
    )
    releases = list(raw.get("releases") or [])
    head = None
    dirty = False
    origin_url = None
    if workspace and (workspace.root / ".git").exists():
        head = workspace.git("rev-parse", "HEAD", check=False) or None
        dirty = bool(workspace.git("status", "--porcelain", check=False))
        origin_url = workspace.git("remote", "get-url", "origin", check=False) or None

    report = (execution or {}).get("report") or {}
    verified_commit = (
        report.get("commit_sha")
        if (execution or {}).get("status") == "complete" and report.get("passed")
        else None
    )
    remote_synced = bool(config and (origin_url is None or _same_remote(origin_url, config["remote"])))
    ready_to_publish = bool(
        config
        and verified_commit
        and head == verified_commit
        and not dirty
        and origin_url
        and remote_synced
    )
    return dict(
        configured=bool(config),
        head=head,
        dirty=dirty,
        origin_url=origin_url,
        verified_commit=verified_commit,
        ready_to_publish=ready_to_publish,
        config=config,
        releases=releases,
    )


def bind_workspace_remote(
    workspace,
    remote: str,
    base_branch: str = "main",
    branch_prefix: str = "studio/release",
) -> dict:
    """Validate and bind the workspace origin remote and branch settings."""
    clean_remote = validate_remote_url(remote)
    clean_base = validate_branch_name(base_branch)
    clean_prefix = validate_branch_name(branch_prefix)
    if workspace and (workspace.root / ".git").exists():
        remotes = set(workspace.git("remote").splitlines())
        if "origin" in remotes:
            workspace.git("remote", "set-url", "origin", clean_remote)
        else:
            workspace.git("remote", "add", "origin", clean_remote)
    return dict(
        remote=clean_remote,
        base_branch=clean_base,
        branch_prefix=clean_prefix,
        updated_at=datetime.now(timezone.utc).isoformat(),
    )


def publish_workspace_commit(
    state: dict,
    workspace,
    commit_sha: str,
    *,
    branch: str | None = None,
    tag: str | None = None,
    create_pr: bool = False,
    pr_title: str | None = None,
    note: str = "",
    publisher: str = "local",
    release_manifest: dict | None = None,
    release_digest: str | None = None,
) -> dict:
    """Push a verified HEAD commit (and optional tag / PR) to the bound origin remote."""
    cfg = state.get("git_delivery") or {}
    if not cfg.get("remote"):
        raise ValueError("请先绑定 Git 远端仓库")

    remote = validate_remote_url(cfg["remote"])
    base_branch = validate_branch_name(cfg.get("base_branch") or "main")
    branch_prefix = validate_branch_name(cfg.get("branch_prefix") or "studio/release")

    if not workspace or not (workspace.root / ".git").exists():
        raise ValueError("工作区尚未初始化 Git 仓库")

    try:
        actual_origin = _run_git(workspace.root, "remote", "get-url", "--push", "origin")
    except RuntimeError as exc:
        raise ValueError("工作区尚未绑定 origin 远端，请重新绑定 Git 仓库") from exc
    if not _same_remote(actual_origin, remote):
        raise ValueError("工作区 origin 与已绑定远端配置不一致，请重新绑定 Git 仓库")

    if workspace.git("rev-parse", "HEAD") != commit_sha or workspace.git("status", "--porcelain"):
        raise ValueError("本地工作区或提交已变化，请重新完成验证后发布")

    default_branch = f"{branch_prefix}/{state['id'].lower()}-v{state.get('version', 1)}"
    target_branch = validate_branch_name(branch.strip() if branch and branch.strip() else default_branch)
    target_tag = validate_tag_name(tag) if tag and tag.strip() else None

    github_repo = parse_github_repo(remote) if create_pr else None
    if create_pr and not github_repo:
        raise ValueError("自动创建 PR 仅支持 GitHub 仓库")

    _run_git(workspace.root, "push", "origin", f"HEAD:refs/heads/{target_branch}", network=True)
    if target_tag:
        _run_git(workspace.root, "push", "origin", f"{commit_sha}:refs/tags/{target_tag}", network=True)

    manifest_digest = (release_manifest or {}).get("manifest_digest")
    delivery_mode = (release_manifest or {}).get("delivery_mode")
    packaging_required = list((release_manifest or {}).get("platform_packaging_required") or [])

    pr_url = None
    if create_pr:
        product = (state.get("spec") or {}).get("product") or state["id"]
        title = (pr_title or "").strip() or f"{product} v{state.get('version', 1)} ({target_branch})"
        body_lines = [f"由 SE Studio 从已验证提交 `{commit_sha[:10]}` 发布。"]
        if release_digest:
            body_lines.append(f"候选包 SHA-256：`{release_digest}`")
        if manifest_digest:
            body_lines.append(f"交付清单摘要：`{manifest_digest}`")
        if delivery_mode:
            body_lines.append(f"交付模式：`{delivery_mode}`")
        if packaging_required:
            items = "、".join(p.get("component_id", "?") for p in packaging_required)
            body_lines.append(f"仍需平台侧打包的组件：{items}")
        if note and note.strip():
            body_lines.append(f"发布说明：{note.strip()}")
        out = _run_command(
            workspace.root,
            "gh",
            "pr",
            "create",
            "--repo",
            github_repo,
            "--head",
            target_branch,
            "--base",
            base_branch,
            "--title",
            title[:120],
            "--body",
            "\n\n".join(body_lines),
        )
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        pr_url = lines[-1] if lines else None

    return dict(
        commit_sha=commit_sha,
        branch=target_branch,
        tag=target_tag,
        base_branch=base_branch,
        remote=remote,
        pr=pr_url,
        published_at=datetime.now(timezone.utc).isoformat(),
        publisher=(publisher or "local").strip() or "local",
        note=(note or "").strip(),
        delivery_mode=delivery_mode,
        release_digest=release_digest,
        manifest_digest=manifest_digest,
        platform_packaging_required=packaging_required,
    )
