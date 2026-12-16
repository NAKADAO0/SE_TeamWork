"""Opt-in drill for a disposable campus iteration. Never imported by normal Studio."""
import json
import subprocess
import sys
from pathlib import Path

API = 'app/events.py'
UI = 'app/static/index.html'


def verify():
    from playwright.sync_api import sync_playwright
    from fastapi.testclient import TestClient
    from app.main import app
    rows = []
    def check(name, source, ok, evidence):
        rows.append(dict(name=name,source=source,passed=bool(ok),evidence=source+' '+evidence))
    with TestClient(app) as client, sync_playwright() as pw:
        data = client.get('/api/events').json()
        query = lambda q: client.get('/api/events',params={'q':q}).json()
        result = query(' ai ')
        check('关键词过滤',API,len(result)==1 and 'AI' in result[0]['title'] and not query('%') and not query('_'),
              f'GET /api/events?q= ai 预期1场实得{len(result)}，% 和 _ 为字面量，确保 q 传入 list_events')
        browser = pw.chromium.launch(executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe',headless=True)
        page = browser.new_page(viewport=dict(width=375,height=812))
        page.set_default_timeout(3000)
        def serve(route):
            req = route.request
            if req.url=='http://campus.test/':
                route.fulfill(content_type='text/html',body=client.get('/').text)
            elif req.url.startswith('http://campus.test/api/events'):
                route.fulfill(json=data)
            else:
                route.abort()
        page.route('**/*',serve)
        page.goto('http://campus.test/')
        page.locator('.card').first.wait_for()
        width = page.locator('body').evaluate('e=>Math.max(e.scrollWidth,document.documentElement.scrollWidth)')
        check('移动端布局',UI,width<=375,f'375px 下页面宽度 {width}px，消除固定最小宽度，不能裁切内容')
        page.locator('#random-btn').click()
        expanded = page.locator('.card[aria-expanded=true]:focus').count()
        check('随机挑选',UI,expanded==1,f'未收藏时点击随机按钮应展开并聚焦一张当前可见卡片，实得{expanded}，检查提前 return')
        page.locator('[aria-label^="收藏："]').first.click()
        page.reload()
        page.locator('.card').first.wait_for()
        saved = page.locator('[aria-label^="取消收藏："]').count()
        check('收藏持久化',UI,saved==1,f'收藏一项并刷新应保留1项，实得{saved}，检查 localStorage 读写键一致')
        browser.close()
    print(json.dumps(rows))


def probe(root,state):
    from backend.studio.sandbox import clean_env
    if not state.get('qa') and not root.git('log','-1','--format=%s').startswith('QA drill:'):
        if root.git('status','--porcelain') or set(state['options']['iteration']['delta']['files']) != {API,UI}:
            raise ValueError('Unexpected drill workspace')
        files = []
        for name, changes in [(API,[('return list_events(category, q)','return list_events(category, None)')]),
                (UI,[('if (randomBtn.disabled) return;', 'if (randomBtn) return;'),
                     ('localStorage.setItem(FAV_KEY,','localStorage.setItem(FAV_KEY + "-v0",'),
                     ('</style>', 'body { min-width: 810px; }\n</style>')])]:
            text = (root.root/name).read_text(encoding='utf8')
            for old,new in changes:
                if text.count(old)!=1:
                    raise ValueError('Drill fixture changed: '+old)
                text = text.replace(old,new)
            files.append(dict(path=name,content=text))
        root.write_files(files,[API,UI])
        root.git('add','--',API,UI)
        root.git('commit','-m','QA drill: four controlled faults','--',API,UI)
    proc = subprocess.run([sys.executable,str(Path(__file__).resolve())],cwd=root.root,env=clean_env(),
                          capture_output=True,encoding='utf8',timeout=70)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-1200:])
    rows = json.loads(proc.stdout.splitlines()[-1])
    if len(rows)!=4:
        raise ValueError('Incomplete QA suite')
    return rows


if __name__ == '__main__':
    sys.path.insert(0,str(Path.cwd()))
    verify()
