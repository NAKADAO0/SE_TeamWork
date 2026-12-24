import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from backend.studio import resources, runners


@pytest.mark.skipif(not os.getenv("STUDIO_MYSQL"), reason="local MySQL toolchain")
def test_mysql_real(tmp_path):
    import pymysql

    (tmp_path / "tables.sql").write_text("CREATE TABLE samples (id INT PRIMARY KEY, tag VARCHAR(20));")
    (tmp_path / "seed.sql").write_text(
        "INSERT INTO samples VALUES (1,'a;b'); INSERT INTO samples VALUES (2,'x');"
    )
    with resources.Lease(tmp_path, 45) as lease:
        url = resources.prepare(
            lease, dict(provider="sql.mysql", migrations=["tables.sql"], seeds=["seed.sql"]), tmp_path
        )
        d = urlsplit(url)
        with pymysql.connect(
            host=d.hostname, port=d.port, user=d.username, password=d.password, database=d.path[1:]
        ) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT tag FROM samples ORDER BY id")
                assert cursor.fetchall() == (("a;b",), ("x",))
        assert d.password not in lease.redact(url)
    assert not lease.path.exists()


@pytest.mark.skipif(not os.getenv("STUDIO_REDIS"), reason="local Redis toolchain")
def test_real_redis(tmp_path):
    import redis

    with resources.Lease(tmp_path, 12) as lease:
        url = resources.prepare(lease, dict(provider="cache.redis"), tmp_path)
        with redis.Redis.from_url(url) as client:
            assert client.ping()
            assert client.set("once", "1", nx=True, ex=60)
            assert not client.set("once", "2", nx=True)
            assert client.get("once") == b"1"
            assert client.ttl("once") > 0
    assert not lease.path.exists()


def test_jar_selection(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    for name in ("demo.jar", "demo-sources.jar", "demo-javadoc.jar"):
        (folder / name).touch()
    assert runners.boot_jar(tmp_path).name == "demo.jar"
    (folder / "other.jar").touch()
    with pytest.raises(ValueError):
        runners.boot_jar(tmp_path)


def test_impact_and_validation(tmp_path):
    from backend.studio.contracts import Registry

    path = tmp_path / "api.json"
    schema = dict(type="object", required=["id"], properties={"id": {"type": "integer"}})
    api = {
        "openapi": "3.0.3",
        "paths": {
            "/items": {
                "get": {"responses": {"200": {"content": {"application/json": {"schema": schema}}}}}
            }
        },
    }
    path.write_text(json.dumps(api))
    plan = dict(
        contracts=[dict(id="items", source="api.json", kind="openapi", version=1)],
        components=[
            dict(id="server", provides=["items"], consumes=[]),
            dict(id="web", provides=[], consumes=["items"]),
        ],
    )
    registry = Registry(plan, tmp_path)
    registry.http("items", "server", "GET", "/items", 200, None, {"id": 1})
    with pytest.raises(ValueError, match="web"):
        registry.http("items", "server", "GET", "/items", 200, None, {"name": "x"})
    with pytest.raises(ValueError):
        registry.http("items", "web", "GET", "/items", 200, None, {"id": 1})
    assert registry.context(["web"], 10000)["items"]["version"] == 1
    with pytest.raises(ValueError):
        registry.context(["web"], 1)
    path.write_text("{}")
    with pytest.raises(ValueError):
        registry.assert_frozen()


def test_event_state_and_migration(tmp_path):
    from backend.studio.contracts import Registry

    (tmp_path / "event.json").write_text('{"type":"object","required":["key"]}')
    (tmp_path / "state.json").write_text('{"transitions":[["new","confirmed"]]}')
    (tmp_path / "v1.sql").write_text("CREATE TABLE x(id INT);")
    plan = dict(
        components=[dict(id="a", provides=["msg", "state", "db"], consumes=[])],
        contracts=[
            dict(id=k, kind=kind, source=path, version=1)
            for k, kind, path in [
                ("msg", "event", "event.json"),
                ("state", "state", "state.json"),
                ("db", "migration", "v1.sql"),
            ]
        ],
    )
    reg = Registry(plan, tmp_path)
    reg.event("msg", {"key": 1})
    with pytest.raises(ValueError):
        reg.event("msg", {})
    reg.transition("state", "new", "confirmed")
    with pytest.raises(ValueError):
        reg.transition("state", "confirmed", "new")
    assert reg.manifest["db"]["version"] == 1


def test_http_negative_validation_allows_invalid_request_body_only_for_400_422(tmp_path):
    from backend.studio.contracts import Registry

    path = tmp_path / "api.json"
    req_schema = dict(type="object", required=["name"], properties={"name": {"type": "string", "minLength": 1}})
    err_schema = dict(type="object", required=["detail"], properties={"detail": {"type": "string"}})
    ok_schema = dict(type="object", required=["name"], properties={"name": {"type": "string"}})
    api = {
        "openapi": "3.0.3",
        "paths": {
            "/devices": {
                "post": {
                    "requestBody": {"required": True, "content": {"application/json": {"schema": req_schema}}},
                    "responses": {
                        "201": {"content": {"application/json": {"schema": ok_schema}}},
                        "400": {"content": {"application/json": {"schema": err_schema}}},
                        "422": {"content": {"application/json": {"schema": err_schema}}},
                    },
                }
            }
        },
    }
    path.write_text(json.dumps(api))
    plan = dict(
        contracts=[dict(id="items", source="api.json", kind="openapi", version=1)],
        components=[dict(id="server", provides=["items"], consumes=[])],
    )
    registry = Registry(plan, tmp_path)
    # 400/422 intentionally send invalid request bodies, but response body is still validated.
    registry.http("items", "server", "POST", "/devices", 400, {"name": ""}, {"detail": "empty"})
    registry.http("items", "server", "POST", "/devices", 422, {"name": ""}, {"detail": "invalid"})
    with pytest.raises(ValueError, match="detail"):
        registry.http("items", "server", "POST", "/devices", 400, {"name": ""}, {"wrong": 1})
    # Non-400/422 must still enforce requestBody schema strictly.
    with pytest.raises(ValueError, match="minLength"):
        registry.http("items", "server", "POST", "/devices", 201, {"name": ""}, {"name": "a"})


def test_scenario_roles_events_and_cleanup(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from backend.studio.contracts import Registry
    from backend.studio.journeys import run

    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.path, self.headers.get("Cookie"), self.headers.get("X-WF-Time")))
            self.send_response(200)
            self.send_header("Set-Cookie", "id=abc; Path=/")
            self.end_headers()
            self.wfile.write(b'{"result":{"id":7}}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    spec = {
        "steps": [
            dict(op="clock", advance=30),
            dict(target="api", role="admin", path="/start", status=200, extract={"id": "result.id"}),
            dict(target="api", role="user", path="/item/{id}", status=200),
            dict(target="api", role="admin", path="/bad", status=409),
        ],
        "cleanup": [dict(target="api", path="/clean/{id}", status=200)],
    }
    check = dict(driver="http", targets=["api"], check_id="case", mode="mock")
    try:
        with resources.Lease(tmp_path, 5) as lease:
            with pytest.raises(ValueError, match="409"):
                run(
                    spec,
                    check,
                    {"api": f"http://127.0.0.1:{server.server_port}"},
                    lease,
                    Registry({}, tmp_path),
                    {},
                )
        assert received[1] == ("/item/7", None, "30")
        assert received[2][1] == "id=abc"
        assert received[-1][0] == "/clean/7"
        with resources.Lease(tmp_path, 5) as lease:
            with pytest.raises(ValueError):
                run(
                    [dict(target="api", path="/{id}", status=200)],
                    check,
                    {"api": "http://127.0.0.1"},
                    lease,
                    Registry({}, tmp_path),
                    {},
                )
    finally:
        server.shutdown()
        server.server_close()


