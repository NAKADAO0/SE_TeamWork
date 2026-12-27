"""Execute declared HTTP smoke scenarios in an isolated Python process."""
import json
import subprocess
import secrets
import sys
import tempfile
from .sandbox import clean_env, kill_tree

SCRIPT = r'''
import json,sys,re
from fastapi.testclient import TestClient
from app.main import app
scenarios=json.loads(sys.argv[1]); results=[]; variables={}
def substitute(value):
    if isinstance(value,str):
        match=re.fullmatch(r'\{([A-Za-z0-9_]+)\}',value)
        if match:
            if match[1] not in variables: raise ValueError('冒烟变量未定义: '+match[1])
            return variables[match[1]]
        return re.sub(r'\{([A-Za-z0-9_]+)\}',lambda m:str(variables[m[1]]) if m[1] in variables else (_ for _ in ()).throw(ValueError('冒烟变量未定义: '+m[1])),value)
    if isinstance(value,list): return [substitute(v) for v in value]
    if isinstance(value,dict): return {k:substitute(v) for k,v in value.items()}
    return value
with TestClient(app) as client:
    for scenario in scenarios:
        passed=True; details=[]
        for step in scenario.get('steps',[]):
            path=substitute(step['path'])
            cookies = dict(client.cookies)
            if step.get('anonymous'):
                client.cookies.clear()
            response=client.request(step['method'],path,json=substitute(step.get('json',step.get('body',step.get('request_body')))),headers=substitute(step.get('headers',{})))
            if step.get('anonymous'):
                client.cookies.clear()
                client.cookies.update(cookies)
            ok=response.status_code==step['expect_status']
            expected=step.get('assert_json',step.get('expect_json',{}))
            if ok and expected:
                data=response.json()
                ok=ok and (all(data.get(k)==v for k,v in expected.items())
                           if isinstance(data,dict) and isinstance(expected,dict) else data==expected)
            try:
                data=response.json()
                if isinstance(data,dict):
                    variables.update({k:v for k,v in data.items() if isinstance(v,(str,int,float,bool))})
                    if ok and 200 <= response.status_code < 300:
                        for key, item in data.items():
                            if (isinstance(item, dict) and type(item.get('id')) in (str, int)
                                    and key + '_id' not in data):
                                variables[key + '_id'] = item['id']
                    for i,item in enumerate(data.get('options',[])):
                        if isinstance(item,dict) and 'id' in item:variables[f'option_{i}_id']=item['id']
            except (ValueError,AttributeError,TypeError): pass
            passed=passed and ok
            details.append(dict(path=step['path'],status=response.status_code,passed=ok))
            if not ok:
                break
        routes = {r.path for r in app.routes if hasattr(r,'path')}
        routes.update(app.openapi().get('paths',{}))
        results.append(dict(name=scenario['name'],passed=passed and bool(details),steps=details,registered_routes=sorted(routes)))
        if not passed and path.split('?')[0].rstrip('/').split('/')[-1] in ('login','signin','token'):
            break
print('SMOKE_RESULT='+json.dumps(results))
'''


def run_smoke(sandbox, scenarios, timeout):
    with tempfile.TemporaryDirectory(prefix="studio-smoke-") as home:
        return _run_smoke(sandbox, scenarios, timeout, home)


def _run_smoke(sandbox, scenarios, timeout, home):
    proc = sandbox.spawn([sys.executable, '-c', SCRIPT, json.dumps(scenarios)], cwd=sandbox.root,
                            env=dict(clean_env(), HOME=home, USERPROFILE=home, STUDIO_APP_DATA=home,
                                     APP_SECRET_KEY=secrets.token_hex(32),
                                     DATABASE_PATH=str(sandbox.root / (secrets.token_hex(12)+".sqlite3"))),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=sys.platform != 'win32', creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == 'win32' else 0)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        return [dict(name='smoke', passed=False, error='冒烟执行超时')]
    finally:
        if sandbox.guard:
            sandbox.guard.done(proc)
    for line in stdout.decode('utf8', errors='replace').splitlines():
        if line.startswith('SMOKE_RESULT=') and proc.returncode == 0:
            return json.loads(line.split('=', 1)[1])
    return [dict(name='smoke', passed=False, error=stderr.decode('utf8', errors='replace')[-4000:])]
