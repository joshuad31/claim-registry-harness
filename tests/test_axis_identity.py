"""Stable axis folders, axis-only reruns, and dependency-aware stale reports."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from claimreg import cli  # noqa: E402
from claimreg.pipeline import invalidate_downstream, run_pipeline  # noqa: E402
from claimreg.runctx import RunContext, reconcile_axis_folders  # noqa: E402
from claimreg.util import read_json, write_json  # noqa: E402
from scratch import cleanup, scratch_dir  # noqa: E402
from test_axes import by_parity, two_axis_project  # noqa: E402


class AxisIdentityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir("axis-identity")

    def tearDown(self):
        cleanup(self.tmp)

    def test_rename_keeps_folder_mapping_and_witnesses(self):
        proj = two_axis_project(self.tmp)
        ctx = RunContext(proj, "RUN-RENAME", create=True, quiet=True)
        with mock.patch("claimreg.axes.assign_axes", by_parity):
            self.assertEqual(run_pipeline(ctx)["status"], "complete")
        a1 = ctx.for_axis("A1")
        folder = a1.root.name
        witnesses = a1.p("witnesses", "05_released/witnesses.json").read_bytes()
        mapping = dict(ctx.run_config["axis_folders"])
        frame = read_json(ctx.p("frame", "frame.json"))
        next(a for a in frame["axes"] if a["axis_id"] == "A1")["name"] = "a completely new name"
        write_json(ctx.p("frame", "frame.json"), frame)
        ctx = RunContext(proj, "RUN-RENAME", quiet=True)
        self.assertEqual(ctx.axis_dir("A1").name, folder)
        self.assertEqual(ctx.run_config["axis_folders"], mapping)
        self.assertEqual(read_json(ctx.p("frame", "frame.json"))["axis_folders"], mapping)
        self.assertEqual(ctx.for_axis("A1").p("witnesses", "05_released/witnesses.json").read_bytes(), witnesses)
        self.assertIn("A1", ctx.stage_state()["report"]["axes"])

    def test_legacy_folder_is_adopted_and_duplicates_are_refused(self):
        proj = two_axis_project(self.tmp)
        ctx = RunContext(proj, "RUN-LEGACY", create=True, quiet=True)
        self.assertEqual(run_pipeline(ctx, stop="frame")["status"], "complete")
        frame = read_json(ctx.p("frame", "frame.json"))
        legacy = ctx.axis_dir("A1").name
        ctx.axis_dir("A1").mkdir()
        frame.pop("axis_folders")
        next(a for a in frame["axes"] if a["axis_id"] == "A1")["name"] = "renamed after migration"
        write_json(ctx.p("frame", "frame.json"), frame)
        write_json(ctx.run_dir / "RUN-CONFIG.json", {k: v for k, v in ctx.run_config.items() if k != "axis_folders"})
        ctx = RunContext(proj, "RUN-LEGACY", quiet=True)
        self.assertEqual(ctx.axis_dir("A1").name, legacy)
        self.assertEqual(ctx.run_config["axis_folders"]["A1"], legacy)
        duplicate_map = {"A1": legacy, "A2": legacy, "OLD": "retired-axis-folder"}
        write_json(ctx.run_dir / "RUN-CONFIG.json", {**ctx.run_config, "axis_folders": duplicate_map})
        write_json(ctx.p("frame", "frame.json"), {**frame, "axis_folders": duplicate_map})
        ctx._frame = None
        with self.assertRaisesRegex(ValueError, "both map"):
            reconcile_axis_folders(ctx, ctx.frame)
        write_json(ctx.run_dir / "RUN-CONFIG.json", {k: v for k, v in ctx.run_config.items() if k != "axis_folders"})
        frame.pop("axis_folders", None)
        write_json(ctx.p("frame", "frame.json"), frame)
        (ctx.run_dir / "AXIS-A1__another-old-name").mkdir()
        with self.assertRaisesRegex(ValueError, "multiple legacy folders"):
            RunContext(proj, "RUN-LEGACY", quiet=True).axis_dir("A1")

    def test_axis_only_rerun_and_stale_cross_axis_reports(self):
        proj = two_axis_project(self.tmp)
        ctx = RunContext(proj, "RUN-ONE", create=True, quiet=True)
        with mock.patch("claimreg.axes.assign_axes", by_parity):
            self.assertEqual(run_pipeline(ctx)["status"], "complete")
        a2_witness = ctx.for_axis("A2").p("witnesses", "05_released/witnesses.json")
        before = a2_witness.stat().st_mtime_ns
        ctx = RunContext(proj, "RUN-ONE", quiet=True)
        out = run_pipeline(ctx, start="witnesses", stop="transcode", axis="A1")
        self.assertEqual(out["status"], "complete", out)
        self.assertEqual(out["axes"], ["A1"])
        self.assertEqual(a2_witness.stat().st_mtime_ns, before)
        self.assertEqual(ctx.stage_state()["witnesses"]["axes"]["A2"]["status"], "done")
        self.assertIn("A2", ctx.stage_state()["witnesses"]["summary"])
        for a in ("A1", "A2"):
            self.assertIn("stale", ctx.stage_state()["report"]["axes"][a])
            self.assertIn("**STALE**", ctx.for_axis(a).p("reports", "CRUX-REPORT.md").read_text(encoding="utf-8"))
        out = run_pipeline(ctx, start="match", axis="A1")
        self.assertEqual(out["status"], "complete", out)
        self.assertNotIn("stale", ctx.stage_state()["report"]["axes"]["A1"])
        self.assertIn("stale", ctx.stage_state()["report"]["axes"]["A2"])
        self.assertIn("STALE", ctx.for_axis("A2").p("reports", "CRUX-REPORT.md").read_text(encoding="utf-8").splitlines()[0])

    def test_actual_dependency_edges_and_cli_axis(self):
        ctx = RunContext(two_axis_project(self.tmp), "RUN-DEPS", create=True, quiet=True)
        self.assertEqual(run_pipeline(ctx, stop="frame")["status"], "complete")
        for name in ("transcode", "match", "joint", "coverage", "crux", "report"):
            for a in ("A1", "A2"):
                ctx.set_stage(name, "done", {"ok": True}, axis_id=a)
        self.assertEqual(invalidate_downstream(ctx, "units", "A1"),
                         ["A1/transcode", "A1/match", "A1/joint", "A1/coverage", "A1/crux", "A1/report"])
        self.assertNotIn("stale", ctx.stage_state()["report"]["axes"]["A2"])
        with mock.patch("claimreg.pipeline.run_pipeline", return_value={"status": "complete"}) as run:
            self.assertEqual(cli.main(["run", str(ctx.project_dir), "--run", ctx.run_id, "--axis", "A2"]), 0)
            self.assertEqual(run.call_args.kwargs["axis"], "A2")


if __name__ == "__main__":
    unittest.main()
