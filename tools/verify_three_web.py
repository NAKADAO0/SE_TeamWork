"""Exercise Three.js delivery using fixed generation responses, actual browser and Git."""
import io
import json
from pathlib import Path
import tempfile
import zipfile

from playwright.sync_api import sync_playwright

from backend.studio.acceptance import valid_evidence
from backend.studio.execution_core import ExecutionCore
from backend.studio.runners import browser
from backend.studio.sandbox import clean_env
from backend.studio.web_assets import TEMPLATE, pins

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/threejs-web"
TESTS = """from fastapi.testclient import TestClient
from app.main import app


def test_viewer():
    client = TestClient(app)
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/api/palette").json()["cube"] == "#dd563c"
    assert "three.module.min.js" in client.get("/").text
    assert "WebGLRenderer" in client.get("/static/vendor/three/three.module.min.js").text
"""


class Fixture:
    def complete(self, messages, **kwargs):
        task = json.loads(messages[-1]["content"])["task"]
        data = {"app/main.py": (EXAMPLE/"main.py").read_text("utf8"),
                "app/__init__.py": "", "requirements.txt": "fastapi\nuvicorn\npytest\nhttpx\n",
                "static/index.html": (EXAMPLE/"index.html").read_text("utf8"),
                "tests/test_viewer.py": TESTS}
        return json.dumps(dict(files=[dict(path=p,content=data[p]) for p in task["allowed_files"]]))


def blueprint():
    base = ["requirements.txt", "app/__init__.py", "app/main.py"]
    ui = ["static/index.html"]
    qa = ["tests/test_viewer.py"]
    paths = [dict(path=p,role="scaffold") for p in base[:2]]
    paths.extend([dict(path=base[-1],role="contract"),dict(path=ui[0],role="frontend"),
                  dict(path=qa[0],role="test")])
    design = dict(target_stack=dict(backend="fastapi",frontend="threejs",
                                     test_command="python -m pytest -q",
                                     start_command="uvicorn app.main:app --host 127.0.0.1 --port {port}"),
                  repo_layout=paths,api_contracts=[dict(path="/health"),dict(path="/api/palette")],
                  db_ddl=[dict(table="materials",sql="CREATE TABLE materials (name TEXT PRIMARY KEY, color TEXT NOT NULL)")],
                  smoke_scenarios=[dict(name="health",steps=[dict(method="GET",path="/health",
                                          expect_status=200,expect_json=dict(ok=True))])])
    tasks = [dict(id="T0",target_files=base,test_files=[],depends_on=[]),
             dict(id="T1",target_files=ui,test_files=[],depends_on=[dict(task_id="T0")]),
             dict(id="T2",kind="verification",target_files=[],test_files=qa,depends_on=[dict(task_id="T1")])]
    return design, dict(tasks=tasks,workstreams=[
        dict(id=f"WP{i}",layer=i,task_ids=[task["id"]]) for i,task in enumerate(tasks)])


def verify_export(box, directory):
    env = dict(clean_env(),DATABASE_PATH=str(directory/"export.db"))
    proc = box._live_http(env,30)
    try:
        with sync_playwright() as pw:
            instance = pw.chromium.launch(headless=True,executable_path=browser())
            page = instance.new_page()
            page.set_default_timeout(10000)
            page.goto(env["LIVE_HTTP_BASE_URL"])
            page.locator("canvas").wait_for()
            page.click("#add")
            with page.expect_download() as event:
                page.click("#export")
            data = event.value.path().read_bytes()
            assert data[:4] == b"glTF"
            assert page.locator("body").get_attribute("data-meshes") == "2"
            instance.close()
            return len(data)
    finally:
        box._close_live_http(proc)


def main():
    with tempfile.TemporaryDirectory(prefix="studio-three-") as tmp:
        root = Path(tmp)
        engine = ExecutionCore(root/"state",Fixture())
        try:
            result = engine.execute("RUN-3",*blueprint(),dict(template_id=TEMPLATE,timeout=60))
            assert result["status"]=="complete", (result.get("last_error"),result.get("trace",[])[-3:])
            report = result["report"]
            assert valid_evidence(report,report["commit_sha"],report["acceptance_digest"])
            box = engine.workspace("RUN-3")
            with zipfile.ZipFile(io.BytesIO(box.archive())) as package:
                assert set(pins(box.root)).issubset(package.namelist())
            print(json.dumps(dict(visual=report["visual_review"],glb_bytes=verify_export(box,root)),
                             ensure_ascii=False,indent=2))
        finally:
            engine.close()


if __name__ == "__main__":
    main()
