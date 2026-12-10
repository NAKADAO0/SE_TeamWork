"""Immutable Windows candidate archives and commit-bound release approval."""
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def approved_commit(review, commit):
    current = review.get("current") or {}
    if (review.get("downstream_ready") and current.get("mode") == "live"
            and current.get("status") == "approved" and current.get("commit_sha") == commit):
        return current.get("decision")
    return None


def candidate_archive(directory, workspace, report):
    commit = report["commit_sha"]
    exe = report["exe"]
    key = hashlib.sha256(f"{commit}:{exe['sha256']}".encode()).hexdigest()
    target = Path(directory) / f"{key}.zip"
    if not target.exists():
        def verified_source():
            return (workspace.git("rev-parse", "HEAD") == commit
                    and not workspace.git("status", "--porcelain", "--untracked-files=no"))

        if not verified_source():
            raise ValueError("工作区与已验证提交不一致，请重新执行验证")
        data = workspace.archive(exe=exe)
        if not verified_source():
            raise ValueError("归档时工作区发生变化，请重新验证")
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        try:
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass
        finally:
            temporary.unlink()
    return target.read_bytes()
