"""Run confirmed plans directly on the built-in SE Studio execution engine."""
from contextlib import closing
import json
import re
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .studio.executor import STUDIO_EXECUTOR
from .studio import execution_compat
from .studio.execution_api import core_for


class StartRun(BaseModel):
    revision: int = Field(ge=1)
    mode: Literal["demo", "live"]


class Comment(BaseModel):
    text: str = Field(min_length=1, max_length=3000)


class ExecutionDecision(BaseModel):
    token: str = Field(min_length=1, max_length=64)
    decision: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=3000)


def lab1_request(path, payload=None):
    return STUDIO_EXECUTOR.dispatch(path, payload)


def agent_router(store):
    router = APIRouter(prefix="/plans/{pid}/agent-run", tags=["Agent execution"])

    def snapshot(pid, revision, *, latest=False):
        with closing(store.connect()) as db:
            db.execute("BEGIN")
            row = db.execute("""SELECT p.revision,r.document FROM plans p
                JOIN revisions r ON r.plan_id=p.id WHERE p.id=? AND r.revision=?""",
                (pid, revision)).fetchone()
            if not row:
                raise HTTPException(404, "计划修订不存在")
            if latest and row[0] != revision:
                raise HTTPException(409, "请确认最新修订后再派发")
            artifacts = {k: json.loads(body) for k, body in db.execute("""
                SELECT kind,body FROM artifacts WHERE plan_id=? AND revision=?
                AND kind IN ('confirmation','execution','validation')""", (pid, revision))}
        value = artifacts.get("execution") or {}
        execution_id = value.get("execution_plan_id")
        if not execution_id or value.get("compiled") is False or execution_id != (
            artifacts.get("confirmation") or {}
        ).get("execution_plan_id"):
            raise HTTPException(409, "请先确认有效的执行计划")
        plan = dict(json.loads(row[1]), plan_id=pid, revision=revision, status="confirmed")
        return dict(plan_id=pid, revision=revision, status="confirmed", plan=plan, **artifacts)

    def find(pid, revision, run):
        if not re.fullmatch(r"[0-9a-f]{14}", run):
            raise HTTPException(404, "未找到这条运行记录")
        bundle = snapshot(pid, revision)
        if execution_compat.lookup(store,run):
            return f"/api/runs/{run}",execution_compat.view(store,run,bundle)
        route = f"/api/runs/{run}"
        state = lab1_request(route)
        execution = state.get("execution") or {}
        if (state.get("id"), execution.get("plan_id"), execution.get("revision"), execution.get("id")) != (
            run, pid, revision, bundle["execution"]["execution_plan_id"]
        ):
            raise HTTPException(404, "未找到这条运行记录")
        return route, state

    @router.post("", status_code=201)
    def start(pid: str, body: StartRun):
        bundle = snapshot(pid, body.revision, latest=True)
        if body.mode=='live':
            return execution_compat.start(store,pid,bundle)
        return lab1_request("/api/executions", {"bundle": bundle, "mode": body.mode})

    @router.get("/{run}")
    def read(pid: str, run: str, revision: int = Query(ge=1)):
        return find(pid, revision, run)[1]

    @router.post("/{run}/interrupt")
    def interrupt(pid: str, run: str, body: Comment, revision: int = Query(ge=1)):
        note = body.text.strip()
        if not note:
            raise HTTPException(422, "请输入讨论意见")
        route, _ = find(pid, revision, run)
        link=execution_compat.lookup(store,run)
        if link:
            try:
                core_for(store).request_pause(link['rid'],note)
            except ValueError as exc:
                raise HTTPException(409,str(exc)) from exc
            return execution_compat.view(store,run,snapshot(pid,revision))
        return lab1_request(route + "/interrupt", {"text": note})

    @router.post("/{run}/resume")
    def resume(pid: str, run: str, revision: int = Query(ge=1)):
        route, _ = find(pid, revision, run)
        link=execution_compat.lookup(store,run)
        if link:
            execution_compat.launch_real(store,link['rid'])
            return execution_compat.view(store,run,snapshot(pid,revision))
        return lab1_request(route + "/resume", {})

    @router.post("/{run}/decision")
    def decide(pid: str, run: str, body: ExecutionDecision, revision: int = Query(ge=1)):
        route, _ = find(pid, revision, run)
        if execution_compat.lookup(store,run):
            raise HTTPException(409,'真实门禁不能通过旧审批按钮跳过；请使用指定任务的 orchestration-hitl 编辑或批注后重测')
        return lab1_request(route + "/decision", body.model_dump())

    @router.get("/{run}/file")
    def file(pid: str, run: str, task_id: str, index: int = Query(ge=0), revision: int = Query(ge=1)):
        route, _ = find(pid, revision, run)
        if execution_compat.lookup(store,run):
            return execution_compat.read_file(store,run,snapshot(pid,revision),task_id,index)
        return lab1_request(route + "/file?" + urlencode({"task_id":task_id, "index":index}))

    return router
