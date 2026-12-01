"""U9 recommended reading sets and useful partial packets."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claimreg.reading_packet import build_packets, render_packets


def data(status="COMPLETE", sets=True):
    frame = {"axes": [{"axis_id": "A1", "hypotheses": [{"id": "A1-H1", "title": "Case", "statement": "A and B."}]}]}
    units = {u: {"unit_id": u, "hypothesis_id": "A1-H1", "type": "REQUIRED_SUPPORT", "active": True,
                 "text": u} for u in ("R1", "R2")}
    coverage = {"A1-H1": {"status": status, "required_units": ["R1", "R2"],
                          "slots": {"R1": ["R1"], "R2": ["R2"]},
                          "options": {"R1": [{"option_id": "o1", "witnesses": ["W1"], "relation": "EQUIVALENT"}],
                                      "R2": [{"option_id": "o2", "witnesses": ["W2"], "relation": "EQUIVALENT"}]},
                          "sets": [{"set_id": "S1", "witnesses": ["W1", "W2"]}] if sets else []}}
    witnesses = {w: {"witness_id": w, "vfrd_id": "V" + w, "text": "short " + w,
                     "source_file": w + ".md", "locator": "p.1"} for w in ("W1", "W2")}
    vfrds = {"V" + w: {"vfrd_id": "V" + w, "source_text": "Exact source quotation " + w,
                       "quote_check": {"method": "exact"}} for w in ("W1", "W2")}
    relations = [{"witness_id": w, "unit_id": u, "hypothesis_id": "A1-H1", "final": "EQUIVALENT",
                  "basis": "AGREED"} for w, u in (("W1", "R1"), ("W2", "R2"))]
    return {"frame": frame, "units": units, "coverage": coverage, "witnesses": witnesses,
            "vfrds": vfrds, "relations": relations}


class ReadingPacketTest(unittest.TestCase):
    def test_complete_selects_one_valid_set_and_shows_source_quotes(self):
        packets = build_packets(data())
        self.assertTrue(packets[0]["complete"])
        self.assertEqual(packets[0]["recommended_set_id"], "S1")
        text = render_packets(packets, "Test")
        self.assertIn("Exact source quotation W1", text)
        self.assertIn("not that it defeated the alternatives", text)

    def test_recommended_set_renders_both_assumption_groups(self):
        d = data("COMPLETE_WITH_ASSUMPTIONS")
        d["coverage"]["A1-H1"]["sets"][0]["assumptions"] = [
            {"unit_id": "R1", "witness_id": "W1", "assumption": "rats transfer to humans"}]
        d["coverage"]["A1-H1"]["sets"][0]["contrary_assumed_not_to_transfer"] = [
            {"constraint_id": "C1", "witness_id": "W2", "transfer": "canine finding does not transfer"}]
        text = render_packets(build_packets(d), "Test")
        self.assertIn("rats transfer to humans", text)
        self.assertIn("canine finding does not transfer", text)
        self.assertIn("complete only with", text)

    def test_incomplete_still_shows_best_quotes_per_part(self):
        packets = build_packets(data("NO_COMPLETE_COVERAGE", sets=False))
        self.assertFalse(packets[0]["complete"])
        self.assertEqual([s["status"] for s in packets[0]["slots"]], ["COVERED", "COVERED"])
        self.assertIn("partial reading", render_packets(packets, "Test"))


if __name__ == "__main__":
    unittest.main()
