"""Cross-check the exported SE Studio run records against sky-takeout. Read-only, offline."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile


RECORDS = Path(__file__).resolve().parents[1] / "送审" / "苍穹外卖"
TAGS = ["v1.0", "v1.1", "v1.2", "v1.3", "v1.3.1"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_files(release, read, *, checkout=False):
    """Compare the public LF Git blobs and the original CRLF delivery, without trimming whitespace."""
    blobs, workspace = release["git_files_sha256"], release["files_sha256"]
    require(blobs and blobs.keys() == workspace.keys(), f"{release['tag']}: file lists differ")
    for name, expected in blobs.items():
        data = read(name)
        # A GitHub ZIP uses LF. A Windows checkout may use CRLF.
        lf = data.replace(b"\r\n", b"\n") if checkout else data
        error = "current file differs" if checkout else "file hashes differ"
        require(digest(lf) == expected and digest(lf.replace(b"\n", b"\r\n")) == workspace[name],
                f"{release['tag']}: {error}: {name}")


def check_snapshot(root, release):
    def read(name):
        path = (root / name).resolve()
        require(path.is_relative_to(root), f"Invalid file path: {name}")
        return path.read_bytes()

    check_files(release, read, checkout=True)


def check_git(root, runs, releases, events):
    # Read the original commit graph only. Later README and evidence commits are out of scope.
    graph = {}
    log = git(root, "log", "--format=%H%x09%P%x09%s", TAGS[-1])
    for line in log.decode().splitlines():
        sha, parents, subject = line.split("\t", 2)
        graph[sha] = (parents.split(), subject)

    def ancestors(sha):
        seen, pending = set(), [sha]
        while pending:
            node = pending.pop()
            if node not in seen:
                seen.add(node)
                pending.extend(graph[node][0])
        return seen

    markers = {sha for sha, (_, msg) in graph.items() if msg.startswith("Verified workstream ")}
    require(markers == {e["commit"] for e in events} and len(markers) == len(events),
            "Git workstream commits and Studio verification events differ")
    previous = set()
    for run, release in zip(runs, releases):
        tag = run["tag"]
        sha = git(root, "rev-parse", f"refs/tags/{tag}^{{commit}}").decode().strip()
        require(sha == release["commit_sha"], f"{tag}: tag points to another commit")
        tree = git(root, "rev-parse", f"{sha}^{{tree}}").decode().strip()
        require(tree == release["tree"], f"{tag}: Git tree differs")
        current = ancestors(sha)
        require(previous < current and run["base_commit"] in current, f"{tag}: wrong lineage")
        batch = current - previous
        previous = current
        for event in (e for e in events if e["tag"] == tag):
            key = event["commit"]
            subject = f"Verified workstream {event['lane']} [{event['revision']}]"
            require(key in batch and graph[key] == ([event["rollback"]], subject),
                    f"{tag}: incorrect workstream, parent or revision for {key}")
        for lane, merge in run["merged_commits"].items():
            require(merge in batch and graph[merge][0][1:] == [run["report"]["proofs"][lane]],
                    f"{tag}/{lane}: merge does not include the verified commit as second parent")

        # Local core.autocrlf must not affect the bytes used to check the tag.
        raw = git(root, "-c", "core.autocrlf=false", "archive", "--format=zip", sha)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = {p for p in archive.namelist() if not p.endswith("/")}
            require(names == release["git_files_sha256"].keys(), f"{tag}: file list differs")
            check_files(release, archive.read)
        print(f"{tag}  {run['run_id']}  {sha[:12]}  {len(names)} files  OK")
    print(f"Git: {len(markers)} verified workstream commits matched across {len(runs)} releases.")


def verify(root, snapshot_only):
    studio = load(RECORDS / "workflow-runs.json")
    project = load(root / "PROVENANCE.json")
    versions = load(root / "docs" / "versions.json")
    runs, releases = studio["runs"], project["releases"]
    require(studio["generator"] == project["generated_by"] == "SE Studio", "Generator mismatch")
    for field in ("generator_repository", "output_repository"):
        require(studio[field] == project[field], f"Repository mismatch: {field}")
    for source in (runs, releases):
        require([r["tag"] for r in source] == TAGS, "Missing or unexpected delivery tag")
    with (RECORDS / "verified-workstreams.csv").open(encoding="utf-8-sig", newline="") as stream:
        events = list(csv.DictReader(stream))
    require(len({e["verified_seq"] for e in events}) == len(events), "Duplicate event numbers")
    require({e["tag"] for e in events} == set(TAGS), "Unexpected event tags")

    parent_id = parent_commit = None
    for run, release in zip(runs, releases):
        tag = run["tag"]
        final, report, summary = run["integration_done"], run["report"], versions[tag]
        for field in ("run_id", "plan_id", "execution_plan_id"):
            require(run[field] == release[field], f"{tag}: {field} mismatch")
        require(run["run_id"] == summary["run"] and run["parent_run_id"] == parent_id,
                f"{tag}: run lineage mismatch")
        if parent_commit:
            require(run["base_commit"] == parent_commit, f"{tag}: wrong baseline")
        require(final["passed"] and report["passed"] and summary["success"]
                and final["seq"] == release["integration_event_seq"]
                and final["commit_sha"] == report["commit_sha"] == release["commit_sha"] == summary["commit"]
                and report["evidence_id"] == release["evidence_id"] == summary["evidence_id"],
                f"{tag}: acceptance records differ")
        for key in ("passed", "failed", "skipped"):
            require(report["test_summary"][key] == summary[key], f"{tag}: test totals differ")

        selected = [e for e in events if e["tag"] == tag]
        require(len(selected) == run["verified_event_count"], f"{tag}: event count mismatch")
        proofs, merged = report["proofs"], run["merged_commits"]
        carried = set(run["reused"]) if parent_id else {"WP1"}
        require(set(proofs) == set(run["workstreams"]) == set(merged) | carried
                and not (set(merged) & carried) and len(proofs) == summary["work_packages"],
                f"{tag}: inconsistent work packages")
        latest = {}
        for event in sorted(selected, key=lambda e: int(e["verified_seq"])):
            require(event["run_id"] == run["run_id"]
                    and 0 < int(event["review_seq"]) < int(event["verified_seq"]) < final["seq"],
                    f"{tag}: inconsistent event sequence")
            latest[event["lane"]] = event["commit"]
        require(latest == {lane: proofs[lane] for lane in merged}
                and all(proofs[lane] == run["base_commit"] for lane in carried),
                f"{tag}: work package records differ")
        parent_id, parent_commit = run["run_id"], report["commit_sha"]

    check_snapshot(root, releases[-1])
    print(f"Snapshot: {len(releases[-1]['files_sha256'])} delivered files match {TAGS[-1]}.")
    if snapshot_only:
        print("Snapshot only. No Git history checked.")
    else:
        check_git(root, runs, releases, events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Local sky-takeout repository or extracted main ZIP")
    parser.add_argument("--snapshot", action="store_true", help="Compare records and current files without Git")
    args = parser.parse_args()
    try:
        verify(args.project.resolve(), args.snapshot)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        sys.exit(f"Verification failed: {exc}")
