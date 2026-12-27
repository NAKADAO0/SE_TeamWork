"""Tests use private Studio stores and controlled, local model/HTTP responses."""
import json
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.studio import acceptance, chat_models, prompts, research, web_assets, visual_review
from backend.studio.codegen.policy import compute_policy_digest
from backend.studio.roundtable import member
from backend.studio.sandbox import Sandbox
from backend.studio.templates import PROJECT_ROUTER


def test_frontend_skill_applies_to_design_review_only():
    def prompt(role):
        return prompts.messages("proposal",{"stage":"product"},member(role))[0]["content"]
    assert "# Frontend Design" in prompt("design_qa")
    assert "# Frontend Design" not in prompt("interaction")
    assert "不得声称已看过截图" in prompt("design_qa")


def test_search_new_run_and_validation(tmp_path):
    with TestClient(create_app(tmp_path/"run.db")) as client:
        base="/studio/runs"
        body=dict(source="使用 Three.js 制作三维建模网页",roundtable=False,
                  web_search=dict(enabled=True,mode="auto"))
        result=client.post(base,json=body)
        assert result.status_code==201,result.text
        run=result.json()
        assert run["project_template"]["template_id"]=="threejs-web"
        assert run["search_config"]["enabled"]
        assert client.get(base+"/"+run["id"]+"/research").json()==dict(records=[])
        body["web_search"]["url"]="https://example.invalid"
        assert client.post(base,json=body).status_code==422


