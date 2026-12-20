"""Independent checks registered by the local sandbox launcher only."""
from concurrent.futures import ThreadPoolExecutor
from .iterations import propose_patch, apply_edits, writable

checks = {}


def rounds(issues):
    return len({a['baseline'] for q in issues for a in q.get('attempts',[]) if q.get('source')}) + sum(
        len(q.get('attempts',[])) for q in issues if not q.get('source'))


def repair(engine, state, root, issues):
    plan = state['plan']
    options = state['options']
    sha = state['report']['commit_sha']
    rid = state['run_id']
    permitted = writable(state['design']) - {p for t in plan['tasks'] for p in t.get('test_files', [])}
    if options.get('iteration'):
        permitted.intersection_update(options['iteration']['delta']['files'])
    groups = {}
    for q in issues:
        if q['status'] != 'open' or not q.get('source'):
            continue
        path = q['source']
        owners = [t['id'] for t in plan['tasks'] if path in t.get('target_files', [])]
        lanes = [w['id'] for w in plan['workstreams'] if set(owners).intersection(w['task_ids'])]
        if path not in permitted or len(lanes) != 1:
            q.update(status='manual', summary='无法唯一定位可写工作包')
            continue
        q.update(owners=owners, lane=lanes[0])
        groups.setdefault(lanes[0], []).append(q)

    def propose(item):
        lane, batch = item
        note = ', '.join(q['id'] for q in batch)
        engine._step(state, 'qa_patch', 'running', note, lane)
        try:
            paths = sorted({q['source'] for q in batch})
            edits, summary = propose_patch(engine.provider, root, state['design'], paths,
                dict(errors=[q['evidence'] for q in batch], constraints=state['blackboard']['active_constraints'],
                     previous_failure=batch[0].get('summary'),
                     retry_instruction='每项独立替换。before 只选出错的单行最小唯一子串，不带缩进和相邻行。删除多余 CSS 规则时仅选该条规则，after 为空字符串。'),
                lambda usage: engine.emit(rid, 'model.usage', dict(node='qa_patch', lane=lane, usage=usage)))
            return lane, batch, paths, edits, summary
        except Exception as exc:
            return lane, batch, [], [], str(exc)[:500]

    def guard():
        if root.git('rev-parse','HEAD') != sha or root.git('status','--porcelain'):
            raise ValueError('工作区已变化，停止写入')

    guard()
    with ThreadPoolExecutor(max_workers=max(1, min(4, options.get('flow',{}).get('parallelism',1)))) as pool:
        patches = list(pool.map(propose, groups.items()))
    for lane, batch, paths, edits, summary in patches:
        commit = None
        files = []
        try:
            guard()
            if not edits:
                raise ValueError(summary or '模型没有提供修复方案')
            from .recovery import approve_patch
            approve_patch(engine,state,root,paths,edits,batch)
            files = apply_edits(root, paths, edits)
            root.git('add','--',*files)
            root.git('commit','-m','QA '+lane+' '+','.join(q['id'] for q in batch),'--',*files)
            commit = sha = root.git('rev-parse','HEAD')
        except Exception as exc:
            summary = str(exc)[:600]
        engine._step(state,'qa_patch','done' if commit else 'failed',summary,lane)
        for q in batch:
            q.update(files=files,summary=summary,commit=commit,status='retesting' if commit else 'manual')
            q['attempts'].append(dict(baseline=state['report']['commit_sha'],commit=commit,summary=summary))
            engine.emit(rid,'qa.rework',q)
    retry = bool(groups) and rounds(issues) < min(3, options.get('qa_budget',0))
    if options.get('recovery'):
        retry=False
    return dict(qa=issues,status='running' if retry or any(q['status']=='retesting' for q in issues) else 'awaiting_approval')
