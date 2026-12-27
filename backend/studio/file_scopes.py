"""Shared admission rules for batch, rolling, recovery and speculative drafts."""
from pathlib import PurePosixPath
from posixpath import normpath


def normalize(name):
    return normpath(name.replace("\\", "/")).casefold().rstrip("/")


def scopes(plan):
    tasks = {t["id"]: t for t in plan["tasks"]}
    result = {}
    for lane in plan["workstreams"]:
        reads, writes = set(), set()
        for key in lane["task_ids"]:
            task = tasks[key]
            reads.update(normalize(p) for p in task.get("read_files") or [])
            for field in ("target_files", "test_files"):
                writes.update(normalize(p) for p in task.get(field) or [])
        result[lane["id"]] = (reads, writes)
    return result


def overlap(left, right):
    def nested(paths, others):
        return any(str(parent) in others for name in paths for parent in PurePosixPath(name).parents)
    return bool(left and right and (left & right or nested(left, right) or nested(right, left)))


def conflict(a, b):
    reads, writes = a
    other_reads, other_writes = b
    return overlap(writes, other_reads | other_writes) or overlap(reads, other_writes)


def compatible(plan, candidates, busy=()):
    files = scopes(plan)
    reserved = [files[k] for k in busy]
    selected = []
    for lane in candidates:
        key = lane["id"]
        if key in busy or any(conflict(files[key], entry) for entry in reserved):
            continue
        reserved.append(files[key])
        selected.append(lane)
    return selected