def test_search_opt_in_scope_and_query_privacy(tmp_path,monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY",raising=False)
    monkeypatch.delenv("STUDIO_SEARCH_OFF",raising=False)
    store=SimpleNamespace(connect=lambda: sqlite3.connect(tmp_path/"test.db"))
    state=dict(source="Three.js myprivate@example.invalid",stage="product",
               search_config=dict(enabled=True,mode="auto",limit=1,max_keyword=1))
    with closing(store.connect()) as db, db:
        db.execute("CREATE TABLE studio_runs(id TEXT,body TEXT)")
        db.execute("INSERT INTO studio_runs VALUES (?,?)",("r",json.dumps(state)))
    fake=Mock(return_value=[dict(url="https://example.org/",title="ref",summary="untrusted")])
    monkeypatch.setattr(research,"fetch",fake)
    provider=Mock()
    messages=[dict(role="user",content="private source")]
    with chat_models.scope(store,"r"):
        for name in ["discussion.proposal","plan","coding","contract","repair","review"]:
            chat_models.provider(name,provider).complete(messages)
            sent=provider.complete.call_args.args[0]
            assert "untrusted" in sent[0]["content"] and sent[-1]==messages[-1]
    fake.assert_called_once_with("Three.js","product")
    assert len(research.history(store,"r"))==6
    assert len(messages)==1 and research.current.get() is None
    assert chat_models.provider("coding",provider) is provider
    monkeypatch.setenv("STUDIO_SEARCH_OFF","1")
    with chat_models.scope(store,"r"):
        assert chat_models.provider("coding",provider) is provider


def test_failed_research_does_not_break_workflow(tmp_path,monkeypatch):
    store=SimpleNamespace(connect=lambda: sqlite3.connect(tmp_path/"fail.db"))
    fake=Mock(side_effect=httpx.ReadTimeout("timeout"))
    monkeypatch.setattr(research,"fetch",fake)
    token=research.current.set((store,"a",dict(limit=1,max_keyword=1,mode="force"),"product",""))
    try:
        for _ in range(2):
            assert not research.references("discussion.proposal","")
        assert research.history(store,"a")[0]["status"]=="unavailable"
        assert fake.call_count==1
    finally:
        research.current.reset(token)


def test_browser_package_bound_to_acceptance():
    design=dict(target_stack=dict(backend="fastapi",frontend="threejs"),repo_layout=[])
    opts={}
    acceptance.freeze(design,{},opts)
    assert opts["browser_package"]==web_assets.THREE
    assert opts["visual_review"] and opts["baseline"]["visual_review"]
    assert compute_policy_digest(opts["project_policy"])==opts["project_policy_digest"]
    design["repo_layout"]=[dict(path=web_assets.PREFIX+"bad.js",role="frontend")]
    with pytest.raises(ValueError,match="Studio"):
        acceptance.freeze(design,{},{})


def test_dependency_tamper_and_untrusted_url(tmp_path,monkeypatch):
    monkeypatch.setenv("STUDIO_ASSETS_OFFLINE","1")
    with pytest.raises(KeyError):
        web_assets.cached("https://example.invalid","x",tmp_path)
    path="LICENSE"
    (tmp_path/web_assets.PACKAGES[web_assets.THREE][path]).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        web_assets.cached(web_assets.THREE,path,tmp_path)
    with pytest.raises(ValueError):
        Sandbox(tmp_path).write_files([dict(path="a.js",content="X"*200001)],["a.js"],source="verified_dependency")


def test_visual_evidence_cannot_be_omitted():
    baseline=dict(visual_review=True)
    report=dict(test_summary=dict(passed=1),baseline=baseline,acceptance_digest="a",
                commit_sha="c",smoke_scenarios=[],visual_review=dict(passed=True,
                    views=[dict(screenshot="a",issues=[]),dict(screenshot="b",issues=[])]))
    report["checks"]=acceptance.evidence(report,dict(visual_review=True,baseline=baseline,acceptance_digest="a"),1)
    assert acceptance.valid_evidence(report,"c","a")
    report["checks"].pop()
    assert not acceptance.valid_evidence(report,"c","a")
    assert PROJECT_ROUTER.route("普通 Web 单页投票系统").selected_template_id=="web-crud-mvp"


def test_web_search_auth_and_untrusted_results(monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def stream(method,url,**kwargs):
        assert url == "https://api.search.brave.com/res/v1/web/search"
        assert kwargs["headers"]["X-Subscription-Token"]=="test-token"
        assert kwargs["follow_redirects"] is False
        assert kwargs["params"]["q"]=="WebGL testing"
        yield httpx.Response(200,request=httpx.Request(method,url),json={"web":{"results":[
            dict(title="<b>Rendering</b>",url="https://example.org/docs",description="Read the manual"),
            dict(title="unsafe",url="javascript:alert(1)") ]}})

    monkeypatch.setenv("BRAVE_SEARCH_API_KEY","test-token")
    monkeypatch.setattr(httpx,"stream",stream)
    assert research.fetch("WebGL","qa")==[dict(title="Rendering",url="https://example.org/docs",
                                               summary="Read the manual")]
    with pytest.raises(ValueError):
        research.fetch("my private project","qa")


def test_dependency_offline_integrity_and_baseline(tmp_path,monkeypatch):
    import hashlib
    content="export const BUILD = 1;"
    digest=hashlib.sha256(content.encode()).hexdigest()
    monkeypatch.setitem(web_assets.PACKAGES,web_assets.THREE,{"asset.js":digest})
    monkeypatch.setenv("STUDIO_ASSETS_OFFLINE","1")
    (tmp_path/digest).write_text(content,encoding="utf8")
    box=Sandbox(tmp_path/"work")
    web_assets.install(box,tmp_path)
    key=web_assets.PREFIX+"asset.js"
    assert web_assets.verified_files(box.root)[key]==content
    (box.root/key).write_text("bad",encoding="utf8")
    with pytest.raises(ValueError):
        web_assets.pins(box.root)


def test_visual_failure_reaches_qa(monkeypatch):
    from backend.studio.flow import reconcile
    monkeypatch.setattr(visual_review,"review",lambda *_:dict(name="visual",passed=False,
        views=[dict(size=[390,844],issues=["horizontal overflow"])]))
    row=visual_review.run(Mock(),dict(run_id="r",options=dict(timeout=3)),Mock())
    report=dict(test_summary=dict(exit_code=0,passed=1),commit_sha="sha",acceptance=[row])
    issues=reconcile([],report)
    assert any(item["key"]=="acceptance:visual" and "390px" in item["evidence"] for item in issues)
