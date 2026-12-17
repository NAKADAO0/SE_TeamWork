"""Sandbox-only scheduling. Readiness and UI share a single dependency calculation."""
from pathlib import PurePosixPath


def schedule(state, deps):
    lanes = state['lanes']
    tasks = {t['id']:t for t in state['plan']['tasks']}
    waves = state['plan']['workstreams']
    merged = {k for k,v in lanes.items() if v['status']=='merged'}
    blocked = {k for k,v in lanes.items() if v['status']=='awaiting_approval'}
    def scope(w):
        return {str(PurePosixPath(p.replace('\\','/'))).casefold()
                for key in w['task_ids'] for field in ('target_files','test_files')
                for p in tasks[key].get(field,[])}
    reserved = {w['id']:scope(w) for w in waves if w['id'] in blocked}
    waits, ready = {}, []
    for w in waves:
        key = w['id']
        if key in merged:
            continue
        files = scope(w)
        conflicts = [owner for owner, paths in reserved.items() if paths & files]
        if key in blocked:
            waits[key] = dict(reason='等待接管', owners=[key])
        elif deps[key]-merged:
            waits[key] = dict(reason='等待依赖', owners=sorted(deps[key]-merged))
        elif conflicts:
            waits[key] = dict(reason='共享文件', owners=conflicts)
        else:
            ready.append(w)
            reserved[key] = files
    return ready, waits
