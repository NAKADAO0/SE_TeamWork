"""Import text candidates. Untrusted processes never receive the destination."""
import unicodedata
from .sandbox import resolve_file


class BoundaryError(ValueError):
    pass


def canonical(name):
    return unicodedata.normalize("NFD", name).casefold()


def promote(box, original, updated, allowed, protected, snapshot):
    changed = sorted(k for k in original.keys() | updated.keys()
                     if original.get(k) != updated.get(k))
    denied = {canonical(k) for k in protected}
    seen = {canonical(k): k for k in original}
    for name in changed:
        key = canonical(name)
        if (name not in allowed or key in denied or name not in updated
                or seen.setdefault(key, name) != name):
            raise BoundaryError(name)
        path = resolve_file(box.root, name)
        if path.exists() and (name not in original or path.stat().st_nlink != 1):
            raise BoundaryError(name)
        if not isinstance(updated[name], str) or not updated[name].strip():
            raise BoundaryError(name)
        if name.endswith('.py'):
            compile(updated[name], name, 'exec')
    if snapshot() != original:
        raise BoundaryError("stale candidate")
    if changed:
        box.write_files([dict(path=p, content=updated[p]) for p in changed], sorted(allowed))
    return changed
