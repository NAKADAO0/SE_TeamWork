"""Controls limited to the project conversation."""
import os
from fastapi import APIRouter, HTTPException, Request

from . import chat_guard, chat_models, storage
from .execution_api import core_for, _init_lock
from .iteration_api import require_local


def validate(config):
    try:
        return chat_models.validate(config)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc


def router(store):
    api = APIRouter()

    @api.get('/chat-profiles')
    def profiles(request: Request):
        require_local(request)
        return dict(profiles=chat_models.profiles(), default=os.getenv('WF_CHAT_DEFAULT') or 'environment')

    @api.get('/runs/{rid}/chat-governance')
    def summary(rid: str, request: Request):
        require_local(request)
        storage.read(store, rid)
        return dict(**chat_models.summary(store, rid), guard=chat_guard.summary(core_for(store), rid))

    @api.put('/runs/{rid}/chat-governance')
    def configure(rid: str, body: dict, request: Request):
        require_local(request)
        storage.read(store, rid)
        config = validate(body)
        engine = core_for(store)
        with _init_lock:
            worker = store._execution_threads.get(rid)
            lock = engine.locks.get(rid)
            if (worker and worker.is_alive()) or (lock and lock.locked()):
                raise HTTPException(409, '请暂停执行后再保存')
            try:
                return chat_models.configure(store, rid, config)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    @api.post('/runs/{rid}/chat-force-stop', status_code=202)
    def stop(rid: str, request: Request):
        require_local(request)
        storage.read(store, rid)
        engine = core_for(store)
        if not chat_guard.for_run(engine, rid) or engine.read(rid).get('status') != 'running':
            raise HTTPException(409, '没有正在执行的受管任务')
        with engine.db() as db:
            db.execute("INSERT OR REPLACE INTO execution_pause VALUES (?,2,?)", (rid, '强制停止'))
        engine.emit(rid, 'stop.requested', dict(reason='force_stop'))
        chat_guard.cancel(engine, rid)
        return dict(status='stop_requested')

    return api
