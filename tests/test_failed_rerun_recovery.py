"""A failed retry must not make older downstream results look current."""
import contextlib
from dataclasses import replace
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from claimreg import cli, pipeline
from claimreg.llm.base import BudgetExceeded, Pending
from claimreg.runctx import RunContext
from claimreg.util import atomic_write_text, read_json, write_json
from scratch import cleanup, scratch_dir
from test_axes import two_axis_project


class FailedRerunRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir("failed-rerun")
        self.ctx = RunContext(two_axis_project(self.tmp), "RUN-REDO", create=True, quiet=True)
        self.assertEqual(pipeline.run_pipeline(self.ctx, stop="frame")["status"], "complete")
        for name in ("units", "coverage", "crux", "assess", "report"):
            for axis in ("A1", "A2"):
                self.ctx.set_stage(name, "done", {}, axis_id=axis)
        for axis in ("A1", "A2"):
            sc = self.ctx.for_axis(axis)
            atomic_write_text(sc.p("reports", "CRUX-REPORT.md"), "Old completed report\n")
            atomic_write_text(sc.p("reports", "report.html"), "<html><body>Old report</body></html>\n")

    def tearDown(self):
        cleanup(self.tmp)

    def patched_stages(self, name, function, reset=None):
        return mock.patch.object(pipeline, "STAGES", [
            replace(s, func=function, reset=reset) if s.name == name else s for s in pipeline.STAGES])

    def fail_units(self, exception):
        def fail(sc):
            sc.save("matching", "01_hypothesis-units/units.json", [{"unit_id": "CHANGED"}], "coverage-units")
            raise exception
        with self.patched_stages("units", fail):
            return pipeline.run_pipeline(self.ctx, start="units", only=["units"], axis="A1")

    def assert_old_reports_stale(self):
        for stage in ("coverage", "crux", "assess", "report"):
            self.assertIn("stale", self.ctx.axis_stage_state(stage, ["A1"])["A1"])
            self.assertNotIn("stale", self.ctx.axis_stage_state(stage, ["A2"])["A2"])
        sc = self.ctx.for_axis("A1")
        self.assertIn("**STALE**", sc.p("reports", "CRUX-REPORT.md").read_text(encoding="utf-8"))
        self.assertIn("CLAIMREGISTRY-STALE-BEGIN", sc.p("reports", "report.html").read_text(encoding="utf-8"))
        self.assertEqual(self.ctx.for_axis("A2").p("reports", "CRUX-REPORT.md").read_text(), "Old completed report\n")

    def test_error_after_writing_units_invalidates_before_failure(self):
        self.assertEqual(self.fail_units(RuntimeError("failed after writing units"))["status"], "error")
        self.assertEqual(self.ctx.axis_stage_state("units", ["A1"])["A1"]["status"], "error")
        self.assert_old_reports_stale()

    def test_budget_stop_preserves_stale_reports(self):
        self.assertEqual(self.fail_units(BudgetExceeded("test budget exhausted"))["status"], "budget")
        self.assert_old_reports_stale()

    def test_waiting_for_queue_preserves_stale_reports(self):
        self.assertEqual(self.fail_units(Pending(["missing-answer"]))["status"], "waiting")
        self.assert_old_reports_stale()

    def test_reset_failure_is_recorded_after_invalidation(self):
        def reset(ctx):
            raise OSError("reset interrupted")
        with self.patched_stages("units", lambda sc: self.fail("stage must not run"), reset=reset):
            out = pipeline.run_pipeline(self.ctx, start="units", only=["units"], axis="A1")
        self.assertEqual(out["status"], "error")
        self.assertIn("reset interrupted", out["error"])
        self.assert_old_reports_stale()

    def test_stale_report_retry_keeps_banner_until_success(self):
        pipeline.invalidate_downstream(self.ctx, "units", "A1")
        def fail(sc):
            raise RuntimeError("report regeneration interrupted")
        with self.patched_stages("report", fail):
            out = pipeline.run_pipeline(self.ctx, start="report", only=["report"], axis="A1")
        self.assertEqual(out["status"], "error")
        self.assertIn("stale", self.ctx.axis_stage_state("report", ["A1"])["A1"])
        self.assertIn("**STALE**", self.ctx.for_axis("A1").p("reports", "CRUX-REPORT.md").read_text(encoding="utf-8"))
        # A report can become current only after its prerequisite results were replaced.
        for stage in ("coverage", "crux", "assess"):
            self.ctx.set_stage(stage, "done", {"fresh": True}, axis_id="A1")
        def success(sc):
            atomic_write_text(sc.p("reports", "CRUX-REPORT.md"), "Fresh report\n")
            return {"fresh": True}
        with self.patched_stages("report", success):
            out = pipeline.run_pipeline(self.ctx, start="report", only=["report"], axis="A1")
        self.assertEqual(out["status"], "complete")
        self.assertNotIn("stale", self.ctx.axis_stage_state("report", ["A1"])["A1"])
        self.assertNotIn("STALE", self.ctx.for_axis("A1").p("reports", "report.html").read_text(encoding="utf-8"))

    def test_forced_downstream_assessment_cannot_bypass_stale_prerequisites(self):
        pipeline.invalidate_downstream(self.ctx, "units", "A1")
        with mock.patch.object(pipeline, "run_stage") as stage:
            out = pipeline.run_pipeline(self.ctx, start="assess", only=["assess"], axis="A1")
        stage.assert_not_called()
        self.assertEqual(out["status"], "stale")
        self.assertIn("coverage", [r["stage"] for r in out["stale_prerequisites"]])
        self.assertIn("--from coverage", out["rerun_command"])
        self.assertIn("--axis A1", out["rerun_command"])

    def test_explicit_report_only_is_historical_inspection_until_inputs_are_fresh(self):
        from claimreg.report import _load_all
        pipeline.invalidate_downstream(self.ctx, "units", "A1")
        sc = self.ctx.for_axis("A1")
        write_json(sc.p("reports", "assessment.json"), {"allocations": {"A1": {"A1-H1": 64}}})
        with mock.patch.object(self.ctx.llm, "call_many") as calls, mock.patch.object(self.ctx.llm, "call") as call:
            out = pipeline.run_pipeline(self.ctx, start="report", only=["report"], axis="A1")
        calls.assert_not_called()
        call.assert_not_called()
        self.assertEqual(out["status"], "stale", out)
        self.assertTrue(out["inspection_only"])
        self.assertIn("stale", self.ctx.axis_stage_state("report", ["A1"])["A1"])
        self.assertIn("**STALE**", sc.p("reports", "CRUX-REPORT.md").read_text(encoding="utf-8"))
        self.assertFalse((_load_all(sc).get("assessment") or {}).get("allocations"))
        self.assertTrue(read_json(sc.p("reports", "assessment.json"))["allocations"], "history is not rewritten")

    def test_stale_only_resume_requires_explicit_rerun_without_calls(self):
        pipeline.invalidate_downstream(self.ctx, "units", "A1")
        with mock.patch.object(pipeline, "run_stage") as stage:
            out = pipeline.run_pipeline(self.ctx, only=["coverage"], axis="A1")
        stage.assert_not_called()
        self.assertEqual(out["status"], "stale")
        self.assertEqual(out["stale_axes"], ["A1"])
        self.assertIn("--from coverage", out["rerun_command"])
        self.assertIn("--axis A1", out["rerun_command"])

    def test_invalid_current_quotes_stop_before_stage_model_calls(self):
        with mock.patch("claimreg.frd.assert_current_quotes", side_effect=ValueError("quarantined quotation")), \
                mock.patch.object(pipeline, "run_stage") as stage:
            out = pipeline.run_pipeline(self.ctx, start="coverage", only=["coverage"], axis="A1")
        stage.assert_not_called()
        self.assertEqual(out["status"], "error")
        self.assertIn("quarantined quotation", out["error"])
        self.assertIn("stale", self.ctx.axis_stage_state("report", ["A1"])["A1"])

    def test_readonly_assessment_discovering_bad_quotes_labels_old_reports(self):
        with mock.patch("claimreg.frd.assert_current_quotes", side_effect=ValueError("legacy quote failed")), \
                mock.patch.object(pipeline, "run_stage") as stage:
            out = pipeline.run_pipeline(self.ctx, start="frd_assess", only=["frd_assess"])
        stage.assert_not_called()
        self.assertEqual(out["status"], "error")
        self.assertIn("stale", self.ctx.axis_stage_state("report", ["A1"])["A1"])
        self.assertIn("**STALE**", self.ctx.for_axis("A1").p("reports", "CRUX-REPORT.md").read_text(encoding="utf-8"))

    def test_disabled_assessment_still_replaces_old_score_with_skip_marker(self):
        self.ctx.cfg["assess"]["enabled"] = False
        sc = self.ctx.for_axis("A1")
        write_json(sc.p("reports", "assessment.json"), {"allocations": {"A1": {"A1-H1": 64}}})
        with mock.patch("claimreg.frd.assert_current_quotes") as guard:
            out = pipeline.run_pipeline(self.ctx, start="assess", only=["assess"], axis="A1")
        self.assertEqual(out["status"], "complete", out)
        guard.assert_not_called()
        saved = read_json(sc.p("reports", "assessment.json"))
        self.assertTrue(saved["skipped"])
        self.assertNotIn("allocations", saved)


class SelftestEntryPointTest(unittest.TestCase):
    def test_selftest_command_runs_discovery_result(self):
        suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        with mock.patch.object(unittest.defaultTestLoader, "discover", return_value=suite), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["selftest"]), 0)
        self.assertIn("Ran 1 test", output.getvalue())
        self.assertIn("OK", output.getvalue())


if __name__ == "__main__":
    unittest.main()
