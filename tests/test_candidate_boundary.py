import pytest
from backend.studio.candidate import promote
from backend.studio.sandbox import Sandbox


def test_dirty_and_stale(tmp_path):
    path = tmp_path / "test_x.py"
    path.write_text("dirty")
    snapshot = lambda: {"test_x.py": path.read_text()}
    before = snapshot()
    for updated in [
        {},
        {"test_x.py": "pass"},
        {"TEST_X.py": "pass"},
        {"renamed.py": "pass"},
    ]:
        with pytest.raises(ValueError):
            promote(
                Sandbox(tmp_path),
                before,
                updated,
                list(updated),
                list(before),
                snapshot,
            )
        assert path.read_text() == "dirty"
    path.write_text("concurrent")
    with pytest.raises(ValueError):
        promote(
            Sandbox(tmp_path), before, {"test_x.py": "pass"}, list(before), [], snapshot
        )
    assert path.read_text() == "concurrent"


def test_link_and_empty(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    target = source / "target"
    target.write_text("original")
    try:
        (tmp_path / "escape").symlink_to(target)
        name = "escape"
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # A directory junction exercises the same reparse boundary without elevation.
        import _winapi
        _winapi.CreateJunction(str(source), str(tmp_path / "escape"))
        name = "escape/target"
    for allowed in [[], [name]]:
        with pytest.raises(ValueError):
            promote(Sandbox(tmp_path), {}, {name: "new"}, allowed, [], lambda: {})
    assert target.read_text() == "original"


def test_hidden_candidate_changes(tmp_path):
    from backend.studio.candidate import verify_tree

    expected = {"src/app.py": "x=1"}
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x=1")
    verify_tree(tmp_path, expected)
    (tmp_path / ".other").write_bytes(b"unexpected")
    with pytest.raises(ValueError):
        verify_tree(tmp_path, expected)
