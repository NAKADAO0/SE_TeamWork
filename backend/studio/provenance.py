"""Content evidence for Studio writes. Historical runs have no inferred authors."""
import hashlib
import json
from .sandbox import resolve_file


def sha(path):
    if not path.is_file():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record(box, name, before, after, source, task=None):
    if not box.audit or before == after:
        return
    from .execution_limits import task as current
    core, rid, lane = box.audit
    core.emit(rid, "file.write", dict(path=name, lane=lane, task=task or current.get(),
              source=source, before_sha256=before, after_sha256=after))


def history(core, rid):
    with core.db() as db:
        rows = db.execute("""SELECT seq,created_at,body FROM execution_events
                             WHERE run_id=? AND type='file.write' ORDER BY seq""", (rid,)).fetchall()
    return [dict(json.loads(data), seq=seq, timestamp=stamp) for seq,stamp,data in rows]


def snapshot(core, rid, box, *, initial=False, inherited=False):
    """Reconcile the main working tree against accepted writes, without reading ignored files."""
    writes = history(core, rid)
    latest = {row["path"]: row for row in writes if row["lane"] == "main"}
    names = set(box.git("ls-files", "-z", "--cached", "--others", "--exclude-standard",
                        strip=False).split(chr(0))) - {""}
    head = box.git("rev-parse", "--verify", "HEAD", check=False) or None
    files = []
    for name in sorted(names | latest.keys()):
        try:
            current = sha(resolve_file(box.root, name))
        except (ValueError, OSError):
            files.append(dict(path=name, source="unreadable"))
            continue
        entry = latest.get(name)
        if initial and not entry and current:
            source = "inherited" if inherited else "unattributed"
            record(box, name, None, current, source)
        elif entry and entry["after_sha256"] == current:
            source = entry["source"]
        else:
            source = "unattributed"
        files.append(dict(path=name, sha256=current, source=source,
                          write_seq=entry["seq"] if entry and entry["after_sha256"] == current else None))
    return dict(commit=head, files=files, unknown=sum(f["source"] in ("unattributed","unreadable") for f in files))


def merged(core, rid, box, lane, parent):
    head = box.git("rev-parse", "HEAD")
    rows = history(core, rid)
    by_lane = {(r["lane"], r["path"]):r for r in rows}
    for name in box.git("diff", "--name-only", "-z", parent, head, "--", strip=False).split(chr(0)):
        if not name:
            continue
        row = by_lane.get((lane, name))
        digest = sha(resolve_file(box.root, name))
        matched = row and row["after_sha256"] == digest
        previous = by_lane.get(("main", name), {})
        core.emit(rid, "file.write", dict(path=name, lane="main", merged_from=lane, commit=head,
                  task=row["task"] if matched else "", source=row["source"] if matched else "unattributed",
                  write_seq=row["seq"] if matched else None,
                  before_sha256=previous.get("after_sha256"), after_sha256=digest))
