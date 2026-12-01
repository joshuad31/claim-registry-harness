"""Offline tests for the opt-in Chrome-app NotebookLM transport."""
from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from claimreg.notebooklm import attempt_journal, chrome_app
from claimreg.notebooklm.chrome_app import ChromeAppDriver, ChromeAppError, UIA
from claimreg.notebooklm.ownership import OwnershipLost, TransportOwnership
from scratch import cleanup, scratch_dir


def app_config(**changes):
    app = {
        "launcher": "chrome_proxy.exe", "profile_directory": "Profile 11",
        "app_id": "kjfmejlnnfibknebffpdmphoiomckhdb",
        "window_title": "Test Notebook", "notebook_title": "Test Notebook - Gemini Notebook",
        "notebook_url": "https://notebook.google.com/notebook/test", "lane": "primary",
        "max_generation_seconds": 720, "submit_wait_seconds": 60,
        "recovery_wait_seconds": 0.01, "busy_chat_timeout_seconds": 720,
        "answer_stable_seconds": 0,
    }
    app.update(changes)
    return app


class FakeUIA:
    def __init__(self):
        self.calls = []
        self.turns = 0
        self.query_matches = True
        self.thinking = False
        self.copy_available = False
        self.proxy_hash = ""
        self.answer = "Full answer from the response Copy control."
        self.capture_error = ""
        self.snapshot_error = ""
        self.on_submit = None

    def call(self, action, **fields):
        self.calls.append((action, fields))
        if action == "inspect":
            return {"ok": True, "matching_turns": self.turns, "thinking": self.thinking, "reading": False,
                    "query_value": "", "submit_enabled": True}
        if action == "set_query":
            return {"ok": True, "query_matches": self.query_matches, "query_value": fields.get("query", "")}
        if action == "submit":
            if self.on_submit:
                self.on_submit()
            self.turns += 1
            return {"ok": True, "submitted": True}
        if action == "snapshot":
            if self.snapshot_error:
                raise ChromeAppError(self.snapshot_error)
            return {"ok": True, "matching_turns": self.turns, "copy_available": self.copy_available,
                    "proxy_sha256": self.proxy_hash, "proxy_length": len(self.answer),
                    "thinking": False, "reading": False, "reply_ready": self.copy_available}
        if action == "capture":
            if self.capture_error:
                raise ChromeAppError(self.capture_error)
            return {"ok": True, "answer": self.answer, "answer_chars": len(self.answer),
                    "query_seen_in_user_message": True, "matching_turns": self.turns}
        raise AssertionError(action)


class ChromeAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir("chrome-app")
        self.answers = self.tmp / "answers"
        self.queue = self.answers / "queue"
        self.queue.mkdir(parents=True)
        self.cfg = {"_answers": self.answers, "_queue": self.queue, "_assessed": None,
                    "run_id": "RUN", "max_backlog": 12, "poll_seconds": 0.01,
                    "notebooks": {"primary": "https://notebook.google.com/notebook/test"}}
        self.uia = FakeUIA()

    def tearDown(self):
        cleanup(self.tmp)

    def driver(self, **app_changes):
        with patch("claimreg.notebooklm.chrome_app.validate_config", return_value=app_config(**app_changes)):
            return ChromeAppDriver(self.cfg, log=lambda _: None, uia=self.uia)

    def job(self, qid="Q0001", text="Using source.pdf.md, report the findings in about 900 words or more."):
        path = self.queue / f"{qid}.json"
        path.write_text(json.dumps({"qid": qid, "attempt": "A01", "text": text}), encoding="utf-8")
        return {"qid": qid, "attempt": "A01", "text": text}

    def test_query_readback_mismatch_never_submits_or_records_intent(self):
        d = self.driver()
        job = self.job()
        self.uia.query_matches = False
        with self.assertRaisesRegex(ChromeAppError, "readback"):
            d.submit(job)
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))
        self.assertFalse(d.state_path.exists())
        self.assertFalse(d.driver_state_path.exists())

    def test_existing_chat_draft_is_not_overwritten(self):
        d = self.driver()
        job = self.job()
        original = self.uia.call
        self.uia.call = lambda action, **fields: ({**original(action, **fields), "query_value": "unfinished draft"}
                                                   if action == "inspect" else original(action, **fields))
        with self.assertRaisesRegex(ChromeAppError, "not empty"):
            d.submit(job)
        self.assertFalse(any(a == "set_query" for a, _ in self.uia.calls))

    def test_submission_intent_is_durable_before_send(self):
        d = self.driver()
        job = self.job()

        def check_intent():
            state = json.loads(d.state_path.read_text())
            self.assertEqual(state["Q0001-A01"]["phase"], "SUBMITTING")
            self.assertEqual(state["Q0001-A01"]["query"], job["text"])

        self.uia.on_submit = check_intent
        d.submit(job)
        self.assertEqual(d.state["Q0001-A01"]["phase"], "GENERATING")
        self.assertIn("Q0001-A01.json", json.loads(d.driver_state_path.read_text())["pushed"])

    def test_repeated_question_uses_baseline_and_captures_only_new_turn(self):
        d = self.driver()
        job = self.job()
        self.uia.turns = 1
        self.uia.copy_available = True
        self.uia.proxy_hash = "stable-hash"
        d.submit(job)
        self.assertEqual(d.state["Q0001-A01"]["baseline_matches"], 1)
        self.assertEqual(d.poll_current(), "READY")
        capture = [f for a, f in self.uia.calls if a == "capture"][0]
        self.assertEqual(capture["baseline_matches"], 1)
        rec = json.loads((self.answers / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "COMPLETE")
        self.assertEqual(rec["answer"], self.uia.answer)
        self.assertTrue(rec["query_seen_in_user_message"])

    def test_completion_requires_copy_control_and_stable_proxy(self):
        d = self.driver(answer_stable_seconds=0.02)
        job = self.job()
        d.submit(job)
        self.uia.copy_available = True
        self.uia.proxy_hash = "one"
        self.assertEqual(d.poll_current(), "CAPTURING")
        self.uia.proxy_hash = "two"
        self.assertEqual(d.poll_current(), "CAPTURING")
        time.sleep(0.03)
        self.uia.proxy_hash = "two"
        self.assertEqual(d.poll_current(), "READY")
        self.assertTrue((self.answers / "Q0001-A01.json").exists())

    def test_copy_visible_but_unstable_answer_still_obeys_generation_deadline(self):
        d = self.driver(answer_stable_seconds=3)
        job = self.job()
        d.submit(job)
        submitted = d.state['Q0001-A01']['submit_wall']
        self.uia.copy_available = True
        self.uia.proxy_hash = 'one'
        with patch('claimreg.notebooklm.chrome_app.time.time', return_value=submitted + 719):
            self.assertEqual(d.poll_current(), 'CAPTURING')
        self.uia.proxy_hash = 'two'
        with patch('claimreg.notebooklm.chrome_app.time.time', return_value=submitted + 720):
            self.assertEqual(d.poll_current(), 'BLOCKED')
        rec = json.loads((self.answers / 'Q0001-A01.json').read_text())
        self.assertEqual(rec['outcome'], 'INCOMPLETE')
        self.assertIn('GENERATION_TIMEOUT', rec['note'])
        self.assertIsNone(d.current)
        self.assertFalse(any(a == 'capture' for a, _ in self.uia.calls))

    def test_recovery_with_copy_visible_and_changing_text_stops_at_original_deadline(self):
        d = self.driver(answer_stable_seconds=3)
        job = self.job()
        d.state['Q0001-A01'] = {'qid': 'Q0001', 'attempt': 'A01', 'query': job['text'],
                                'baseline_matches': 0, 'phase': 'GENERATING', 'submit_wall': 1000}
        clock = [1719.0]
        self.uia.turns = 1
        self.uia.copy_available = True
        self.uia.proxy_hash = 'copy-visible'
        with patch('claimreg.notebooklm.chrome_app.time.time', side_effect=lambda: clock[0]), \
                patch('claimreg.notebooklm.chrome_app.time.sleep', side_effect=lambda t: clock.__setitem__(0, clock[0] + t)):
            d.recover()
        self.assertEqual(clock[0], 1720)
        self.assertIn('GENERATION_TIMEOUT', json.loads((self.answers / 'Q0001-A01.json').read_text())['note'])
        self.assertFalse(any(a == 'submit' for a, _ in self.uia.calls))

    def test_capture_failure_is_incomplete_and_preserves_queue(self):
        d = self.driver()
        job = self.job()
        d.submit(job)
        self.uia.copy_available = True
        self.uia.proxy_hash = "stable"
        self.uia.capture_error = "CLIPBOARD_UNSAFE"
        self.assertEqual(d.poll_current(), "BLOCKED")
        rec = json.loads((self.answers / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "INCOMPLETE")
        self.assertIn("CAPTURE_FAILED", rec["note"])
        self.assertTrue((self.queue / "Q0001.json").exists())

    def test_handoff_marks_uncertain_primary_attempt_incomplete_without_submitting(self):
        self.job()
        (self.answers / "driver-state.json").write_text(json.dumps({"pushed": ["Q0001.json"]}))
        d = self.driver()
        report = d.handoff()
        self.assertEqual(report["eligible"], [])
        self.assertEqual(len(report["uncertain"]), 1)
        rec = json.loads((self.answers / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "INCOMPLETE")
        self.assertIn("TRANSPORT_HANDOFF_UNCERTAIN", rec["note"])
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))

    def test_handoff_does_not_preempt_backup_recovery_state(self):
        job = self.job()
        (self.answers / "driver-state.json").write_text(json.dumps({"pushed": ["Q0001.json"]}))
        d = self.driver()
        d.state["Q0001-A01"] = {"qid": "Q0001", "attempt": "A01", "query": job["text"],
                                "baseline_matches": 0, "phase": "GENERATING"}
        report = d.handoff()
        self.assertEqual(report["uncertain"], [])
        self.assertFalse((self.answers / "Q0001-A01.json").exists())

    def test_handoff_reconciles_journaled_primary_attempt_without_resubmitting(self):
        job = self.job()
        attempt_journal.upsert(self.answers, "Q0001-A01", phase="GENERATING", transport="playwright",
                               qid="Q0001", attempt="A01", query=job["text"])
        d = self.driver()
        report = d.handoff()
        self.assertIn("Q0001-A01", d.journal_report["handed_off"])
        self.assertEqual(report["uncertain"], [])
        rec = json.loads((self.answers / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "INCOMPLETE")
        self.assertIn("TRANSPORT_HANDOFF_UNCERTAIN", rec["note"])
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))

    def test_active_journal_attempt_is_not_requeued(self):
        job = self.job()
        d = self.driver()
        d.state["Q0001-A01"] = {"qid": "Q0001", "attempt": "A01", "query": job["text"],
                                "phase": "GENERATING", "transport": "chrome_app"}
        self.assertIsNone(d.next_job())

    def test_existing_answer_is_never_overwritten(self):
        target = self.answers / "Q0001-A01.json"
        original = b'{"outcome":"COMPLETE","answer":"original"}'
        target.write_bytes(original)
        d = self.driver()
        d.write_record(d.base_record({"qid": "Q0001", "attempt": "A01", "text": "q"}, "INCOMPLETE", "new"))
        self.assertEqual(target.read_bytes(), original)

    def test_recovery_missing_turn_is_incomplete_without_resubmitting(self):
        d = self.driver()
        job = self.job()
        d.state["Q0001-A01"] = {"qid": "Q0001", "attempt": "A01", "query": job["text"],
                                "baseline_matches": 0, "phase": "SUBMITTING"}
        d.save_state()
        d.recover()
        rec = json.loads((self.answers / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "INCOMPLETE")
        self.assertIn("RECOVERY_MISSING_TURN", rec["note"])
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))

    def test_recovery_visible_turn_reapplies_stability_before_capture(self):
        d = self.driver(answer_stable_seconds=0.02)
        job = self.job()
        self.uia.turns = 1
        self.uia.copy_available = True
        self.uia.proxy_hash = "stable-response"
        d.state["Q0001-A01"] = {"qid": "Q0001", "attempt": "A01", "query": job["text"],
                                "baseline_matches": 0, "phase": "GENERATING", "submit_wall": time.time()}
        d.save_state()
        with patch("claimreg.notebooklm.chrome_app.time.sleep", return_value=None):
            d.recover()
        self.assertTrue((self.answers / "Q0001-A01.json").exists())
        self.assertGreaterEqual(sum(a == "snapshot" for a, _ in self.uia.calls), 2)
        self.assertEqual(sum(a == "capture" for a, _ in self.uia.calls), 1)
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))

    def test_persistent_ui_error_has_a_deadline_and_preserves_attempt(self):
        d = self.driver(ui_error_timeout_seconds=0.01)
        job = self.job()
        d.current = job
        d.state["Q0001-A01"] = {"qid": "Q0001", "attempt": "A01", "query": job["text"],
                                "baseline_matches": 0, "phase": "GENERATING", "submit_wall": time.time()}
        d.save_state()
        self.uia.snapshot_error = "persistent UIA failure"
        with self.assertRaisesRegex(ChromeAppError, "persistent UIA failure"):
            d.loop(max_seconds=0.2, poll=0.001)
        rec = json.loads((self.answers / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "INCOMPLETE")
        self.assertIn("UI_ERROR_TIMEOUT", rec["note"])
        self.assertIsNone(d.current)
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))

    def test_stop_terminates_current_attempt_during_persistent_ui_error(self):
        d = self.driver(ui_error_timeout_seconds=999)
        job = self.job()
        d.current = job
        d.state["Q0001-A01"] = {"qid": "Q0001", "attempt": "A01", "query": job["text"],
                                "baseline_matches": 0, "phase": "GENERATING", "submit_wall": time.time()}
        d.save_state()
        (self.queue / "STOP").write_text("stop")
        self.uia.snapshot_error = "persistent UIA failure"
        d.loop(max_seconds=0.2, poll=0.001)
        rec = json.loads((self.answers / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "INCOMPLETE")
        self.assertIn("STOP_DURING_UI_ERROR", rec["note"])
        self.assertIsNone(d.current)

    def test_older_generation_waits_without_submitting(self):
        d = self.driver()
        self.job()
        self.uia.thinking = True
        d.loop(max_seconds=0.05, poll=0.001)
        self.assertEqual(json.loads(d.status_path.read_text())["lanes"]["primary"]["state"], "WAITING_CHAT")
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))

    def test_stop_exits_without_submitting_and_backlog_holds(self):
        d = self.driver()
        (self.queue / "STOP").write_text("stop")
        d.loop(max_seconds=1, poll=0.001)
        self.assertFalse(any(a == "submit" for a, _ in self.uia.calls))
        (self.queue / "STOP").unlink()
        self.cfg["_assessed"] = self.answers / "assessed.json"
        self.cfg["_assessed"].write_text("[]")
        (self.answers / "Q0000-A01.json").write_text('{"qid":"Q0000"}')
        self.cfg["max_backlog"] = 1
        d2 = self.driver()
        self.assertEqual(d2.backlog(), 1)
        d2.loop(max_seconds=0.2, poll=0.001)
        self.assertEqual(json.loads(d2.status_path.read_text())["feed"], "HOLD (backlog 1, limit 1)")


