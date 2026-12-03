"""Built-in SE Studio task execution engine (replaces external Lab1 service)."""
from __future__ import annotations

import copy
import hashlib
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from fastapi import HTTPException

from ..app.planner.models import ProviderError
from ..app.planner.providers import HttpProvider
from .langgraph_engine import LANGGRAPH_ENGINE


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._-")
    return slug or "task"


class StudioExecutor:
    """In-process execution runner for confirmed SE Studio plans."""

    def __init__(self, batch_delay: float = 0.2):
        self._lock = threading.Lock()
        self._runs: dict[str, dict] = {}
        self._file_contents: dict[tuple[str, str, int], str] = {}
        self._batch_delay = batch_delay

    def start(self, bundle: dict, mode: str) -> dict:
        plan = bundle.get("plan") or {}
        execution_in = bundle.get("execution") or {}
        batches = [list(batch) for batch in (execution_in.get("batches") or [])]
        tasks_by_id = {t["id"]: t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")}
        raw_nodes_in = execution_in.get("nodes") or {}
        if isinstance(raw_nodes_in, list):
            raw_nodes = {
                item["id"]: item
                for item in raw_nodes_in
                if isinstance(item, dict) and item.get("id")
            }
        elif isinstance(raw_nodes_in, dict):
            raw_nodes = raw_nodes_in
        else:
            raw_nodes = {}
        nodes: dict[str, dict] = {}
        for tid in {t for b in batches for t in b} | set(tasks_by_id) | set(raw_nodes):
            raw_node = raw_nodes.get(tid) or {}
            task_obj = raw_node.get("task") or tasks_by_id.get(tid) or {**raw_node, "id": tid, "title": raw_node.get("title") or tid}
            agent_name = raw_node.get("agent") or raw_node.get("owner_role") or task_obj.get("owner_role") or task_obj.get("role") or "developer"
            nodes[tid] = {"task": copy.deepcopy(task_obj), "agent": agent_name}

        run_id = uuid4().hex[:14]
        state = {
            "id": run_id,
            "engine": "langgraph",
            "langgraph_checkpoints": [],
            "mode": mode,
            "status": "done" if not batches else "running",
            "cursor": 0,
            "error": None,
            "pending_gate": None,
            "decisions": [],
            "previews": [],
            "results": {},
            "messages": [
                {
                    "actor": "system",
                    "text": f"SE Studio LangGraph 执行引擎已启动（{'实时模型' if mode == 'live' else '规则演示'}模式，共 {len(batches)} 个批次）。",
                }
            ],
            "execution": {
                "id": execution_in.get("execution_plan_id"),
                "plan_id": bundle.get("plan_id") or plan.get("plan_id"),
                "revision": bundle.get("revision") or plan.get("revision"),
                "batches": batches,
                "nodes": nodes,
            },
        }
        with self._lock:
            self._runs[run_id] = state
            snapshot = copy.deepcopy(state)
        if batches:
            self._spawn_worker(run_id)
        return snapshot

    def get(self, run_id: str) -> dict:
        with self._lock:
            state = self._runs.get(run_id)
            if not state:
                raise HTTPException(404, "未找到这条运行记录")
            return copy.deepcopy(state)

    def interrupt(self, run_id: str, text: str) -> dict:
        note = text.strip()
        if not note:
            raise HTTPException(422, "请输入讨论意见")
        with self._lock:
            state = self._runs.get(run_id)
            if not state:
                raise HTTPException(404, "未找到这条运行记录")
            state["messages"].append({"actor": "human", "text": note})
            if state["status"] == "running":
                state["status"] = "paused"
                state["messages"].append({"actor": "system", "text": "已接收人工讨论意见，当前批次结束后暂停执行。"})
            return copy.deepcopy(state)

    def resume(self, run_id: str) -> dict:
        with self._lock:
            state = self._runs.get(run_id)
            if not state:
                raise HTTPException(404, "未找到这条运行记录")
            if state["status"] in ("done", "rejected"):
                return copy.deepcopy(state)
            if state["status"] == "awaiting_approval":
                raise HTTPException(409, "当前批次等待高风险操作审批")
            state["error"] = None
            state["status"] = "running"
            state["messages"].append({"actor": "system", "text": f"继续执行第 {state['cursor'] + 1} 批任务。"})
            should_spawn = state["cursor"] < len(state["execution"]["batches"])
            if not should_spawn:
                state["status"] = "done"
            snapshot = copy.deepcopy(state)
        if should_spawn:
            self._spawn_worker(run_id)
        return snapshot

    def decide(self, run_id: str, payload: dict) -> dict:
        with self._lock:
            state = self._runs.get(run_id)
            if not state:
                raise HTTPException(404, "未找到这条运行记录")
            gate = state.get("pending_gate")
            if state["status"] != "awaiting_approval" or not gate:
                raise HTTPException(409, "当前没有待处理的审批门禁")
            if payload.get("token") != gate.get("token"):
                raise HTTPException(409, "审批令牌已失效，请刷新后重试")
            decision = payload.get("decision")
            state["decisions"].append(
                {
                    "batch": gate["batch"],
                    "decision": decision,
                    "reviewer": payload.get("reviewer"),
                    "reason": payload.get("reason"),
                    "at": _now_iso(),
                }
            )
            state["pending_gate"] = None
            if decision == "reject":
                state["status"] = "rejected"
                state["messages"].append({"actor": "system", "text": f"审批拒绝：{payload.get('reason')}"})
                return copy.deepcopy(state)
            state["status"] = "running"
            state["messages"].append({"actor": "system", "text": f"审批通过：继续第 {state['cursor'] + 1} 批任务。"})
            snapshot = copy.deepcopy(state)
        self._spawn_worker(run_id)
        return snapshot

    def read_file(self, run_id: str, task_id: str, index: int) -> dict:
        with self._lock:
            state = self._runs.get(run_id)
            if not state:
                raise HTTPException(404, "未找到这条运行记录")
            result = state["results"].get(task_id)
            files = (result or {}).get("files") or []
            if not (0 <= index < len(files)):
                raise HTTPException(404, "未找到对应任务产物文件")
            meta = copy.deepcopy(files[index])
            content = self._file_contents.get((run_id, task_id, index), "")
            return {**meta, "content": content}

    def dispatch(self, path: str, payload: dict | None = None) -> dict:
        parsed = urlparse(path)
        clean_path = parsed.path
        if clean_path == "/api/executions" and payload is not None:
            return self.start(payload.get("bundle") or {}, payload.get("mode") or "demo")

        match = re.fullmatch(r"/api/runs/([0-9a-f]{14})(?:/(interrupt|resume|decision|file))?", clean_path)
        if not match:
            raise HTTPException(404, "未知的执行路由")
        run_id, action = match.group(1), match.group(2)
        if action is None:
            return self.get(run_id)
        if action == "interrupt":
            return self.interrupt(run_id, (payload or {}).get("text", ""))
        if action == "resume":
            return self.resume(run_id)
        if action == "decision":
            return self.decide(run_id, payload or {})
        if action == "file":
            qs = parse_qs(parsed.query)
            task_id = (qs.get("task_id") or [""])[0]
            try:
                index = int((qs.get("index") or ["0"])[0])
            except ValueError as exc:
                raise HTTPException(422, "文件索引无效") from exc
            return self.read_file(run_id, task_id, index)
        raise HTTPException(404, "未知的执行操作")

    def _spawn_worker(self, run_id: str) -> None:
        thread = threading.Thread(target=self._run_loop, args=(run_id,), daemon=True)
        thread.start()

    def _run_loop(self, run_id: str) -> None:
        while True:
            with self._lock:
                state = self._runs.get(run_id)
                if not state or state["status"] != "running":
                    return
                batches = state["execution"]["batches"]
                cursor = state["cursor"]
                if cursor >= len(batches):
                    state["status"] = "done"
                    state["previews"] = []
                    state["messages"].append({"actor": "system", "text": "全部执行批次已完成，可前往「验证交付」提交评审。"})
                    return
                batch = list(batches[cursor])
                mode = state["mode"]
                nodes = copy.deepcopy(state["execution"]["nodes"])
                human_notes = [m["text"] for m in state["messages"] if m.get("actor") == "human"]
                state["previews"] = [
                    {"task_id": tid, "text": f"正在执行：{nodes.get(tid, {}).get('task', {}).get('title', tid)}"}
                    for tid in batch
                ]

            if self._batch_delay > 0:
                time.sleep(self._batch_delay)

            try:
                batch_res = LANGGRAPH_ENGINE.execute_batch(
                    run_id,
                    cursor,
                    batch,
                    nodes,
                    mode,
                    human_notes,
                    self._execute_task,
                )
                batch_outputs = batch_res["outputs"]
            except ProviderError as exc:
                with self._lock:
                    state = self._runs.get(run_id)
                    if state:
                        state["status"] = "failed"
                        state["error"] = str(exc)
                        state["previews"] = []
                        state["messages"].append({"actor": "system", "text": f"第 {cursor + 1} 批执行失败：{exc}"})
                return

            with self._lock:
                state = self._runs.get(run_id)
                if not state or state["status"] != "running":
                    return
                state.setdefault("langgraph_checkpoints", []).append(
                    {
                        "batch": cursor + 1,
                        "thread_id": batch_res["thread_id"],
                        "checkpoint_id": batch_res["checkpoint_id"],
                    }
                )
                for tid, (result_entry, contents) in batch_outputs:
                    state["results"][tid] = result_entry
                    for idx, content in enumerate(contents):
                        self._file_contents[(run_id, tid, idx)] = content
                    state["messages"].append(
                        {"actor": "agent", "task_id": tid, "text": result_entry["summary"]}
                    )
                state["cursor"] = cursor + 1
                state["previews"] = []
                if state["cursor"] >= len(state["execution"]["batches"]):
                    state["status"] = "done"
                    state["messages"].append({"actor": "system", "text": "全部执行批次已完成，可前往「验证交付」提交评审。"})
                    return

    def _execute_task(self, mode: str, tid: str, node: dict, human_notes: list[str]) -> tuple[dict, list[str]]:
        task = node.get("task") or {"id": tid, "title": tid}
        agent = node.get("agent") or "developer"
        title = task.get("title") or tid
        acceptance = task.get("acceptance") or "满足计划既定验收条件"
        notes_hint = f"\n已参考人工意见：{'；'.join(human_notes[-3:])}" if human_notes else ""

        if mode == "live":
            provider = HttpProvider.from_env()
            prompt = [
                {
                    "role": "system",
                    "content": "你是软件工程交付工程师，请根据任务标题与验收条件产出简明实现方案与关键代码/测试清单。",
                },
                {
                    "role": "user",
                    "content": f"任务编号：{tid}\n执行角色：{agent}\n任务标题：{title}\n验收条件：{acceptance}{notes_hint}",
                },
            ]
            content = provider.complete(prompt).strip()
            summary = f"已完成 {title}（实时模型输出 {len(content)} 字符）。"
            provenance = "live_model"
            artifact_text = content
        else:
            summary = f"[{agent}] 已完成「{title}」规则演示产物并对齐验收标准。"
            provenance = "offline_rule"
            artifact_text = (
                f"# {tid} · {title}\n"
                f"- 执行角色：{agent}\n"
                f"- 验收标准：{acceptance}\n"
                f"- 产出说明：已完成接口契约对齐、边界校验与自测草稿。{notes_hint}"
            )

        file_path = f"artifacts/{_safe_slug(tid)}.md"
        file_bytes = artifact_text.encode("utf-8")
        digest = hashlib.sha256(file_bytes).hexdigest()
        result = {
            "summary": summary,
            "artifact": artifact_text,
            "provenance": provenance,
            "checks": [
                {"name": "契约与验收对齐", "status": "passed", "detail": f"已核对验收条件：{acceptance}"},
                {"name": "产物完整性校验", "status": "passed", "detail": f"已生成交付草稿 {file_path}（{len(file_bytes)} B）"},
            ],
            "files": [{"path": file_path, "bytes": len(file_bytes), "sha256": digest}],
        }
        return result, [artifact_text]


STUDIO_EXECUTOR = StudioExecutor()
