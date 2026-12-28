import pytest
from backend.studio import repair_router as router
from test_recovery import engine


def test_shared_budget(engine):
    router.claim(engine, "run", "WP2", "one", 30, 2)
    with pytest.raises(ValueError):
        router.claim(engine, "run", "WP2", "one", 30, 2)
    deadline = router.reserve(engine, "one")
    router.finish(engine, "one", dict(error=""))
    router.claim(engine, "run", "WP2", "two", 1200, 4)
    assert router.reserve(engine, "two") == deadline
    with pytest.raises(ValueError):
        router.reserve(engine, "two")
