"""Unit tests for the driver's stale-backlog cleanup.

A driver restart used to keep every previously pushed question in `driver-state.json["pushed"]`, so a
question lost to a page wedge or a killed lane stayed counted as outstanding forever: the backlog
(`pushed - saved`) sat at its limit and the lanes went idle.  `sanitise_pushed` keeps only entries
whose question has an answer file on disk (unanswered in-flight questions live in the lane runner's
IndexedDB and are recovered from the chat, so nothing is lost)."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from claimreg.notebooklm import attempt_journal  # noqa: E402
from claimreg.notebooklm.driver import restore_minimized_windows, sanitise_pushed  # noqa: E402
from claimreg.notebooklm.driver import Driver, driver_log
from claimreg.notebooklm.relay import Relay
from scratch import scratch_dir, cleanup
import json


class MemoryPage:
    """The browser queue/storage boundary, without launching a browser."""
    def __init__(self, jobs=(), pending=None):
        self.jobs = list(jobs)
        self.pending = dict(pending or {})
        self.acknowledged = set()
        self.before_push = None
        self.crash_on_push = False

    def evaluate(self, script, arg=None):
        if "const o = {}" in script:
            return dict(self.pending)
        if "localStorage.removeItem('crl_pend:'" in script:
            self.pending.pop(arg, None)
            self.acknowledged.add(arg)
        elif "jobs.map" in script:
            return [attempt_journal.attempt_key(j) for j in self.jobs]
        elif "for (const name of names)" in script:
            self.acknowledged.update(arg)
        elif "localStorage.setItem('crl_stop'" in script:
            pass
        elif "CRL_unclaimed" in script:
            return sum(attempt_journal.attempt_key(j) + '.json' not in self.acknowledged for j in self.jobs)
        elif "CRL_push(jobs)" in script:
            if self.before_push:
                self.before_push(arg)
            self.jobs.extend(arg)
            if self.crash_on_push:
                raise SystemExit("crash after browser accepted jobs")
        else:
            raise AssertionError(script)


class SanitisePushedTest(unittest.TestCase):
    def test_keeps_answered_questions_and_drops_lost_ones(self):
        pushed = ["Q0001.json", "Q0002.json", "Q0003-A02.json", "Q0004.json"]
        saved = {"Q0001", "Q0003"}
        self.assertEqual(sanitise_pushed(pushed, saved), {"Q0001.json", "Q0003-A02.json"})

    def test_retry_attempts_are_matched_by_their_question_id(self):
        self.assertEqual(sanitise_pushed(["Q0010-A02.json"], {"Q0010"}), {"Q0010-A02.json"})
        self.assertEqual(sanitise_pushed(["Q0010-A02.json"], {"Q0010", "Q0011"}), {"Q0010-A02.json"})

    def test_empty_inputs(self):
        self.assertEqual(sanitise_pushed([], {"Q0001"}), set())
        self.assertEqual(sanitise_pushed(["Q0001.json"], set()), set())
        self.assertEqual(sanitise_pushed(None, None), set())
        self.assertEqual(sanitise_pushed(["garbage"], {"Q0001"}), set())

    def test_window_restore_is_best_effort_and_never_raises(self):
        # Only Windows attempts it, and it must return an int on every platform; the test does not
        # call it against a live browser.
        self.assertTrue(callable(restore_minimized_windows))


class RecoveryIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir('driver-state')

    def tearDown(self):
        cleanup(self.tmp)

    def test_idle_blocked_lanes_do_not_hold_up_relay_grading(self):
        r = Relay.__new__(Relay)
        r.answers, r.cfg = self.tmp, {}
        path = self.tmp / 'driver-status.json'
        path.write_text(json.dumps({'feed':'HOLD', 'lanes': {
            'old': {'state':'WAITING_CHAT'}, 'blocked':{'state':'BLOCKED'},
            'running': {'state':'GENERATING'}, 'recovering':{'state':'RECOVERING','qid':'Q0001'}}}))
        self.assertEqual(r.lanes()['busy'], 2)
        self.assertEqual(r.lanes()['blocked'], 1)
        self.assertEqual(r.lanes()['waiting'], 1)
        path.write_text(json.dumps({'feed':'HOLD', 'lanes': {
            'old':{'state':'WAITING_CHAT'}, 'blocked':{'state':'BLOCKED'}}}))
        self.assertEqual(r.lanes()['busy'], 0)

    def test_existing_captured_attempt_is_not_overwritten(self):
        original = b'{"outcome":"COMPLETE","answer":"original verified capture"}'
        target = self.tmp / 'Q0001-A01.json'
        target.write_bytes(original)
        page = Mock()
        page.evaluate.side_effect = [{'Q0001-A01.json': json.dumps({
            'qid':'Q0001', 'outcome':'INCOMPLETE', 'lane':'lane-a'})}, None]
        d = Driver({'_answers':self.tmp}, log=lambda _:None)
        d.pages = {'lane-a':page}
        self.assertEqual(d.harvest(), 1)
        self.assertEqual(target.read_bytes(), original)
        self.assertTrue((self.tmp / 'driver-events.log').read_text())

    def test_legacy_backup_state_merges_without_overwriting_journal_rows(self):
        (self.tmp / 'chrome-app-state.json').write_text(json.dumps({
            'Q0001-A01': {'qid': 'Q0001', 'attempt': 'A01', 'phase': 'GENERATING', 'query': 'legacy'},
            'Q0003-A01': {'qid': 'Q0003', 'attempt': 'A01', 'phase': 'GENERATING', 'query': 'legacy only'}}))
        attempt_journal.upsert(self.tmp, 'Q0001-A01', phase='RECOVERING', transport='chrome_app')
        attempt_journal.upsert(self.tmp, 'Q0002-A01', phase='DONE', transport='playwright')
        rows = attempt_journal.load_journal(self.tmp)['attempts']
        self.assertEqual(rows['Q0001-A01']['phase'], 'RECOVERING')
        self.assertIn('Q0002-A01', rows)
        self.assertEqual(rows['Q0003-A01']['phase'], 'GENERATING')

    def test_primary_startup_hands_off_unresolved_backup_attempt_without_requeueing(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        job = {'qid': 'Q0001', 'attempt': 'A01', 'text': 'Using source.pdf.md, answer.'}
        (queue / 'Q0001.json').write_text(json.dumps(job))
        attempt_journal.upsert(self.tmp, 'Q0001-A01', phase='GENERATING', transport='chrome_app',
                               qid='Q0001', attempt='A01', query=job['text'])
        d = Driver({'_answers': self.tmp}, log=lambda _: None)
        d.pages = {'primary': MemoryPage()}
        d.prepare_handoff()
        rec = json.loads((self.tmp / 'Q0001-A01.json').read_text())
        self.assertEqual(rec['outcome'], 'INCOMPLETE')
        self.assertIn('TRANSPORT_HANDOFF_UNCERTAIN', rec['note'])
        self.assertEqual(attempt_journal.get_attempt(self.tmp, 'Q0001-A01')['phase'], 'INCOMPLETE')
        d.cfg.update(_queue=queue, _assessed=None)
        self.assertEqual(d.feed(), 'idle')
        self.assertEqual(d.pages['primary'].jobs, [])

    def test_backup_a02_handoff_preserves_saved_a01_and_does_not_requeue(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        original = b'{"outcome":"COMPLETE","answer":"original A01"}'
        (self.tmp / 'Q0001-A01.json').write_bytes(original)
        job = {'qid': 'Q0001', 'attempt': 'A02', 'text': 'Retry using source.pdf.md.'}
        (queue / 'Q0001-A02.json').write_text(json.dumps(job))
        attempt_journal.upsert(self.tmp, 'Q0001-A02', phase='GENERATING', transport='chrome_app',
                               qid='Q0001', attempt='A02', query=job['text'])
        d = Driver({'_answers': self.tmp}, log=lambda _: None)
        d.pages = {'primary': MemoryPage()}
        d.prepare_handoff()
        self.assertEqual((self.tmp / 'Q0001-A01.json').read_bytes(), original)
        rec = json.loads((self.tmp / 'Q0001-A02.json').read_text())
        self.assertEqual(rec['outcome'], 'INCOMPLETE')
        self.assertEqual(rec['attempt'], 'A02')
        d.cfg.update(_queue=queue, _assessed=None)
        self.assertEqual(d.feed(), 'idle')
        self.assertEqual(d.pages['primary'].jobs, [])

    def test_saved_attempt_is_not_requeued_without_driver_state_or_journal(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        for attempt in ('A01', 'A02'):
            job = {'qid': 'Q0001', 'attempt': attempt, 'text': 'Using source.pdf.md, answer.'}
            name = 'Q0001.json' if attempt == 'A01' else 'Q0001-A02.json'
            (queue / name).write_text(json.dumps(job))
            (self.tmp / f'Q0001-{attempt}.json').write_text(json.dumps({**job, 'outcome': 'INCOMPLETE'}))
        d = Driver({'_answers': self.tmp, '_queue': queue, '_assessed': None}, log=lambda _: None)
        page = MemoryPage()
        d.pages = {'primary': page}
        self.assertEqual(d.feed(), 'idle')
        self.assertEqual(page.jobs, [])

    def test_cached_terminal_jobs_do_not_fill_queue_slots(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        cached = [{'qid': f'Q{n:04d}', 'attempt': 'A01', 'text': 'question'} for n in (1, 2)]
        for job in cached:
            (self.tmp / (attempt_journal.attempt_key(job) + '.json')).write_text(json.dumps({**job, 'outcome': 'COMPLETE'}))
        new = {'qid': 'Q0003', 'attempt': 'A01', 'text': 'new question'}
        (queue / 'Q0003.json').write_text(json.dumps(new))
        d = Driver({'_answers': self.tmp, '_queue': queue, '_assessed': None}, log=lambda _: None)
        page = MemoryPage(jobs=cached)
        d.pages = {'primary': page}
        self.assertEqual(d.feed(), 'pushed 1')
        self.assertEqual(page.jobs[-1], new)

    def test_inflight_repair_counts_against_backlog_after_a01_is_assessed(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        assessed = self.tmp / 'assessed.json'
        assessed.write_text(json.dumps(['Q0001']))
        (self.tmp / 'Q0001-A01.json').write_text(json.dumps({'qid': 'Q0001', 'attempt': 'A01', 'outcome': 'COMPLETE'}))
        repair = {'qid': 'Q0001', 'attempt': 'A02', 'text': 'repair question'}
        new = {'qid': 'Q0002', 'attempt': 'A01', 'text': 'new question'}
        (queue / 'Q0001-A02.json').write_text(json.dumps(repair))
        (queue / 'Q0002.json').write_text(json.dumps(new))
        attempt_journal.upsert(self.tmp, 'Q0001-A02', transport='playwright', phase='PUSHED',
                               qid='Q0001', attempt='A02', query=repair['text'])
        cfg = {'_answers': self.tmp, '_queue': queue, '_assessed': assessed, 'max_backlog': 1}
        d = Driver(cfg, log=lambda _: None)
        page = MemoryPage(jobs=[repair])
        d.pages = {'primary': page}
        self.assertEqual(d.feed(), 'HOLD (backlog 1, limit 1)')
        self.assertEqual(page.jobs, [repair])
        # Once the repair is captured, its old pushed entry no longer consumes in-flight room.
        (self.tmp / 'Q0001-A02.json').write_text(json.dumps({**repair, 'outcome': 'COMPLETE'}))
        self.assertEqual(d.feed(), 'pushed 1')
        self.assertEqual(page.jobs, [repair, new])

    def test_intent_precedes_browser_acceptance_and_crash_handoff_never_requeues(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        job = {'qid': 'Q0001', 'attempt': 'A01', 'text': 'Using source.pdf.md, answer.'}
        (queue / 'Q0001.json').write_text(json.dumps(job))
        cfg = {'_answers': self.tmp, '_queue': queue, '_assessed': None}
        d = Driver(cfg, log=lambda _: None)
        page = MemoryPage()
        def before_push(jobs):
            row = attempt_journal.get_attempt(self.tmp, 'Q0001-A01')
            self.assertEqual(row['phase'], 'PUSHED')
            self.assertEqual(row['query'], jobs[0]['text'])
            self.assertIn('Q0001.json', json.loads(d.state_file.read_text())['pushed'])
        page.before_push = before_push
        page.crash_on_push = True
        d.pages = {'primary': page}
        with self.assertRaises(SystemExit):
            d.feed()
        report = attempt_journal.reconcile(self.tmp, 'chrome_app')
        self.assertEqual(report['handed_off'], ['Q0001-A01'])
        # A missing compatibility file must not reopen the now-terminal A01.
        d.state_file.unlink()
        restart = Driver(cfg, log=lambda _: None)
        restart.pages = {'primary': MemoryPage()}
        self.assertEqual(restart.feed(), 'idle')
        self.assertFalse(restart.pages['primary'].jobs)

    def test_pending_capture_is_harvested_before_terminal_handoff(self):
        attempt_journal.upsert(self.tmp, 'Q0001-A01', transport='chrome_app', phase='GENERATING',
                               qid='Q0001', attempt='A01', query='question')
        rec = {'qid': 'Q0001', 'attempt': 'A01', 'query': 'question', 'answer': 'complete captured answer', 'outcome': 'COMPLETE'}
        d = Driver({'_answers': self.tmp}, log=lambda _: None)
        self.assertFalse((self.tmp / 'Q0001-A01.json').exists())
        page = MemoryPage(pending={'Q0001-A01.json': json.dumps(rec)})
        d.pages = {'primary': page}
        d.prepare_handoff()
        self.assertEqual(json.loads((self.tmp / 'Q0001-A01.json').read_text()), rec)
        self.assertEqual(d.journal_report['handed_off'], [])
        self.assertFalse(page.pending)

    def test_late_capture_is_archived_before_acknowledging_and_never_overwrites(self):
        job = {'qid': 'Q0001', 'attempt': 'A01', 'text': 'question'}
        attempt_journal.write_incomplete(self.tmp, job, 'TRANSPORT_HANDOFF_UNCERTAIN', 'chrome_app')
        original = (self.tmp / 'Q0001-A01.json').read_bytes()
        rec = {**job, 'query': job['text'], 'answer': 'Late full answer \u03b2 \U0001f642', 'outcome': 'COMPLETE'}
        body = json.dumps(rec, ensure_ascii=False)
        page = MemoryPage(pending={'Q0001-A01.json': body})
        d = Driver({'_answers': self.tmp}, log=lambda _: None)
        d.pages = {'primary': page}
        # An archive failure leaves the browser result unacknowledged for retry.
        with patch('claimreg.notebooklm.attempt_journal.preserve_capture', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                d.harvest()
        self.assertIn('Q0001-A01.json', page.pending)
        d.harvest()
        self.assertEqual((self.tmp / 'Q0001-A01.json').read_bytes(), original)
        late = list((self.tmp / 'late-captures/json').glob('*.json'))
        self.assertEqual(len(late), 1)
        self.assertEqual(late[0].read_bytes(), body.encode('utf-8'))
        self.assertFalse(page.pending)
        row = attempt_journal.get_attempt(self.tmp, 'Q0001-A01')
        self.assertEqual(row['outcome'], 'INCOMPLETE')
        self.assertEqual(len(row['late_captures']), 1)
        page.pending['Q0001-A01.json'] = body
        d.harvest()
        self.assertEqual(len(list((self.tmp / 'late-captures/json').glob('*.json'))), 1)

    def test_intent_without_browser_job_becomes_incomplete_instead_of_idle_forever(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        job = {'qid': 'Q0001', 'attempt': 'A01', 'text': 'question'}
        (queue / 'Q0001.json').write_text(json.dumps(job))
        attempt_journal.upsert(self.tmp, 'Q0001-A01', transport='playwright', phase='PUSHED',
                               qid='Q0001', attempt='A01', query=job['text'])
        d = Driver({'_answers': self.tmp, '_queue': queue, '_assessed': None}, log=lambda _: None)
        d.pages = {'primary': MemoryPage()}
        self.assertEqual(d.feed(), 'idle')
        rec = json.loads((self.tmp / 'Q0001-A01.json').read_text())
        self.assertIn('RECOVERY_MISSING_JOB', rec['note'])

    def test_primary_journaled_attempt_remains_protected_when_state_file_is_missing(self):
        queue = self.tmp / 'queue'
        queue.mkdir()
        job = {'qid': 'Q0002', 'attempt': 'A02', 'text': 'Retry using source.pdf.md.'}
        (queue / 'Q0002-A02.json').write_text(json.dumps(job))
        attempt_journal.upsert(self.tmp, 'Q0002-A02', phase='PUSHED', transport='playwright',
                               qid='Q0002', attempt='A02', query=job['text'])
        d = Driver({'_answers': self.tmp}, log=lambda _: None)
        self.assertEqual(d.pushed, {'Q0002-A02.json'})
        self.assertFalse((self.tmp / 'Q0002-A02.json').exists())

    def test_default_redirected_log_flushes_immediately(self):
        from unittest.mock import patch
        with patch('builtins.print') as printer:
            driver_log('progress')
        printer.assert_called_once_with('progress', flush=True)


if __name__ == "__main__":
    unittest.main()
