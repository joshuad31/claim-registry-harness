"""Global cache reuse follows effective generation settings, never credentials."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes
from scratch import scratch_dir, cleanup
from claimreg.config import load_config
from claimreg.llm.base import LLMRequest, LLMResponse
from claimreg.llm.providers import QueueProvider
from claimreg.llm.router import LLM
from claimreg.util import read_jsonl, write_json


class CacheSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir('cache-settings')
        fakes.reset()
        fakes.SCRIPTS['api'] = lambda req, prov: {'body': prov.generation_request(req)[1]}
        self.req = LLMRequest(role='assessor', system='same system', user='same user')

    def tearDown(self):
        cleanup(self.tmp)

    def llm(self, **settings):
        write_json(self.tmp / 'project.json', {'roles': {'assessor': 'api'},
                   'providers': {'api': {'type': 'scripted', 'model': 'same-model', 'script': 'api', **settings}},
                   'budget': {'concurrency': 1, 'retries': 0}})
        return LLM(load_config(self.tmp))

    def test_provider_defaults_do_not_reuse_incompatible_cache(self):
        changes = [('temperature', 0, 1), ('max_output_tokens', 1000, 2000),
                   ('json_mode', False, True),
                   ('extra_body', {'thinking': {'type': 'enabled'}}, {'thinking': {'type': 'disabled'}}),
                   ('base_url', 'https://one.example/v1', 'https://two.example/v1'),
                   ('max_tokens_param', 'max_tokens', 'max_completion_tokens')]
        for field, before, after in changes:
            with self.subTest(field=field):
                req = replace(self.req, salt=field)
                left, right = {field: before}, {field: after}
                if field == 'max_tokens_param':
                    left['max_output_tokens'] = right['max_output_tokens'] = 100
                one = self.llm(**left).call(req)
                two = self.llm(**right).call(req)
                self.assertFalse(one.cached)
                self.assertFalse(two.cached)
                self.assertNotEqual(one.key, two.key)

    def test_identical_settings_reuse_answer(self):
        first = self.llm(temperature=0).call(self.req)
        again = self.llm(temperature=0).call(self.req)
        self.assertTrue(again.cached)
        self.assertEqual(first.parsed, again.parsed)
        self.assertEqual(len(fakes.CALLS), 1)

    def test_request_overrides_provider_defaults(self):
        req = replace(self.req, temperature=0, max_output_tokens=100,
                      extra_body={'thinking': {'type': 'disabled'}})
        self.llm(temperature=1, max_output_tokens=200,
                 extra_body={'thinking': {'type': 'enabled'}}).call(req)
        second = self.llm(temperature=2, max_output_tokens=300,
                          extra_body={'thinking': {'type': 'adaptive'}}).call(req)
        self.assertTrue(second.cached)
        self.assertEqual(second.parsed['body']['temperature'], 0)
        self.assertEqual(second.parsed['body']['max_completion_tokens'], 100)
        self.assertEqual(second.parsed['body']['thinking'], {'type': 'disabled'})

    def test_request_extra_body_and_token_limit_changes_miss(self):
        llm = self.llm()
        first = llm.call(replace(self.req, max_output_tokens=100, extra_body={'seed': 1}))
        second = llm.call(replace(self.req, max_output_tokens=200, extra_body={'seed': 1}))
        third = llm.call(replace(self.req, max_output_tokens=200, extra_body={'seed': 2}))
        self.assertEqual(len({first.key, second.key, third.key}), 3)
        self.assertFalse(second.cached or third.cached)

    def test_credentials_prices_and_timeouts_do_not_change_generation_identity(self):
        first = self.llm(api_key_file='SECRET-PATH-ONE', api_key_env='SECRET-ENV-ONE',
                         price_per_mtok_in=1, timeout_s=20).call(self.req)
        second_llm = self.llm(api_key_file='SECRET-PATH-TWO', api_key_env='SECRET-ENV-TWO',
                              price_per_mtok_in=50, timeout_s=900)
        second = second_llm.call(self.req)
        self.assertTrue(second.cached)
        self.assertEqual(first.key, second.key)
        records = '\n'.join(p.read_text(encoding='utf-8') for p in second_llm.cache_dir.rglob('*.json'))
        records += second_llm.log_path.read_text(encoding='utf-8')
        self.assertNotIn('SECRET-', records)

    def test_legacy_api_entry_is_retained_but_not_silently_trusted(self):
        llm = self.llm(temperature=1)
        prov = llm.provider_for('assessor')
        legacy = llm._cache_path(self.req.key(prov.identity))
        write_json(legacy, {'response': LLMResponse(text='{"legacy":true}', parsed={'legacy': True},
                                                  provider='api', model='same-model').to_record()})
        before = legacy.read_bytes()
        current = llm.call(self.req)
        self.assertFalse(current.cached)
        self.assertEqual(current.parsed['body']['temperature'], 1)
        self.assertEqual(legacy.read_bytes(), before)
        self.assertIn('cache_legacy_unverified', [r['status'] for r in read_jsonl(llm.log_path)])

    def test_legacy_cache_in_offline_mode_is_explicit_missing(self):
        llm = self.llm()
        prov = llm.provider_for('assessor')
        old = llm._cache_path(self.req.key(prov.identity))
        write_json(old, {'response': LLMResponse(text='{"legacy":true}', parsed={'legacy': True}).to_record()})
        llm.cfg['offline_cache_only'] = True
        result = llm.call(self.req)
        self.assertEqual(result.parse_error, 'offline cache miss')
        self.assertEqual(result.model, 'cache-only')
        self.assertEqual(fakes.CALLS, [])
        self.assertTrue(old.exists())

    def test_queue_keys_stay_compatible_and_answer_cache_can_be_fallback(self):
        queue = QueueProvider('queue', {'model': 'operator'}, self.tmp)
        self.assertEqual(queue.cache_key(self.req), self.req.key(queue.identity))
        key = queue.cache_key(self.req)
        done = queue.qdir / 'done' / (key + '.txt')
        done.parent.mkdir(parents=True)
        done.write_text('{"operator_answer":true}')
        cfg = self.llm().cfg
        cfg['providers']['queue'] = {'type': 'queue', 'model': 'operator'}
        cfg['roles']['assessor'] = 'queue'
        q = LLM(cfg)
        q.call(self.req)
        cfg['roles']['assessor'] = 'api'
        cfg['cache_fallback_providers'] = ['queue']
        routed = LLM(cfg).call(self.req)
        self.assertTrue(routed.cached)
        self.assertEqual(routed.parsed, {'operator_answer': True})
        self.assertEqual(fakes.CALLS, [])

    def test_effective_identity_is_secret_free_even_for_endpoint_userinfo(self):
        prov = self.llm(base_url='https://hidden-user:hidden-secret@example.test/v1').provider_for('assessor')
        identity = prov.cache_identity(self.req)
        self.assertNotIn('hidden-user', identity)
        self.assertNotIn('hidden-secret', identity)
        self.assertEqual(prov.identity, 'openai:same-model')


if __name__ == '__main__':
    unittest.main()