class UIABindingTest(unittest.TestCase):
    def test_fatal_binding_error_is_not_retried_during_launch(self):
        tmp = scratch_dir('uia-binding-fatal')
        self.addCleanup(cleanup, tmp)
        uia = FakeUIA()
        uia.call = unittest.mock.Mock(side_effect=chrome_app.ChromeAppBindingError('WINDOW_BINDING_LOST'))
        with patch('claimreg.notebooklm.chrome_app.validate_config', return_value=app_config()):
            d = ChromeAppDriver({'_answers': tmp, '_queue': tmp}, uia=uia)
        with patch('claimreg.notebooklm.chrome_app.subprocess.Popen') as launch:
            with self.assertRaises(chrome_app.ChromeAppBindingError):
                d.launch()
        self.assertEqual(uia.call.call_count, 1)
        self.assertEqual(launch.call_count, 1)

    def test_config_resolves_full_profile_path_and_passes_it_to_helper(self):
        tmp = scratch_dir('uia-profile-path')
        self.addCleanup(cleanup, tmp)
        cfg = {'_answers': tmp, 'notebooks': {'primary': 'url'},
               'chrome_app': {'launcher': str(Path(sys.executable)), 'window_title': 'Notebook',
                              'notebook_title': 'Notebook - Gemini Notebook'}}
        app = chrome_app.validate_config(cfg)
        self.assertTrue(Path(app['profile_path']).is_absolute())
        self.assertEqual(Path(app['profile_path']).name, 'Profile 11')
        requests = []
        def fake_run(argv, **kwargs):
            requests.append(json.loads(Path(argv[argv.index('-RequestPath') + 1]).read_text(encoding='utf-8-sig')))
            return SimpleNamespace(returncode=2, stdout=json.dumps({'ok': False, 'fatal': True, 'error': 'PROFILE_PATH_MISMATCH'}), stderr='')
        with patch('claimreg.notebooklm.chrome_app.subprocess.run', side_effect=fake_run):
            with self.assertRaises(chrome_app.ChromeAppBindingError):
                UIA({**app, '_answers': tmp}, lambda _: None).call('ensure_accessibility')
        self.assertEqual(requests[0]['profile_path'], app['profile_path'])

    def test_verified_window_handle_is_bound_and_reused(self):
        tmp = scratch_dir("uia-binding")
        self.addCleanup(cleanup, tmp)
        cfg = {"_answers": tmp, "window_title": "Notebook", "notebook_title": "Notebook - Gemini Notebook",
               "notebook_url": "https://notebook.google.com/notebook/test", "profile_directory": "Profile 11"}
        requests = []
        responses = [
            {"ok": True, "window_handle": 12345, "window_title": "Notebook", "notebook_title": cfg["notebook_title"]},
            {"ok": True, "query_value": "", "submit_enabled": True, "matching_turns": 0},
        ]

        def fake_run(argv, **_kwargs):
            request_path = Path(argv[argv.index("-RequestPath") + 1])
            requests.append(json.loads(request_path.read_text(encoding="utf-8-sig")))
            return SimpleNamespace(returncode=0, stdout=json.dumps(responses.pop(0)), stderr="")

        with patch("claimreg.notebooklm.chrome_app.subprocess.run", side_effect=fake_run):
            uia = UIA(cfg, lambda _: None)
            uia.call("ensure_accessibility")
            uia.call("inspect", query="test")
        self.assertEqual(requests[0]["action"], "ensure_accessibility")
        self.assertEqual(requests[1]["window_handle"], 12345)


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir("transport-owner")
        self.cfg = {"_answers": self.tmp, "run_id": "RUN"}

    def tearDown(self):
        cleanup(self.tmp)

    def test_live_owner_blocks_second_transport(self):
        with TransportOwnership(self.cfg, "playwright"):
            with self.assertRaisesRegex(RuntimeError, "ownership lock"):
                TransportOwnership(self.cfg, "chrome_app", lock_timeout_seconds=0.05).acquire()

    def test_released_lifetime_lock_allows_next_owner(self):
        with TransportOwnership(self.cfg, "playwright"):
            pass
        with TransportOwnership(self.cfg, "chrome_app") as owner:
            self.assertEqual(owner.record["transport"], "chrome_app")

    def test_live_owner_with_old_heartbeat_is_not_replaced(self):
        path = self.tmp / "transport-owner.json"
        path.write_text(json.dumps({"token": "old", "transport": "playwright", "pid": os.getpid(),
                                    "started_at": "2000-01-01T00:00:00Z", "heartbeat": "2000-01-01T00:00:00Z"}))
        with self.assertRaisesRegex(RuntimeError, "already running"):
            TransportOwnership(self.cfg, "chrome_app").acquire()

    def test_heartbeat_verifies_ownership_token(self):
        with TransportOwnership(self.cfg, "playwright") as owner:
            record = json.loads((self.tmp / "transport-owner.json").read_text())
            record["token"] = "different-owner"
            (self.tmp / "transport-owner.json").write_text(json.dumps(record))
            with self.assertRaisesRegex(OwnershipLost, "record changed"):
                owner.heartbeat()

    def test_stale_owner_is_replaced_and_handoff_logged(self):
        path = self.tmp / "transport-owner.json"
        path.write_text(json.dumps({"token": "old", "transport": "playwright", "pid": 99999999,
                                    "started_at": "2000-01-01T00:00:00Z", "heartbeat": "2000-01-01T00:00:00Z"}))
        with TransportOwnership(self.cfg, "chrome_app") as owner:
            self.assertEqual(owner.record["transport"], "chrome_app")
        self.assertFalse(path.exists())
        self.assertIn("replacing dead owner", (self.tmp / "transport-events.log").read_text())


class DispatchTest(unittest.TestCase):
    def test_driver_run_dispatches_only_when_chrome_app_is_explicit(self):
        from claimreg.notebooklm import driver
        cfg = {"transport": "chrome_app"}
        with patch("claimreg.notebooklm.chrome_app.run") as backup:
            driver.run(cfg, max_seconds=1)
        backup.assert_called_once_with(cfg, max_seconds=1)
        with self.assertRaisesRegex(ValueError, "unknown NotebookLM transport"):
            driver.run({"transport": "not_a_transport"})


@unittest.skipUnless(os.name == "nt", "Chrome app config validation is Windows-only")
class ConfigTest(unittest.TestCase):
    def test_multi_notebook_and_missing_titles_are_rejected(self):
        base = {"_answers": ".", "_queue": ".", "notebooks": {"a": "u", "b": "v"}, "chrome_app": {}}
        with self.assertRaisesRegex(ChromeAppError, "single-lane"):
            chrome_app.validate_config(base)
        base["notebooks"] = {"a": "u"}
        with self.assertRaisesRegex(ChromeAppError, "window_title"):
            chrome_app.validate_config(base)


if __name__ == "__main__":
    unittest.main()