def test_mode_cannot_be_changed():
    row = dict(
        check_id="cb", status="passed", commit="a", baseline_digest="b", profile="local", mode="mock"
    )
    report = dict(
        baseline=dict(required=["cb"], modes={"cb": "live"}),
        profile="local",
        commit_sha="a",
        acceptance_digest="b",
        checks=[row],
    )
    assert not runners.verify_binding(report, "a", "b")


def test_device_adapter_missing_blocks():
    from backend.studio.blueprint import compile_engineering

    raw = json.loads(Path("examples/engineering-v2.json").read_text("utf8"))["engineering_v2"]
    raw["scenarios"][0]["driver"] = "device"
    assert compile_engineering(raw)["blockers"]


def test_budget_split_and_binding_change(tmp_path):
    from backend.studio.contracts import Registry

    (tmp_path / "a.sql").write_text("SELECT 1")
    (tmp_path / "b.sql").write_text("SELECT 2")
    plan = dict(
        contracts=[dict(id=k, source=k + ".sql", kind="migration", version=1) for k in ("a", "b")],
        components=[dict(id="db", provides=["a", "b"]), dict(id="worker", consumes=["a"])],
    )
    reg = Registry(plan, tmp_path)
    assert set(reg.context(["worker"], 4096)) == {"a"}
    plan["components"][1]["consumes"].append("b")
    with pytest.raises(ValueError):
        Registry(plan, tmp_path).assert_frozen(reg.manifest)


def test_reject_undeclared_consumer_resource_or_mode():
    from backend.studio.blueprint import compile_engineering

    raw = json.loads(Path("examples/engineering-jvm.json").read_text("utf8"))["engineering_v2"]
    check = raw["scenarios"][-1]
    check["targets"] = ["web"]
    with pytest.raises(ValueError):
        compile_engineering(raw)
    check.update(targets=["service"], mode="live", driver="http")
    with pytest.raises(ValueError):
        compile_engineering(raw)


def test_mock_callback_cannot_use_live_driver(tmp_path, monkeypatch):
    from backend.studio.journeys import run

    monkeypatch.delenv("STUDIO_EXTERNAL_LIVE_DRIVER", raising=False)
    with resources.Lease(tmp_path, 1) as lease, pytest.raises(ValueError):
        run(
            [{"op": "callback"}],
            dict(driver="external", mode="live", targets=["a"], check_id="m"),
            {"a": "http://127.0.0.1"},
            lease,
            None,
            {},
        )
