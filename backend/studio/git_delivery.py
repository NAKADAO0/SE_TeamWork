"""Local trusted-repository delivery, separate from generated workspace releases."""
import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .iteration_api import require_local
from .iterations import ask, apply_edits
from .sandbox import Sandbox, clean_env, resolve_file

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / '.local/chat-sandbox/git-delivery'
LOCK = threading.Lock()


def command(folder, *args, timeout=120, test=False):
    proc = subprocess.run(args, cwd=folder, capture_output=True, encoding='utf8', errors='replace',
                          timeout=timeout, env=clean_env() if test else None)
    log = (proc.stdout + proc.stderr).strip()
    if proc.returncode and not test:
        raise ValueError(log[-1300:])
    return proc.returncode, log


def binding():
    url = command(ROOT,'git','remote','get-url','origin')[1]
    if not re.fullmatch(r'https://github\.com/[\w.-]+/[\w.-]+', url):
        raise ValueError('仅支持无凭据的 GitHub HTTPS origin')
    return url.removesuffix('.git')


class Feature(BaseModel):
    goal: str = Field(min_length=4,max_length=900)
    source: str
    test: str


class Change(BaseModel):
    title: str = Field(min_length=4,max_length=90)
    features: list[Feature] = Field(min_length=1,max_length=6)
    publish: bool = False


def plan(change):
    nodes = []
    for i, feature in enumerate(change.features,1):
        if not re.fullmatch(r'backend/(?:\w+/)*\w+\.py',feature.source) or not re.fullmatch(r'tests/test_\w+\.py',feature.test):
            raise ValueError('请选择已有 backend Python 文件与 pytest 文件')
        deps=[n['id'] for n in nodes if n['source']==feature.source or n['test']==feature.test]
        nodes.append(dict(id=f'F{i}',**feature.model_dump(),deps=deps,
                          required=['red','green','diff','commit']))
    return nodes


def checkout(job):
    repo = DATA / job['id'] / 'repo'
    repo.parent.mkdir(parents=True,exist_ok=True)
    remote = job['remote']
    command(ROOT,'git','clone','--no-local','--no-checkout','--single-branch','--branch','main',
            str(ROOT),str(repo))
    box = Sandbox(repo)
    box.git('remote','set-url','origin',remote+'.git')
    command(repo,'git','fetch','--no-tags','origin','main')
    job['base']=box.git('rev-parse','FETCH_HEAD')
    box.git('checkout','-b',job['branch'],job['base'])
    for n in job['nodes']:
        for key in ('source','test'):
            path=resolve_file(repo,n[key])
            if not path.is_file() or path.is_symlink() or path.stat().st_size>80000:
                raise ValueError('文件不存在、过大或不受支持 '+n[key])
    return box


def save(job):
    path=DATA/job['id']/'run.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(job,ensure_ascii=False,indent=2),encoding='utf8')
    tmp.replace(path)


def record(job,action,reason,**evidence):
    job['events'].append(dict(time=datetime.now(timezone.utc).isoformat(),action=action,reason=reason,**evidence))
    save(job)
