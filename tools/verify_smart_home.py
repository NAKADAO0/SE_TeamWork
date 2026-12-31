"""Verify the published Studio records against the smart-home-3d Git history.

Run from SE_TeamWork with Python 3.11+. The --snapshot option accepts extracted
main branch ZIPs. No internet, application execution or model access is needed.
"""
import argparse
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess as sp
import sys


RECORDS = Path(__file__).resolve().parents[1] / "送审" / "3D智能家居工作台"
FILES = ("workflow-runs.json", "verified-workstreams.csv", "file-writes.csv")
TAGS = ["v1.0", "v1.1"]


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def git(root, *args, raw=False):
    data = sp.check_output(["git", "--no-replace-objects", "-C", str(root),
                            "-c", "log.showSignature=false", "-c", "core.quotepath=false", *args])
    return data if raw else data.decode("utf-8").strip()


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def checksum(data):
    return hashlib.sha256(data).hexdigest()

def git_history(root):
    text = git(root, "log", "--root", "--no-ext-diff", "--no-textconv", "--no-renames",
               "--format=%x1e%H|%T|%P|%s", "--raw", "--no-abbrev", "v1.1")
    graph = {}
    blobs = set()
    for block in text.split("\x1e"):
        if not block.strip():
            continue
        header, *lines = block.strip().splitlines()
        sha, tree, parents, message = header.split("|", 3)
        paths = {}
        for line in lines:
            if not line:
                continue
            meta, name = line.split("\t")
            _, _, old, new, action = meta.split()
            paths[name] = (old, new, {"M": "modified", "A": "added", "D": "deleted"}[action])
            blobs.update((old, new))
        graph[sha] = (tree, parents.split(), message, paths)
    zero = "0"*40
    blobs.discard(zero)
    raw = sp.check_output(["git", "-C", str(root), "cat-file", "--batch"],
                          input=("\n".join(sorted(blobs))+"\n").encode())
    contents = {zero: b""}
    pos = 0
    for oid in sorted(blobs):
        end = raw.index(b"\n", pos)
        read_oid, typ, size = raw[pos:end].decode().split()
        if read_oid != oid or typ != "blob":
            raise ValueError(f"Git object mismatch {oid}")
        pos = end + 1
        contents[oid] = raw[pos:pos+int(size)]
        pos += int(size)+1
    return graph, contents

def file_diff(paths, contents):
    return [dict(file_path=name, status=action,
                 before_lines=contents[old].decode().splitlines(),
                 after_lines=contents[new].decode().splitlines())
            for name, (old, new, action) in sorted(paths.items())]

def release_files(root, ref, contents):
    names = {}
    for entry in git(root, "ls-tree", "-r", ref).splitlines():
        meta, name = entry.split("\t")
        oid = meta.split()[-1]
        if oid not in contents:
            contents[oid] = git(root, "cat-file", "blob", oid, raw=True)
        names[name] = contents[oid]
    return names


def check_records(root):
    manifest = json.loads((root / "PROVENANCE.json").read_text(encoding="utf-8-sig"))
    for name in FILES:
        data = (RECORDS / name).read_bytes().replace(b"\r\n", b"\n")
        require(checksum(data) == manifest["studio_records_sha256_lf"][name],
                f"Studio export differs from the application manifest: {name}")
    log = json.loads((RECORDS / FILES[0]).read_text(encoding="utf-8-sig"))
    commits, writes = [list(csv.DictReader((RECORDS / f).read_text(encoding="utf-8-sig").splitlines()))
                       for f in FILES[1:]]
    require(log["generator"] == manifest["generated_by"] == "SE Studio", "Generator mismatch")
    for field in ("generator_repository", "output_repository", "relationship"):
        require(log[field] == manifest[field], field)
    runs, releases = log["runs"], manifest["releases"]
    for group in (runs, releases):
        require([item["tag"] for item in group] == TAGS, "Release tags differ")
    for table in (commits, writes):
        require({row["tag"] for row in table} == set(TAGS), "Unexpected version in CSV")
    require(len({x["commit"] for x in commits}) == len(commits), "Duplicate verified commit")
    require(len({x["write_seq"] for x in writes}) == len(writes), "Duplicate source write")

    previous, parent = None, None
    for run, release in zip(runs, releases):
        tag = run["tag"]
        final, summary = run["integration_done"], run["report"]
        for field in ("run_id", "parent_run_id", "plan_id", "execution_plan_id", "base_commit",
                      "verified_event_count", "file_merge_count"):
            require(run[field] == release[field], f"{tag}: {field}")
        for field in ("evidence_id", "acceptance_digest", "test_summary", "commit_sha"):
            require(summary[field] == release[field], f"{tag}: {field}")
        require(run["parent_run_id"] == parent and (not previous or run["base_commit"] == previous),
                f"{tag}: lineage")
        require(summary["passed"] and final["passed"] and final["commit_sha"] == summary["commit_sha"]
                and final["seq"] == release["integration_event_seq"], f"{tag}: final acceptance")
        parent, previous = run["run_id"], summary["commit_sha"]
        streams = run["workstreams"]
        require(set(streams) == set(summary["proofs"]) and
                all(x["status"] == "merged" for x in streams.values()), f"{tag}: work packages")
        require(sorted(t for w in streams.values() for t in w["tasks"]) ==
                sorted(t["id"] for t in run["tasks"]) and run["task_count"] == len(run["tasks"]),
                f"{tag}: task assignment")
        group = [row for row in commits if row["tag"] == tag]
        changes = [row for row in writes if row["tag"] == tag]
        require(len(group) == run["verified_event_count"] and len(changes) == run["file_merge_count"],
                f"{tag}: record counts")
        require(all(row["run_id"] == run["run_id"] for row in group+changes), f"{tag}: run ID")
        by_merge = {row["merge_commit"]: row for row in group}
        require(len(by_merge) == len(group), f"{tag}: duplicate merge")
        latest = {}
        for row in sorted(group, key=lambda x: int(x["verified_seq"])):
            require(0 < int(row["review_seq"]) < int(row["verified_seq"]) < final["seq"],
                    f"{tag}: verification order")
            latest[row["lane"]] = row
        require(set(latest) == set(run["merged_commits"]), f"{tag}: merged lanes")
        for lane, proof in summary["proofs"].items():
            if lane not in latest:
                require(proof == run["base_commit"] and lane == "WP1", f"{tag}: baseline")
                continue
            require(latest[lane]["commit"] == proof and
                    latest[lane]["merge_commit"] == run["merged_commits"][lane], f"{tag}: {lane}")
        lanes = {w["lane"] for w in changes}
        require(lanes == set(run["generator_node"]) == set(run["generator_model_events"]),
                f"{tag}: generator lanes")
        for w in changes:
            lane = w["lane"]
            record = by_merge[w["merge_commit"]]
            start = min(run["generator_node"][lane])
            call = min(run["generator_model_events"][lane])
            require(lane == record["lane"] and 0 < start < call < int(w["write_seq"]) <=
                    int(record["review_seq"]) < int(record["verified_seq"]) < int(w["merged_seq"]) <
                    final["seq"], f"{tag}: event order for {w['path']} at {w['merged_seq']}")
            require(datetime.fromisoformat(w["written_at"]) <= datetime.fromisoformat(w["merged_at"])
                    <= datetime.fromisoformat(final["created_at"]), f"{tag}: timestamps")
    return runs, releases, commits, writes


