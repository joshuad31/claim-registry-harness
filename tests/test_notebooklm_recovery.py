"""Browser regressions for orphan claims, stale lanes and completion identity.

Run directly for local Chrome tests; no Google account, network service or model calls needed.
Timeouts are accelerated in fixtures only. Production still permits 12-minute generations.
"""
import json
import os
import socketserver
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_notebooklm_driver import HAVE_PW, Handler, NBS
from scratch import cleanup, scratch_dir
from claimreg.notebooklm import driver as D


@unittest.skipUnless(HAVE_PW and (__name__ == "__main__" or os.environ.get("CR_BROWSER_TESTS")),
                     "browser recovery tests: run this file directly, or set CR_BROWSER_TESTS=1")
class RecoveryTest(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.tmp = scratch_dir("nlm-recovery")
        self.srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        nbs = dict(NBS, **{"lane-d": "44444444-4444-4444-4444-444444444444"})
        cfg_path = self.tmp / "driver.json"
        cfg_path.write_text(json.dumps({
            "run_id": "RECOVERY-TEST", "channel": "chrome" if D.find_chrome() else "",
            "answers_dir": "answers", "profile_dir": "profile",
            "lane_options": {"recovery_wait_seconds": 0.1, "busy_chat_timeout_seconds": 0.1},
            "notebooks": {n: "http://127.0.0.1:%d/notebook/%s" % (self.srv.server_address[1], nb)
                          for n, nb in nbs.items()}}))
        self.cfg = D.load(cfg_path)
        self.pw = sync_playwright().start()
        self.logs = []
        self.d = D.Driver(self.cfg, headless=True, log=self.logs.append)
        self.d.start(self.pw)
        self.page = self.d.pages["lane-a"]

    def tearDown(self):
        self.d.ctx.close()
        self.pw.stop()
        self.srv.shutdown()
        self.srv.server_close()
        cleanup(self.tmp)

    def test_multiple_orphan_claims_become_incomplete_without_resending(self):
        self.page.evaluate("""async () => {
          await CRL_tx((jobs, claims) => {
            for (const qid of ['Q0001', 'Q0002']) {
              jobs.push({qid, text: 'Using mock_source.pdf.md, recover ' + qid});
              claims[qid + '-A01'] = {lane: 'lane-a', at: new Date().toISOString()};
            }
          });
        }""")
        self.d.inject("lane-a")
        self.d.loop(max_seconds=1.5, poll=0.05)
        recs = [json.loads(f.read_text()) for f in self.cfg["_answers"].glob("Q*-A*.json")]
        self.assertEqual(len(recs), 2)
        self.assertTrue(all(r["outcome"] == "INCOMPLETE" and "RECOVERY_MISSING_TURN" in r["note"] for r in recs))
        self.assertEqual(self.page.evaluate("() => load().length"), 0, "recovery must not submit duplicates")

    def test_all_four_lanes_complete_and_keep_discover_box_empty(self):
        for i, lane in enumerate(self.d.pages, 1):
            qid = "Q%04d" % i
            (self.cfg["_queue"] / (qid + ".json")).write_text(json.dumps({
                "qid": qid, "lane": lane, "text": "Using mock_source.pdf.md, independent lane %s?" % lane}))
        self.d.loop(max_seconds=14, poll=0.1)
        recs = [json.loads(f.read_text()) for f in self.cfg["_answers"].glob("Q*-A*.json")]
        self.assertEqual({r["lane"] for r in recs}, set(self.d.pages))
        self.assertTrue(all(r["outcome"] == "COMPLETE" and r["query_seen_in_user_message"] for r in recs))
        for pg in self.d.pages.values():
            self.assertEqual(pg.locator('#discover textarea').input_value(), "")

    def test_restart_recaptures_old_completed_answer_with_time_to_check_stability(self):
        self.cfg['lane_options']['recovery_wait_seconds'] = 10
        self.page.evaluate("""async () => {
          const text = 'Using mock_source.pdf.md, recover a completed answer';
          save([{q:text, start:Date.now()-900000, end:Date.now()-800000}]); render();
          await CRL_tx((jobs, claims) => {
            jobs.push({qid:'Q0001', text});
            claims['Q0001-A01'] = {lane:'lane-a', at:new Date(Date.now()-900000).toISOString()};
          });
        }""")
        self.d.inject('lane-a')
        self.d.loop(max_seconds=5, poll=0.05)
        rec = json.loads((self.cfg['_answers'] / 'Q0001-A01.json').read_text())
        self.assertEqual(rec['outcome'], 'COMPLETE')
        self.assertEqual(self.page.evaluate('() => load().length'), 1)

    def test_stop_exits_when_only_an_unowned_old_chat_is_waiting(self):
        self.page.evaluate("""() => {
          save([{q:'Old unfinished question', start:Date.now()-1000, end:Date.now()+86400000}]); render();
        }""")
        (self.cfg['_queue'] / 'STOP').write_text('stop')
        self.d.loop(max_seconds=2, poll=0.05)
        self.assertTrue(any('driver exiting' in line for line in self.logs))
        self.assertEqual(self.page.evaluate('() => load().length'), 1)

    def test_stale_chat_reloads_once_then_blocks_without_deleting_history(self):
        self.page.evaluate("""() => {
          save([{q: 'An old unfinished question', start: Date.now()-1000, end: Date.now()+86400000}]); render();
        }""")
        self.d.loop(max_seconds=2, poll=0.05)
        status = self.d.status("test")
        self.assertEqual(status["lanes"]["lane-a"]["state"], "BLOCKED")
        self.assertIn("unfinished", status["lanes"]["lane-a"]["note"])
        self.assertEqual(self.d.recovery_reloads["lane-a"], 1)
        self.assertEqual(self.page.evaluate("() => load().length"), 1)
        original = self.d.cfg
        self.d.cfg = dict(original, notebooks={"lane-a": original["notebooks"]["lane-a"]})
        try:
            with self.assertRaisesRegex(RuntimeError, "lanes are blocked"):
                self.d.loop(max_seconds=1, poll=0.05)
        finally:
            self.d.cfg = original

    def manual_turn(self, query="Current question", text="Answer text", done=True, age=0):
        self.page.evaluate("""([query, text, done, age]) => {
          clearInterval(CRL.timer); clearInterval(window.CRL_driver); CRL.observer.disconnect();
          CRL_TEST_NOW = Date.now(); Date.now = () => CRL_TEST_NOW;
          document.getElementById('chat').innerHTML = '';
          // Prevent the mock's render timer from replacing this controlled card.
          render = () => {};
          const p = document.createElement('div'); p.className = 'chat-message-pair';
          const u = document.createElement('chat-message'); const c = document.createElement('div');
          c.className = 'from-user-container'; c.innerText = query; u.appendChild(c); p.appendChild(u);
          const m = document.createElement('chat-message');
          m.innerHTML = '<div class="to-user-message-inner-content"><div class="message-text-content"></div></div>';
          m.querySelector('.message-text-content').innerText = text;
          if (done) { const b = document.createElement('button'); b.setAttribute('aria-label','Copy model response to clipboard'); m.appendChild(b); }
          p.appendChild(m); document.getElementById('chat').appendChild(p);
          CRL.job = {qid:'Q0001', text:query, submit_wall:Date.now()-age, submitted_at:new Date().toISOString()};
          CRL.state = 'GENERATING'; CRL.pairEl = p; CRL.lastText = null; CRL.stableSince = null;
        }""", [query, text, done, age])

    def test_long_generation_waits_and_timeout_is_incomplete(self):
        self.manual_turn(done=False, age=193000)
        self.page.evaluate("async () => { await CRL.tick(); }")
        self.assertEqual(self.page.evaluate("() => CRL.state"), "GENERATING")
        self.page.evaluate("async () => { CRL_TEST_NOW += 721000; await CRL.tick(); }")
        self.d.harvest()
        rec = json.loads((self.cfg["_answers"] / "Q0001-A01.json").read_text())
        self.assertEqual(rec["outcome"], "INCOMPLETE")
        self.assertIn("GENERATION_TIMEOUT", rec["note"])

    def test_completion_requires_elapsed_stability_and_equal_length_changes_reset_it(self):
        self.manual_turn(text="abcd")
        self.page.evaluate("async () => { await CRL.tick(); await CRL.tick(); }")
        self.page.evaluate("""async () => {
          CRL_TEST_NOW += 3100;
          CRL.pairEl.querySelector('.message-text-content').innerText = 'wxyz';
          await CRL.tick();
        }""")
        self.assertEqual(self.page.evaluate("() => CRL.state"), "GENERATING")
        self.page.evaluate("async () => { await CRL.tick(); CRL_TEST_NOW += 3100; await CRL.tick(); }")
        self.d.harvest()
        rec = json.loads((self.cfg["_answers"] / "Q0001-A01.json").read_text())
        self.assertEqual((rec["outcome"], rec["answer"]), ("COMPLETE", "wxyz"))

    def test_common_prefix_and_old_identical_turn_are_not_recaptured_as_new(self):
        prefix = "Using mock_source.pdf.md, " + "shared question wording " * 8
        self.manual_turn(query=prefix + "FIRST")
        self.assertFalse(self.page.evaluate("(q) => !!CRL.findPair(q)", prefix + "SECOND"))
        self.page.evaluate("() => { CRL.job.baseline_matches = 1; }")
        self.assertFalse(self.page.evaluate("(q) => !!CRL.findPair(q)", prefix + "FIRST"))

    def test_capture_storage_failure_keeps_job_until_durable_save(self):
        self.manual_turn()
        self.page.evaluate("""async () => {
          const original = CRL.writeOut.bind(CRL); let fail = true;
          CRL.writeOut = async r => { if (fail) { fail = false; throw new Error('storage full'); } return original(r); };
          try { await CRL.failJob(CRL.job, 'test failure'); } catch(e) {}
        }""")
        self.assertEqual(self.page.evaluate("() => [CRL.state, CRL.job.qid]"), ["CAPTURING", "Q0001"])
        self.page.evaluate("async () => { await CRL.tick(); }")
        self.d.harvest()
        self.assertTrue((self.cfg["_answers"] / "Q0001-A01.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
