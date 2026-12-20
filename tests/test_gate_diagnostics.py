from backend.studio.codegen.reflector import reflect


def test_compiler_and_python_feedback():
    result = reflect(dict(stdout="src/a.py:42:8: E302 expected 2 blank lines",
                          stderr=r"C:\src\Orders.cs(23,5): error CS1061: missing member"), [])
    python, csharp = result["diagnostics"]
    assert python["line"] == 42 and "PEP 8" in python["suggestion"]
    assert csharp["path"] == r"C:\src\Orders.cs" and csharp["line"] == 23
    assert "公开成员" in csharp["suggestion"] and "missing member" in csharp["reason"]


def test_unknown_preserves_raw_evidence():
    result = reflect(dict(stderr="timeout", timed_out=True), ["recheck"])
    assert result["diagnostics"] == []
    assert result["failure_output"].endswith("timeout") and result["timed_out"]
    assert result["human_comments"] == ["recheck"]