def check_snapshot(root, release):
    for name, sha in release["git_files_sha256"].items():
        path = (root / name).resolve()
        require(path.is_relative_to(root), f"Invalid file path: {name}")
        require(checksum(path.read_bytes().replace(b"\r\n", b"\n")) == sha, f"Current file differs: {name}")
    print(f"Snapshot: {len(release['git_files_sha256'])} delivery files and 3 Studio exports matched.")


def ancestors(graph, sha):
    seen, pending = set(), [sha]
    while pending:
        h = pending.pop()
        if h not in seen:
            seen.add(h)
            pending.extend(graph[h][1])
    return seen


def check_history(root, runs, releases, commits, writes):
    graph, contents = git_history(root)
    marked = {h for h, row in graph.items() if row[2].startswith("Verified workstream ")}
    require(marked == {r["commit"] for r in commits}, "Git and verification events differ")
    by_key = {(w["merge_commit"], w["path"]): w for w in writes}
    require(len(by_key) == len(writes), "Duplicate file write")
    last = set()
    for run, item in zip(runs, releases):
        tag, sha = item["tag"], item["commit_sha"]
        require(git(root, "rev-parse", f"refs/tags/{tag}^{{commit}}") == sha and
                graph[sha][0] == item["tree"], f"{tag}: Git tag or tree differs")
        current = ancestors(graph, sha)
        require(last < current and item["base_commit"] in current, f"{tag}: Git ancestry")
        files = release_files(root, sha, contents)
        require({k: checksum(v) for k, v in files.items()} == item["git_files_sha256"],
                f"{tag}: Git release files")
        tests = b"\n".join(raw for name, raw in files.items() if name.startswith("tests/"))
        require(len(run["acceptance_tests"]) == run["report"]["acceptance_criteria_passed"]
                and all(b"def " + name.encode() + b"(" in tests for name in run["acceptance_tests"].values()),
                f"{tag}: acceptance test names")
        if "iteration_delta" in run:
            diff = git(root, "diff", "--no-renames", "--name-only", item["base_commit"], sha).splitlines()
            require(sorted(run["iteration_delta"]["files"]) == sorted(diff), f"{tag}: iteration scope")
        for row in (r for r in commits if r["tag"] == tag):
            h, merge = row["commit"], row["merge_commit"]
            require({h, merge} <= current-last and graph[merge][1][1:] == [h], f"{tag}: merge {merge}")
            _, parents, subject, paths = graph[h]
            require(parents == [row["rollback"]] and
                    subject == f"Verified workstream {row['lane']} [{row['revision']}]",
                    f"{tag}: revision or parent {h}")
            # Match Studio's normalized before/after line arrays and the stored contract digest.
            changes = file_diff(paths, contents)
            require(digest(changes) == row["diff_hash"] and
                    digest([row["contract_hash"], changes, parents[0]]) == row["revision"],
                    f"{tag}: review digest {h}")
            for name, (old, new, _) in paths.items():
                w = by_key.pop((merge, name))
                for oid, field in ((old, "before_sha256"), (new, "after_sha256")):
                    # Studio recorded writes from a Windows checkout.
                    want = checksum(contents[oid].replace(b"\n", b"\r\n")) if int(oid, 16) else ""
                    require(w[field] == want, f"{tag}: {name} {field}")
        last = current
        print(f"{tag} {run['run_id']} {sha[:12]}: {run['verified_event_count']} verifications, "
              f"{run['file_merge_count']} merged file changes.")
    require(not by_key, "File writes without a corresponding Git change")
    print(f"Git: {len(graph)} original commits, {len(commits)} verified commits, {len(writes)} file changes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--snapshot", action="store_true", help="No Git history, compare exports and latest files")
    args = parser.parse_args()
    root = args.project.resolve()
    runs, releases, commits, writes = check_records(root)
    check_snapshot(root, releases[-1])
    if args.snapshot:
        print("Snapshot only. No Git history checked.")
    else:
        check_history(root, runs, releases, commits, writes)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, IndexError, OSError, sp.CalledProcessError) as err:
        sys.exit(f"Verification failed: {err}")
