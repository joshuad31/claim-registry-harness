"""Opt-in local UI Automation smoke test for the Profile 11 Chrome app.

Set CR_CHROME_APP_TESTS=1, CR_CHROME_APP_WINDOW, CR_CHROME_APP_NOTEBOOK and CR_CHROME_APP_QUERY.
The test inspects only; it never submits a question or changes notebook contents.
"""
from __future__ import annotations

import os
import sys
import tempfile
import json
import subprocess
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimreg.notebooklm.chrome_app import ChromeAppError, UIA


@unittest.skipUnless(os.name == "nt", "UI Automation helper is Windows-only")
class ChromeAppUIAHelperTest(unittest.TestCase):
    def run_fixture(self, case):
        proc = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                               str(Path(__file__).with_name('chrome_app_uia_fixtures.ps1')), '-Case', case],
                              capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        self.assertTrue(result['ok'])
        self.assertFalse(result['real_clipboard_or_browser_accessed'])

    def test_failed_or_racing_copy_never_overwrites_foreign_clipboard(self):
        self.run_fixture('clipboard')

    def test_focus_change_cannot_bind_or_type_into_another_window(self):
        self.run_fixture('focus')

    def test_full_profile_path_rejects_same_leaf_in_another_directory(self):
        self.run_fixture('profile')

    def test_copy_lookup_cannot_cross_question_boundary(self):
        with tempfile.TemporaryDirectory(prefix="cr-uia-helper-") as tmp:
            cfg = {"_answers": tmp, "window_title": "unused", "notebook_title": "unused",
                   "notebook_url": "https://notebook.google.com/", "profile_directory": "Profile 11"}
            result = UIA(cfg, lambda _: None).call("self_test")
        self.assertTrue(result["ok"])
        self.assertEqual(result["copy_one"], 2)
        self.assertEqual(result["copy_two"], 5)
        self.assertEqual(result["refused_cross_boundary"], -1)
        self.assertTrue(result["sentinel_rejected"])
        self.assertTrue(result["mismatch_rejected"])
        self.assertTrue(result["matching_accepted"])
        self.assertTrue(result["profile_accepted"])
        self.assertTrue(result["profile_mismatch_rejected"])


@unittest.skipUnless(os.name == "nt" and os.environ.get("CR_CHROME_APP_TESTS") == "1",
                     "set CR_CHROME_APP_TESTS=1 with window/notebook/query environment values")
class ChromeAppUIATest(unittest.TestCase):
    def config(self, title):
        return {
            "_answers": tempfile.mkdtemp(prefix="cr-uia-test-"),
            "window_title": title,
            "notebook_title": os.environ["CR_CHROME_APP_NOTEBOOK"],
            "notebook_url": "https://notebook.google.com/",
            "lane": "primary",
        }

    def test_inspect_targets_chat_controls_and_notebook_document(self):
        cfg = self.config(os.environ["CR_CHROME_APP_WINDOW"])
        result = UIA(cfg, lambda _: None).call("inspect", query=os.environ["CR_CHROME_APP_QUERY"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["notebook_title"], cfg["notebook_title"])
        self.assertIn("query_value", result)
        self.assertIn("submit_enabled", result)
        self.assertGreaterEqual(result["matching_turns"], 0)

    def test_wrong_window_is_rejected(self):
        cfg = self.config("__CLAIM_REGISTRY_NO_SUCH_WINDOW__")
        with self.assertRaises(ChromeAppError):
            UIA(cfg, lambda _: None).call("inspect", query="Using source.pdf.md, inspect only.")


if __name__ == "__main__":
    unittest.main()
