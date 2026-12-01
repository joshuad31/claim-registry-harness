"""A reading packet cannot turn incomplete evaluation or failed quotes into findings."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from claimreg.frd import assert_current_quotes, current_quote_audit
from claimreg.matching import matching_progress, match_stage, relations_index
from claimreg.reading_packet import build_packets, render_packets
from test_reading_packet import data as packet_fixture
from scratch import scratch_dir, cleanup


def context(source="The result increased.", quote="The result decreased."):
    rows = [{"vfrd_id": "V1", "source_file": "source.md", "source_text": quote,
             "quote_check": {"found": True, "method": "legacy-fuzzy"}, "readiness": "READY"}]
    witnesses = [{"witness_id": "W1", "vfrd_id": "V1", "source_file": "source.md", "text": "claim"}]
    records = {
        ("frds", "05_validated/retained-frds.json"): rows,
        ("witnesses", "05_released/witnesses.json"): witnesses,
        ("matching", "03_match-records/relations.json"): [
            {"witness_id": "W1", "unit_id": "R1", "final": "EQUIVALENT", "basis": "AGREED"}],
    }
    return SimpleNamespace(
        corpus=SimpleNamespace(text=lambda name: source),
        load=lambda kind, rel, default=None: records.get((kind, rel), default),
        save=Mock(), llm=SimpleNamespace(call_many=Mock(side_effect=AssertionError("unexpected model call"))),
        cfg={"matching": {}}, records=records)


class ReaderIntegrityTest(unittest.TestCase):
    def test_pilot_shaped_missing_judgments_are_not_uncovered(self):
        d = packet_fixture("NO_COMPLETE_COVERAGE", sets=False)
        d["coverage"]["A1-H1"].update(required_units=["R3"], slots={"R3": ["R3"]}, options={"R3": []})
        d["units"] = {"R3": {"unit_id": "R3", "hypothesis_id": "A1-H1", "type": "REQUIRED_SUPPORT",
                                  "active": True, "text": "The specified factor changes the outcome."}}
        d["witnesses"] = {f"W{i}": {"witness_id": f"W{i}", "vfrd_id": f"V{i}", "text": "witness"} for i in range(113)}
        d["vfrds"] = {f"V{i}": {"vfrd_id": f"V{i}", "source_text": "quote", "quote_check": {"found": True}} for i in range(113)}
        d["relations"] = [{"witness_id": f"W{i}", "unit_id": "R3", "hypothesis_id": "A1-H1",
                           "a": "MISSING" if i < 99 else "EQUIVALENT", "b": "MISSING",
                           "basis": "MISSING" if i < 99 else "ONE_PASS_ONLY", "final": "ABSTAIN"} for i in range(113)]
        p = build_packets(d)[0]
        slot = p["slots"][0]
        self.assertEqual(slot["status"], "NOT_JUDGED")
        self.assertEqual(slot["matching_progress"]["pairs_planned"], 113)
        self.assertEqual(slot["matching_progress"]["pairs_missing_both"], 99)
        self.assertEqual(slot["matching_progress"]["pairs_one_pass"], 14)
        self.assertEqual(slot["matching_progress"]["pairs_decided"], 0)
        text = render_packets([p], "Pilot")
        self.assertIn("0 decided of 113 selected", text)
        self.assertNotIn("No complete valid set exists", text)
        self.assertNotIn("UNCOVERED", text)

    def test_complete_evaluation_can_honestly_be_uncovered(self):
        d = packet_fixture("NO_COMPLETE_COVERAGE", sets=False)
        for cov in d["coverage"].values():
            cov["options"] = {"R1": [], "R2": []}
        d["relations"] = [{"witness_id": w, "unit_id": u, "hypothesis_id": "A1-H1",
                           "final": "NO_SEMANTIC_RELATION", "basis": "AGREED"}
                          for w in d["witnesses"] for u in d["units"]]
        self.assertTrue(all(s["status"] == "UNCOVERED" for s in build_packets(d)[0]["slots"]))

    def test_zero_eligible_pairs_are_not_judged_not_uncovered(self):
        d = packet_fixture("NO_COMPLETE_COVERAGE", sets=False)
        d["coverage"]["A1-H1"]["options"] = {}
        d["witnesses"] = {}
        d["vfrds"] = {}
        d["relations"] = []
        packets = build_packets(d)
        self.assertTrue(all(s["status"] == "NOT_JUDGED" for s in packets[0]["slots"]))
        self.assertTrue(all(s["matching_progress"]["pairs_eligible"] == 0 for s in packets[0]["slots"]))
        self.assertNotIn("UNCOVERED", render_packets(packets, "No eligible evidence"))

    def test_prefilter_omissions_are_unknown_not_negative(self):
        d = packet_fixture("NO_COMPLETE_COVERAGE", sets=False)
        d["coverage"]["A1-H1"]["options"] = {"R1": [], "R2": []}
        d["relations"] = [{"witness_id": "W1", "unit_id": "R1", "hypothesis_id": "A1-H1",
                           "final": "NO_SEMANTIC_RELATION", "basis": "AGREED"}]
        slot = build_packets(d)[0]["slots"][0]
        self.assertEqual(slot["status"], "NOT_JUDGED")
        self.assertEqual(slot["matching_progress"]["pairs_not_selected"], 1)

    def test_failed_legacy_quote_removed_from_complete_set_and_objections(self):
        d = packet_fixture()
        d["vfrds"]["VW1"].update(current_quote_verified=False,
                                 source_text="INVALID OLD QUOTATION", quote_check={"found": False, "why": "changed source wording"})
        d["witnesses"]["W1"]["text"] = "INVALID OLD CLAIM"
        d["relations"].append({"witness_id": "W1", "unit_id": "R2", "hypothesis_id": "A1-H1",
                               "final": "CONTRADICTS", "basis": "AGREED"})
        packet = build_packets(d)[0]
        self.assertFalse(packet["complete"])
        self.assertEqual(packet["coverage_status"], "QUOTATION_REVIEW_REQUIRED")
        self.assertEqual(packet["recommended"], [])
        self.assertFalse(packet["objections"])
        text = render_packets([packet], "Replay")
        self.assertIn("VW1", text)
        self.assertIn("Quotation review required", text)
        self.assertNotIn("INVALID OLD QUOTATION", text)
        self.assertNotIn("INVALID OLD CLAIM", text)
        self.assertTrue(d["coverage"]["A1-H1"]["sets"])  # originals untouched

    def test_all_witnesses_quarantined_keeps_quotation_review_status(self):
        d = packet_fixture()
        for v in d["vfrds"].values():
            v.update(current_quote_verified=False, quote_check={"found": False, "why": "failed current check"})
        packet = build_packets(d)[0]
        self.assertEqual(packet["coverage_status"], "QUOTATION_REVIEW_REQUIRED")
        self.assertTrue(all(s["status"] == "QUOTATION_REVIEW_REQUIRED" for s in packet["slots"]))

    def test_stale_inputs_are_inspection_not_current_coverage(self):
        d = packet_fixture()
        d["stale_prerequisites"] = ["coverage", "crux"]
        packet = build_packets(d)[0]
        self.assertFalse(packet["complete"])
        self.assertEqual(packet["coverage_status"], "STALE_UPSTREAM")
        self.assertIn("INSPECTION ONLY", render_packets([packet], "Old inputs"))

    def test_current_checker_overrides_old_ready_flag_without_mutating_it(self):
        ctx = context()
        original = ctx.records[("frds", "05_validated/retained-frds.json")][0]
        audit = current_quote_audit(ctx)
        self.assertEqual(audit["failed_ids"], ["V1"])
        self.assertFalse(audit["records"][0]["quote_check"]["found"])
        self.assertTrue(original["quote_check"]["found"])

    def test_current_audit_uses_configured_quote_threshold(self):
        ctx = context(quote="The result increased.")
        ctx.cfg["frd"] = {"quote_min_ratio": 0.99}
        with patch("claimreg.frd.find_quote", return_value={"found": True, "method": "fuzzy"}) as checker:
            current_quote_audit(ctx)
        self.assertEqual(checker.call_args.args[2], 0.99)

    def test_quote_threshold_change_invalidates_audit_cache(self):
        tmp = scratch_dir("quote-threshold-cache")
        try:
            source = tmp / "source.md"
            source.write_text("The result increased.", encoding="utf-8")
            ctx = context(quote="The result increased.")
            ctx.corpus.source_dir = tmp
            ctx.cfg["frd"] = {"quote_min_ratio": 0.92}
            with patch("claimreg.frd.find_quote", return_value={"found": True, "method": "fuzzy"}) as checker:
                current_quote_audit(ctx)
                current_quote_audit(ctx)
                self.assertEqual(checker.call_count, 1)  # unchanged threshold and source stats reuse the audit
                ctx.cfg["frd"]["quote_min_ratio"] = 0.99
                current_quote_audit(ctx)
                self.assertEqual(checker.call_count, 2)
                self.assertEqual(checker.call_args.args[2], 0.99)
        finally:
            cleanup(tmp)

    def test_matching_guard_stops_before_model_call(self):
        ctx = context()
        with self.assertRaisesRegex(ValueError, "Repair/revalidate"):
            match_stage(ctx)
        ctx.llm.call_many.assert_not_called()

    def test_saved_relations_do_not_bypass_failed_quote(self):
        self.assertEqual(relations_index(context()), {})

    def test_forensic_relation_view_is_explicit_and_never_changes_default_quarantine(self):
        ctx = context()
        self.assertEqual(len(relations_index(ctx, audit_recorded=True)), 1)
        self.assertEqual(relations_index(ctx), {})

    def test_missing_source_is_structurally_auditable_but_not_usable_evidence(self):
        ctx = context()
        ctx.corpus.text = Mock(side_effect=FileNotFoundError())
        self.assertEqual(len(relations_index(ctx, audit_recorded=True)), 1)
        self.assertEqual(relations_index(ctx), {})

    def test_missing_source_fails_closed(self):
        ctx = context()
        ctx.corpus.text = Mock(side_effect=FileNotFoundError())
        with self.assertRaisesRegex(ValueError, "quotation"):
            assert_current_quotes(ctx)

    def test_stats_invalidate_audit_cache_and_each_source_is_read_once(self):
        tmp = scratch_dir("quote-audit")
        try:
            source = tmp / "source.md"
            source.write_text("The result increased.", encoding="utf-8")
            ctx = context(quote="The result increased.")
            ctx.corpus.source_dir = tmp
            self.assertEqual(current_quote_audit(ctx)["failed"], [])
            source.write_text("The result markedly decreased.", encoding="utf-8")
            self.assertEqual(current_quote_audit(ctx)["failed_ids"], ["V1"])
        finally:
            cleanup(tmp)

    def test_matching_summary_counts_answers_not_scheduled_rows(self):
        rows = [{"witness_id": "W0", "unit_id": "R", "basis": "MISSING", "a": "MISSING", "b": "MISSING", "final": "ABSTAIN"},
                {"witness_id": "W1", "unit_id": "R", "basis": "ONE_PASS_ONLY", "a": "EQUIVALENT", "b": "MISSING", "final": "ABSTAIN"},
                {"witness_id": "W2", "unit_id": "R", "basis": "AGREED", "a": "EQUIVALENT", "b": "EQUIVALENT", "final": "EQUIVALENT"}]
        p = matching_progress(rows)
        self.assertEqual((p["pairs_planned"], p["pairs_assessed"], p["pairs_decided"]), (3, 1, 1))
        self.assertEqual(p["pairs_with_any_judgment"], 2)


if __name__ == "__main__":
    unittest.main()
