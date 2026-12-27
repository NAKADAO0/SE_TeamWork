import pytest
from backend.studio import preflight as pf, qa_incremental as qa
from backend.studio.sandbox import Sandbox


def test_contract_before_generation_and_review():
    design = dict(repo_layout=[dict(path=p) for p in ("app/routes.py","app/services.py")],
                  api_contracts=[dict(method="POST", path=p, response_schema={"loan":"借阅对象","book":"图书对象"})
                                 for p in ("/api/loans", "/api/loans/{id}/return")])
    contracts = pf.service_contracts(design)
    assert contracts == {"create_loan":["loan","book"], "return_loan":["loan","book"]}
    assert "create_loan" in pf.contract_note(contracts)
    contract = {"create_loan":contracts["create_loan"]}
    for kind in ("Loan","tuple[Loan,list[Book]]","tuple[Book,Loan]"):
        assert pf.check_contracts(contract,"app/services.py",f"def create_loan() -> {kind}: pass")
    assert not pf.check_contracts(contract,"app/services.py","def create_loan() -> tuple[Loan,Book]: pass")
    assert pf.check_contracts(contract,"app/routes.py","loan = services.create_loan()")
    assert not pf.check_contracts(contract,"app/routes.py","loan,book = call_service(services.create_loan)")
    assert pf.service_contracts({}) == {}


def test_retry_key_changes_only_on_new_evidence():
    def key(commit="abc", baseline="v1", diff="one", error="E   assert 400 == 201", secs=3):
        return pf.failure_key(commit,baseline,diff,dict(stdout=f"{error} {secs}s",stderr="coverage"))
    assert key() == key(secs=6)
    assert len({key(), key(commit="new"), key(baseline="v2"), key(diff="two"), key(error="E   assert 403 == 201")}) == 5


def test_selected_real_pytest_and_negative_results(tmp_path):
    path = "tests/test_selected.py"
    pairs = [(None,dict(ac_id="FLOW-01.2"))]
    code = "def test_ac_flow_01_2(): assert True\ndef test_other(): assert False\n"
    files = {"app/__init__.py":"",path:code}
    assert qa.run_browser_checks(files,path,code,pairs,30) is None
    assert "FAILED" in qa.run_browser_checks(files,path,code.replace("True","False"),pairs,30)
    assert qa.run_browser_checks(files,path,code.replace("assert True","import pytest; pytest.skip()"),pairs,30)
    with pytest.raises(ValueError):
        Sandbox(tmp_path).run("python -m pytest",acceptance_nodes=["../outside.py::test_ac_x"])


def test_live_http_fixture(tmp_path):
    for part in ("tests","app"):
        (tmp_path / part).mkdir()
        (tmp_path / part / "__init__.py").touch()
    (tmp_path / "app/main.py").write_text("""from fastapi import FastAPI
app = FastAPI()
@app.get('/')
def home():
    return {'ok': True}
""")
    (tmp_path / "tests/test_live.py").write_text("""import os, httpx
def test_live():
    url = os.environ['LIVE_HTTP_BASE_URL']
    assert url.startswith('http://127.0.0.1:')
    assert httpx.get(url,trust_env=False).json() == {'ok':True}
""")
    result = Sandbox(tmp_path).run("python -m pytest -q",30,measure_coverage=True)
    assert result["passed"] == 1, result


def test_smoke_inputs_cannot_change_expected_outcomes():
    from backend.studio.qa_harness import supplement
    original = [dict(steps=[dict(method="POST",path="/create",expect_status=201,json=None)])]
    filled = supplement(original, {"0.0":{"json":{"title":"new"}}})
    assert filled[0]["steps"][0]["json"]["title"] == "new"
    assert original[0]["steps"][0]["json"] is None
    for key in ("expect_status","assert_json","path","method"):
        with pytest.raises(ValueError):
            supplement(original, {"0.0":{key:"different"}})


def test_revision_rejects_removed_assertions_and_shared_edits():
    from backend.studio.qa_harness import changed_tests
    before = "def test_ac_a(): assert x()"
    assert list(changed_tests(before, "def test_ac_a(): assert y()"))
    for code in ("def test_ac_a(): pass", "def test_ac_b(): assert y()", "x=1\\n"+before):
        with pytest.raises((ValueError,SyntaxError)):
            list(changed_tests(before,code))


def test_prior_matrix_requires_unchanged_test_and_helpers():
    from backend.studio import qa_harness, contract_gate
    source = {"tests/test_x.py":"def test_ac_a(): assert f()", "tests/conftest.py":"def f(): return True"}
    row = dict(ac_id="A", passed=True,evidence="assert f()")
    matrix = dict(version=contract_gate.VERSION,stage="tests",rows=[row],
                  artifact=contract_gate.fingerprint(source),contract=contract_gate.fingerprint({}))
    assert qa_harness.reusable_rows(source, source, matrix, {}) == {"A":row}
    for key in source:
        changed = dict(source)
        changed[key] += " and False"
        assert not qa_harness.reusable_rows(source, changed, matrix, {})
        assert not qa_harness.reusable_rows(changed, changed, matrix, {})
    assert not qa_harness.reusable_rows(source, source, matrix, {"version":2})
