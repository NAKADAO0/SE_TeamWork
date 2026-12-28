"""Offline integration probes for project conversation model policy."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from backend.store import PlanStore
from backend.studio import chat_models as models
from backend.studio.codegen import module_coder
from backend.app.planner.providers import HttpProvider, OpenCodeProvider


class Fake:
    name = 'live_llm'
    model = 'test'
    last_usage = dict(prompt_tokens=100, completion_tokens=5, prompt_cache_hit_tokens=60)

    def __init__(self):
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        return '{}' if self.calls == 1 else '{"files":[{"path":"a.py","content":"pass"}],"summary":"ok"}'


class ChatModels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PlanStore(tmp.name + '/data')
        self.config = dict(alpha=dict(executor='managed', endpoint='https://example.invalid/v1',
                                      key_env='EXAMPLE_KEY', model='a', timeout=10, max_tokens=256,
                                      prices=dict(version='v1', input=2, output=3, cached=1)),
                           local=dict(executor='native', model='b', isolated=True, endpoint='http://localhost:9000'))
        patcher = patch.dict(os.environ, WF_CHAT_PROFILES=json.dumps(self.config),
                             WF_CHAT_DEFAULT='alpha', EXAMPLE_KEY='private')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_design_limit_is_scoped_and_respects_profile(self):
        for explicit, expected in ((256, 256), (None, 16384)):
            if explicit is None:
                self.config["alpha"].pop("max_tokens")
                os.environ["WF_CHAT_PROFILES"] = json.dumps(self.config)
            rid = str(expected)
            models.configure(self.store, rid, {})
            with models.scope(self.store, rid):
                provider = models.provider("detailed_design", Fake())
                models.design_output_limit(provider)
                assert provider.max_tokens == expected
                assert models.provider("review", Fake()).max_tokens == (explicit or 8192)
                plan = models.provider("plan")
                with patch.object(HttpProvider, "complete", return_value="ok"):
                    for _ in range(2):
                        plan.complete([])
                        assert plan.backend.max_tokens == expected

    def test_unmetered_plan_default_and_explicit_limit(self):
        from types import SimpleNamespace
        from backend.app.planner.smart_rules import plan_with_provider
        result = SimpleNamespace(status="ok", plan={}, warnings=[], trace=SimpleNamespace())
        for limit, expected in (("", 16384), ("4096", 4096), ("24576", 24576)):
            with patch.dict(os.environ, PM_MAX_TOKENS=limit, PM_BASE_URL="https://example.invalid",
                            PM_API_KEY="test", PM_MODEL="test", LLM_PROVIDER="http"), patch(
                            "backend.app.planner.service.generate", return_value=result) as generate:
                plan_with_provider({}, {}, {}, mode="live_llm")
                assert generate.call_args.args[3].max_tokens == expected
                assert HttpProvider.from_env().max_tokens == (int(limit) if limit else 8192)

    def test_concurrent_reservations_survive_restart(self):
        models.configure(self.store,'r',dict(budget=dict(output_tokens=512)))
        barrier = Barrier(3)
        # Both reservations remain in flight until the third caller is denied.
        send = Barrier(3)
        def compete(i):
            provider = Fake()
            def complete(messages):
                send.wait(5)
                return 'ok'
            provider.complete = complete
            with models.scope(self.store,'r'):
                barrier.wait(5)
                try:
                    models.provider('coding',provider).complete([dict(content='x'*128)])
                    return 1
                except models.Blocked:
                    send.wait(5)
                    return 0
        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(sum(pool.map(compete,range(3))),2)
        usage = models.summary(PlanStore(self.store.path),'r')
        self.assertEqual(usage['settled']['calls'],2)
        self.assertEqual(usage['settled']['cached_tokens'],120)
        self.assertAlmostEqual(usage['settled']['cost'],310/1e6)

    def test_coding_repair_and_opt_in(self):
        for limit in (1,2):
            fake = Fake()
            models.configure(self.store,str(limit),{'budget':{'calls':limit}})
            with models.scope(self.store,str(limit)):
                args = ([{'role':'user','content':'x'*120}],fake)
                if limit==1:
                    with self.assertRaises(models.Blocked):
                        module_coder.generate(*args)
                else:
                    self.assertTrue(module_coder.generate(*args)['files'])
            self.assertEqual(fake.calls,limit)
        with models.scope(self.store,'unconfigured'):
            self.assertIs(models.provider('plan',fake),fake)

    def test_routes_drift_key_rotation_and_timeout(self):
        models.configure(self.store,'r',dict(routes={'coding':'local'},budget={'calls':2}))
        with models.scope(self.store,'r'), patch.object(HttpProvider,'complete',return_value='plan'), \
                patch.object(OpenCodeProvider,'complete',side_effect=TimeoutError), patch.dict(os.environ,EXAMPLE_KEY='new'):
            self.assertEqual(models.provider('plan').complete([]),'plan')
            with self.assertRaises(TimeoutError):
                models.provider('coding').complete([])
            with self.assertRaises(models.Blocked):
                models.provider('plan').complete([])
        usage = models.summary(self.store,'r')
        self.assertNotIn('private',str(usage))
        self.assertNotIn('localhost',str(usage))
        self.assertEqual(usage['unknown'],1)
        self.config['alpha']['model']='changed'
        with patch.dict(os.environ, WF_CHAT_PROFILES=json.dumps(self.config)), self.assertRaises(models.Blocked) as err:
            with models.scope(self.store,'r'):
                models.provider('plan').complete([])
        self.assertEqual(err.exception.code,'route_drift')

    def test_review_batches_and_node_repair(self):
        from backend.ai_code_review import generate_code_review
        from backend.studio.runtime import call_model
        models.configure(self.store,'r',dict(budget={'calls':4}))
        review = json.dumps({name:dict(note='ok',findings=[]) for name in ('quality','logic','dependencies')})
        with models.scope(self.store,'r'), patch.object(HttpProvider,'complete',return_value=review) as send:
            generate_code_review('+line\\n'*9000, [])
            self.assertEqual(send.call_count,3)
            send.return_value = '{}'
            with self.assertRaises(models.Blocked):
                call_model('review',{})
            self.assertEqual(send.call_count,4)
        self.assertEqual(models.summary(self.store,'r')['nodes']['review']['settled']['calls'],4)

    def test_overrun_freezes_and_duplicate_settlement_is_ignored(self):
        from contextlib import closing
        models.configure(self.store, 'r', {})
        fake = Fake()
        fake.last_usage = {'prompt_tokens': 4, 'completion_tokens': 500}
        with models.scope(self.store,'r'):
            models.provider('coding',fake).complete([])
            with self.assertRaises(models.Blocked):
                models.provider('plan',fake).complete([])
        with closing(self.store.connect()) as db:
            call, = db.execute("SELECT id FROM chat_model_calls").fetchone()
        models.ledger.settle(self.store,call,None)
        summary = models.summary(self.store,'r')
        self.assertTrue(summary['frozen'])
        self.assertEqual(summary['settled']['output_tokens'],500)
        self.assertEqual(summary['unknown'],0)
        self.assertEqual(fake.calls,1)

    def test_denied(self):
        for config in ({'routes':{'plan':'bogus'}},{'budget':{'calls':-1}}, {'budget':{'cost':float('nan')}}, {'api_key':'no'}):
            with self.assertRaises(ValueError):
                models.configure(self.store,'r',config)
        models.configure(self.store,'r',dict(routes={'coding':'local'},budget={'strict_cost':True}))
        with models.scope(self.store,'r'), patch.object(OpenCodeProvider,'complete') as call:
            with self.assertRaises(models.Blocked):
                models.provider('coding').complete([])
            call.assert_not_called()

