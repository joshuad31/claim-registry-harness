"""AND-of-slots / OR-of-leaves requirement compilation and crux semantics."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimreg.coverage import build_problem, solve
from claimreg.crux import compile_theory, test_t1, test_t2
from claimreg.units import required_for_coverage, slot_map


def unit(uid, slot=None, **kw):
    return {"unit_id": uid, "slot_id": slot or uid, "hypothesis_id": "H1", "axis_id": "A1",
            "type": "REQUIRED_SUPPORT", "text": uid, "active": True,
            "required_for_coverage": True, "form": "SINGLE", **kw}


def relation(value, **kw):
    return {"final": value, "basis": "AGREED", "trace": "fixture", **kw}


class SlotCoverageTest(unittest.TestCase):
    def test_two_slots_need_two_witnesses_but_one_or_slot_needs_one(self):
        units = [unit("R1"), unit("R2"), unit("R3a", "R3"), unit("R3b", "R3")]
        rel = {("W1", "R1"): relation("EQUIVALENT"),
               ("W2", "R2"): relation("WITNESS_ENTAILS_UNIT"),
               ("W3", "R3b"): relation("EQUIVALENT")}
        pb, info, res, _, _ = __import__("claimreg.coverage", fromlist=["cover_hypothesis"]).cover_hypothesis(
            "H1", units, rel, [], [], {"assume_gaps": []})
        self.assertEqual(pb.required, ["R1", "R2", "R3"])
        self.assertEqual([s["witnesses"] for s in res["sets"]], [["W1", "W2", "W3"]])
        self.assertEqual(info["slots"]["R3"], units[2:])

    def test_one_witness_can_legitimately_cover_two_slots(self):
        units = [unit("R1"), unit("R2")]
        rel = {("W", "R1"): relation("EQUIVALENT"), ("W", "R2"): relation("EQUIVALENT")}
        pb, _, _, _, _ = __import__("claimreg.coverage", fromlist=["cover_hypothesis"]).cover_hypothesis(
            "H1", units, rel, [], [], {})
        self.assertEqual(solve(pb)["sets"][0]["witnesses"], ["W"])

    def test_stated_outright_is_matchable_but_not_mandatory(self):
        outright = unit("R1", form="STATED_OUTRIGHT", required_for_coverage=False)
        self.assertFalse(required_for_coverage(outright))
        self.assertEqual(slot_map([outright]), {})
        outright["explicit_endorsement_required"] = True
        self.assertTrue(required_for_coverage(outright))

    def test_unresolved_grouping_blocks_complete_label(self):
        units = [unit("R1a", "R1", grouping_unresolved=True), unit("R1b", "R1")]
        rel = {("W", "R1a"): relation("EQUIVALENT")}
        pb, _, res, _, _ = __import__("claimreg.coverage", fromlist=["cover_hypothesis"]).cover_hypothesis(
            "H1", units, rel, [], [], {})
        self.assertEqual(res["status"], "NO_COMPLETE_COVERAGE")
        self.assertEqual(res["compilation_unknown"], ["R1"])
        self.assertEqual(solve(pb)["sets"], [])

    def test_all_inactive_leaves_leave_an_unknown_slot(self):
        units = [unit("R1"), unit("R2a", "R2", active=False), unit("R2b", "R2", active=False)]
        rel = {("W", "R1"): relation("EQUIVALENT")}
        _, _, res, _, _ = __import__("claimreg.coverage", fromlist=["cover_hypothesis"]).cover_hypothesis(
            "H1", units, rel, [], [], {})
        self.assertEqual(res["status"], "NO_COMPLETE_COVERAGE")
        self.assertEqual(res["compilation_unknown"], ["R2"])

    def test_duplicate_option_merges_all_licenses(self):
        units = [unit("R1a", "R1"), unit("R1b", "R1")]
        rel = {("W", "R1a"): relation("EQUIVALENT"), ("W", "R1b"): relation("WITNESS_ENTAILS_UNIT")}
        pb, _, _, _, _ = __import__("claimreg.coverage", fromlist=["cover_hypothesis"]).cover_hypothesis(
            "H1", units, rel, [], [], {})
        self.assertEqual(len(pb.options["R1"]), 1)
        self.assertEqual({x["leaf_unit_id"] for x in pb.options["R1"][0].licensed_by}, {"R1a", "R1b"})


class SlotCruxTest(unittest.TestCase):
    def setUp(self):
        self.units = [unit("R1a", "R1"), unit("R1b", "R1")]
        self.cov = {"options": {"R1": [{"option_id": "o", "witnesses": ["W"], "relation": "EQUIVALENT",
                                        "licensed_by": [{"leaf_unit_id": "R1a", "relation": "EQUIVALENT"},
                                                        {"leaf_unit_id": "R1b", "relation": "EQUIVALENT"}]}]}}
        self.theory = compile_theory("H1", self.units, self.cov, [])

    def test_contradicting_one_leaf_neither_fails_t1_nor_t2(self):
        rel = {("X", "R1a"): relation("CONTRADICTS"), ("X", "R1b"): relation("NO_SEMANTIC_RELATION")}
        self.assertEqual(test_t1("X", self.theory, rel)[0], "PASS")
        self.assertEqual(test_t2("X", self.theory, rel, set())[0], "PASS")

    def test_contradicting_every_leaf_fails_both(self):
        rel = {("X", "R1a"): relation("CONTRADICTS"), ("X", "R1b"): relation("CONTRADICTS")}
        self.assertEqual(test_t1("X", self.theory, rel)[0], "FAIL")
        self.assertEqual(test_t2("X", self.theory, rel, set())[0], "FAIL")

    def test_unjudged_leaf_is_unknown_not_compatible(self):
        rel = {("X", "R1a"): relation("CONTRADICTS")}
        self.assertEqual(test_t1("X", self.theory, rel)[0], "UNKNOWN")
        self.assertEqual(test_t2("X", self.theory, rel, set())[0], "UNKNOWN")

    def test_renaming_and_reordering_leaves_does_not_change_result(self):
        rel = {("X", "R1a"): relation("CONTRADICTS"), ("X", "R1b"): relation("CONTRADICTS")}
        renamed = [unit("Z", "S"), unit("A", "S")]
        th = compile_theory("H1", list(reversed(renamed)), {"options": {"S": self.cov["options"]["R1"]}}, [])
        r2 = {("X", "Z"): relation("CONTRADICTS"), ("X", "A"): relation("CONTRADICTS")}
        self.assertEqual(test_t1("X", th, r2)[0], test_t1("X", self.theory, rel)[0])
        self.assertEqual(test_t2("X", th, r2, set())[0], test_t2("X", self.theory, rel, set())[0])


if __name__ == "__main__":
    unittest.main()
