"""Supply completed branch coverage to generated FastAPI coverage assertions."""

import os

import coverage
import pytest


def _is_coverage_assertion(item):
    return (
        item.name == "test_fastapi_branch_coverage_gate"
        and item.path.is_relative_to(item.config.rootpath / "tests")
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items):
    items.sort(key=_is_coverage_assertion)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    if not _is_coverage_assertion(item):
        return
    measured = coverage.Coverage.current()
    path = os.environ.get("COVERAGE_FILE")
    if measured is not None and path:
        snapshot = coverage.CoverageData(basename=path)
        snapshot.loads(measured.get_data().dumps())
        snapshot.write()
