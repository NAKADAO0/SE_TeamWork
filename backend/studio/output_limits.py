"""One approval per interrupted operation. Never change the shared model route."""
import json
from contextlib import closing, contextmanager
from contextvars import ContextVar
from uuid import uuid4

from ..app.planner.providers import output_policy
from .chat_ledger import Blocked

MAX_OUTPUT = 32768
execution_retry = ContextVar("execution_retry", default=None)


class Truncated(Blocked):
    def __init__(self, key, current, ceiling, label):
        super().__init__("output_truncated", key)
        self.args[0].update(current=current, next_limit=min(current * 2, ceiling) if current < ceiling else None,
                            label=label, request_id=uuid4().hex)

    def __str__(self):
        return f"输出达到 {self.args[0]['current']} Token，已暂停等待确认"


def approve(stop, expand, note=""):
    limit = stop["next_limit"] if expand else stop["current"]
    if not limit:
        raise ValueError("已达到单次输出上限，请精简重试或人工调整")
    return dict(node=stop["node"], limit=limit, note=note.strip())


class Policy:
    def __init__(self, key, retry, label):
        self.key = key
        self.label = label or key
        self.retry = retry if retry and retry["node"] == key else None

    def limit(self, default, ceiling=MAX_OUTPUT):
        if not self.retry:
            return default
        return min(self.retry["limit"], max(default, ceiling))

    def prompt(self, messages):
        if not self.retry:
            return messages
        instruction = ("上次输出被截断。重新生成完整结果，使用短句，删除重复说明，保留全部必要字段、"
                       "需求关联、接口、约束与验收条件。遵守原输出格式。")
        if self.retry["note"]:
            instruction += "\n用户补充的精简建议：" + self.retry["note"]
        return [*messages, dict(role="user", content=instruction)]

    def stop(self, current, ceiling=MAX_OUTPUT):
        raise Truncated(self.key, current, min(MAX_OUTPUT, ceiling), self.label)


@contextmanager
def operation(key, retry=None, label=None):
    token = output_policy.set(Policy(key, retry, label))
    try:
        yield
    finally:
        output_policy.reset(token)


@contextmanager
def interactive(store, rid, key, label, request):
    """Synchronous API actions have no workflow checkpoint. Persist one retry ticket."""
    from fastapi import HTTPException
    from ..workflow import transaction

    headers = request.headers if request else {}
    ticket = headers.get("x-output-request")
    action = headers.get("x-output-action")
    retry = None
    with transaction(store) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS studio_output_stops(
            run_id TEXT, node TEXT, stop TEXT, PRIMARY KEY(run_id, node))""")
        row = db.execute("SELECT stop FROM studio_output_stops WHERE run_id=? AND node=?", (rid, key)).fetchone()
        if row:
            stop = json.loads(row[0])
            if ticket != stop["request_id"] or action not in ("expand", "retry"):
                raise HTTPException(409, stop)
            try:
                retry = approve(stop, action == "expand")
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            db.execute("DELETE FROM studio_output_stops WHERE run_id=? AND node=?", (rid, key))
    try:
        with operation(key, retry, label):
            yield
    except Truncated as exc:
        with transaction(store) as db:
            db.execute("INSERT OR REPLACE INTO studio_output_stops VALUES (?,?,?)",
                       (rid, key, json.dumps(exc.args[0])))
        raise HTTPException(409, exc.args[0]) from exc


def legacy_stops(store, state):
    """Expose the last measured limit on old detailed-design failures without mutating history."""
    if (state.get("status") != "failed" or state.get("stage") != "detailed_design"
            or "finish_reason=length" not in (state.get("error") or "") or not state.get("executions")):
        return {}
    item = state["executions"][-1]
    key = f"detailed_design:{state.get('planning_epoch', 1)}"
    if item["key"] != key or item["status"] != "failed":
        return {}
    from . import chat_models
    config = chat_models.ledger.load(store, state["id"])
    if not config:
        return {}
    with closing(store.connect()) as db:
        row = db.execute("""SELECT reservation, actual, fingerprint FROM chat_model_calls
            WHERE run_id=? AND node='detailed_design' AND status='settled'
            ORDER BY rowid DESC LIMIT 1""", (state["id"],)).fetchone()
    if not row:
        return {}
    try:
        route = chat_models._resolve(config, "detailed_design", "architect")
    except Blocked:
        return {}
    current = json.loads(row[0])["output_tokens"]
    if row[2] != route["fingerprint"] or json.loads(row[1])["output_tokens"] != current:
        return {}
    stop = Truncated(key, current, chat_models.output_ceiling(route), "详细设计").args[0]
    return {key: dict(stop, request_id=item["id"])}
