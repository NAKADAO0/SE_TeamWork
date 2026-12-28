"""Run-local, append-only handoffs. SQLite serializes only publication, never model calls."""
import json
import re
import sqlite3
from uuid import uuid4

KINDS = ('HANDOFF', 'PROPOSAL', 'REVIEW', 'OBJECTION', 'ESCALATE')


def install(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS studio_facts(
        run TEXT, digest TEXT, name TEXT, version INTEGER, author TEXT, body TEXT,
        PRIMARY KEY(run,digest,name,version));
    CREATE TABLE IF NOT EXISTS studio_mail(
        id INTEGER PRIMARY KEY,run TEXT,digest TEXT,sender TEXT,recipient TEXT,kind TEXT,
        content TEXT,topic TEXT,version INTEGER,thread TEXT,received INTEGER DEFAULT 0,
        created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE INDEX IF NOT EXISTS studio_mail_run ON studio_mail(run,digest,id);
    """)


def agents(routes):
    return {scope+'/'+node['id']: node for scope,graph in routes.items() for node in graph['nodes']}


def validate(routes, deps):
    all_nodes = agents(routes)
    owners = {}
    for address,n in all_nodes.items():
        contract = n.get('contract', {})
        if not isinstance(contract,dict) or contract.keys()-{'inputs','output','fields','peer','question','kind'}:
            raise ValueError('交付契约格式不正确')
        for key in ('inputs','fields'):
            names=contract.get(key,[])
            if (not isinstance(names,list) or len(names)>8 or
                    any(not isinstance(k,str) or not re.fullmatch(r'[\w.-]{1,48}',k) or not re.search(r'[\w\u4e00-\u9fff]',k) for k in names)
                    or len(set(names))!=len(names)):
                raise ValueError('契约名称请使用不重复的文字、数字、点、横线或下划线，最多 8 项')
        name=contract.get('output','')
        if not isinstance(name,str) or (name and (not re.fullmatch(r'[\w.-]{1,48}',name) or not re.search(r'[\w\u4e00-\u9fff]',name))):
            raise ValueError('交付物名称无效')
        if name:
            if name in owners:
                raise ValueError('交付物只能有一个写入者：'+name)
            owners[name]=address
        elif contract.get('fields'):
            raise ValueError('请先命名交付物')
        peer=contract.get('peer','')
        question=contract.get('question','')
        if not isinstance(peer,str) or (peer and (peer not in all_nodes or peer==address)):
            raise ValueError('协商对象不存在或指向自身')
        if not isinstance(question,str) or len(question)>500 or (question.strip() and not peer):
            raise ValueError('请选择协商对象，问题最多 500 字')
        if contract.get('kind','HANDOFF') not in KINDS:
            raise ValueError('不支持的交付消息')
    for dest,node in all_nodes.items():
        target=dest.split('/')[0]
        for key in node.get('contract',{}).get('inputs',[]):
            src=owners.get(key)
            if not src or src==dest:
                raise ValueError(node['name']+' 缺少上游交付物：'+key)
            scope, producer = src.split('/')
            if scope==target:
                # A mandatory input must dominate its consumer, including conditional paths.
                graph=routes[scope]
                index={n['id']:n for n in graph['nodes']}
                todo=[graph['entry']]
                seen=set()
                while todo:
                    cur=todo.pop()
                    if cur==producer or cur not in index or cur in seen:
                        continue
                    seen.add(cur)
                    todo.extend((index[cur]['next'],index[cur].get('yes')))
                if dest.split('/')[1] not in seen:
                    continue
            elif scope=='l1:plan' or target=='l1:integration':
                continue
            elif target!='l1:plan' and scope!='l1:integration':
                a,x=scope.split(':')
                b,y=target.split(':')
                order=['l2','l3','review']
                if x==y and order.index(a)<order.index(b):
                    continue
                if x!=y and x in deps[y]:
                    continue
            raise ValueError(f'{key} 可能未交付。请保证上游先执行，跨泳道请添加直接依赖')


def check_output(node, answer):
    fields=node.get('contract',{}).get('fields',[])
    if not fields:
        return {'note':answer['note'][:1600]}
    values=answer.get('output')
    if not isinstance(values,dict) or set(values)!=set(fields):
        raise ValueError('交付契约要求字段：'+'、'.join(fields))
    for key in fields:
        if not isinstance(values[key],str) or not values[key].strip() or len(values[key])>600:
            raise ValueError('交付字段须为非空文本且不超过 600 字：'+key)
    return values


class Bus:
    def __init__(self, core, state):
        self.core=core
        self.flow=state['options']['flow']
        self.key=(state['run_id'], self.flow['digest'])
        self.nodes=agents(self.flow.get('routes',{}))

    def snapshot(self, keys, output=None):
        result={}
        with self.core.db() as db:
            db.execute('BEGIN')
            for key in [*keys, *([output] if output else [])]:
                row=db.execute('SELECT version,body FROM studio_facts WHERE run=? AND digest=? AND name=? ORDER BY version DESC LIMIT 1',
                               (*self.key,key)).fetchone()
                if not row and key!=output:
                    raise ValueError('契约阻断，缺少输入：'+key)
                result[key]=dict(version=row[0],value=json.loads(row[1])) if row else dict(version=0)
        return result

    def inbox(self, recipient, snapshot):
        messages={}
        with self.core.db() as db:
            for key,row in snapshot.items():
                m=db.execute('SELECT sender,kind,content FROM studio_mail WHERE run=? AND digest=? AND recipient=? AND topic=? AND version=?',
                             (*self.key,recipient,key,row['version'])).fetchone()
                if not m:
                    raise ValueError('当前节点没有收到交付：'+key)
                messages[key]=dict(**row,sender=m[0],kind=m[1],note=m[2])
        return messages

    def send(self, sender, recipient, kind, content, thread=None):
        thread=thread or uuid4().hex
        with self.core.db() as db:
            self._post(db,sender,recipient,kind,content,thread)
        return thread

    def _post(self,db,sender,recipient,kind,content,thread,topic=None,version=None):
        db.execute('INSERT INTO studio_mail(run,digest,sender,recipient,kind,content,thread,topic,version) VALUES(?,?,?,?,?,?,?,?,?)',
                   (*self.key,sender,recipient,kind,content[:1600],thread,topic,version))

    def publish(self, author, snapshot, name, value, recipients, kind='HANDOFF', note='', thread=None):
        with self.core.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for key,item in snapshot.items():
                ver=db.execute('SELECT max(version) FROM studio_facts WHERE run=? AND digest=? AND name=?',
                               (*self.key,key)).fetchone()[0] or 0
                if ver!=item['version']:
                    raise ValueError('共享黑板版本已变化，请重新执行：'+key)
                if key!=name:
                    db.execute('UPDATE studio_mail SET received=1 WHERE run=? AND digest=? AND recipient=? AND topic=? AND version=?',
                               (*self.key,author,key,ver))
            if thread:
                db.execute('UPDATE studio_mail SET received=1 WHERE run=? AND digest=? AND thread=?',(*self.key,thread))
            if not name:
                return
            version=snapshot[name]['version']+1
            if version>1:
                owner=db.execute('SELECT author FROM studio_facts WHERE run=? AND digest=? AND name=? AND version=?',
                                 (*self.key,name,version-1)).fetchone()[0]
                if owner!=author:
                    raise ValueError('交付物写入者不匹配：'+name)
            db.execute('INSERT INTO studio_facts VALUES(?,?,?,?,?,?)',
                       (*self.key,name,version,author,json.dumps(value,ensure_ascii=False)))
            for recipient in recipients:
                self._post(db,author,recipient,kind,note,thread,name,version)
            return version

    def read(self):
        with self.core.db() as db:
            db.row_factory=sqlite3.Row
            db.execute('BEGIN')
            facts=[dict(name=r['name'],version=r['version'],author=r['author'],value=json.loads(r['body']))
                   for r in db.execute('SELECT * FROM studio_facts WHERE run=? AND digest=? ORDER BY rowid DESC LIMIT 160',self.key)]
            messages=[dict(r) for r in db.execute('SELECT id,sender,recipient,kind,content,topic,version,received,created,thread FROM studio_mail WHERE run=? AND digest=? ORDER BY id DESC LIMIT 200',self.key)]
        return dict(facts=facts,messages=messages)

def assign(core, state, initial, commit):
    """Publish the baseline for every lane, including unchanged work."""
    if not state['options'].get('flow'):
        return
    bus=Bus(core,state)
    for key,spec in bus.flow['lanes'].items():
        topic='@lane/'+key if key in initial else '@task/'+key
        receivers=['integration'] if key in initial else [key]
        if key in initial:
            receivers.extend(k for k,deps in bus.flow['deps'].items() if key in deps and k not in initial)
        bus.publish('plan',bus.snapshot([],topic),topic,
                    dict(commit=commit,tasks=spec['tasks'],mode=spec['mode']),receivers,
                    note=spec['title']+(' · 基线就绪' if key in initial else ' · 任务分派'))


def receive(core,state):
    flow=state['options'].get('flow')
    if not flow:
        return []
    bus=Bus(core,state)
    key=state['lane']['id']
    snapshot=bus.snapshot(['@task/'+key,*['@lane/'+dep for dep in flow['deps'][key]]])
    if snapshot['@task/'+key]['value']['tasks']!=flow['lanes'][key]['tasks']:
        raise ValueError('工作包的分派与当前编排不一致')
    bus.publish(key,snapshot,None,None,[])
    return [dict(scope='handoff',comment='已交付的上游工作包 '+topic[6:]+' · '+row['value']['commit'][:12])
            for topic,row in snapshot.items() if topic.startswith('@lane/')]


def merged(core,state,key,commit):
    if not state['options'].get('flow'):
        return
    bus=Bus(core,state)
    topic='@lane/'+key
    receivers=['integration',*[k for k,deps in bus.flow['deps'].items() if key in deps and bus.flow['lanes'][k]['mode'] not in ('reuse','contract')]]
    bus.publish(key,bus.snapshot([],topic),topic,
                dict(commit=commit,tasks=bus.flow['lanes'][key]['tasks']),receivers,note='工作包已合并 · '+commit[:10])


def integrate(core,state,report):
    if not state['options'].get('flow'):
        return
    bus=Bus(core,state)
    snapshot=bus.snapshot(['@lane/'+k for k in bus.flow['order']],'@integration')
    bus.publish('integration',snapshot,'@integration',
                dict(commit=report['commit_sha'],passed=report['passed'],tests=report['test_summary'].get('passed')),[])
