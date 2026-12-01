"""READY requires a coherent verdict and a passing semantic fidelity contract."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claimreg.frd import SEMANTIC_PROPERTIES, validate_frds
from claimreg.llm.base import LLMResponse


class FrdSemanticGateTest(unittest.TestCase):
    def run_validation(self, verdict, semantic, claim="Drug X increased flow."):
        candidate = {"frd_id": "F1", "qid": "Q1", "origin_ref": "R", "source_files": ["s.md"],
                     "status": "ordinary", "claim": "Drug X increased flow.", "evidence_label": "SOURCE",
                     "provenance": "OWN_RESULT", "locator": "Results"}
        payload = {"claim": claim, "source_text": "Drug X increased flow.", "verdict": verdict,
                   "readiness": "READY FOR WITNESS CONSTRUCTION", "semantic_review": semantic,
                   "citation": {"locator": "Results"}}
        response = LLMResponse(text="{}", parsed=payload, key="k", model="m")
        saved = {}
        ctx = SimpleNamespace(
            cfg={"frd": {"validator_source_words": 100, "quote_gate": "block", "require_semantic_review": True}},
            load=lambda folder, rel, default=None: [candidate],
            save=lambda folder, rel, obj, kind=None: saved.update({rel: obj}),
            corpus=SimpleNamespace(text=lambda f: "Drug X increased flow."),
            archivist_instructions=lambda: "[SOURCE] = source finding",
            prompts=SimpleNamespace(render=lambda *a, **k: ("system", "user", None)),
            llm=SimpleNamespace(call_many=lambda reqs: [response], is_api_role=lambda role: True))
        summary = validate_frds(ctx)
        return saved, summary

    def full(self, **overrides):
        return {**{k: "SAME" for k in SEMANTIC_PROPERTIES}, **overrides}

    def test_readiness_can_repair_a_wrong_original_candidate(self):
        saved, _ = self.run_validation("WRONG", self.full())
        self.assertEqual(len(saved["05_validated/validated-frds.json"]), 1)

    def test_changed_semantic_property_is_rejected(self):
        saved, _ = self.run_validation("RIGHT", self.full(polarity="CHANGED"))
        self.assertEqual(saved["05_validated/validated-frds.json"], [])

    def test_missing_or_partial_semantic_contract_is_rejected_for_api(self):
        for semantic in (None, {}, {"status": "PASS"}, {"polarity": "SAME"}):
            with self.subTest(semantic=semantic):
                saved, _ = self.run_validation("RIGHT", semantic)
                self.assertEqual(saved["05_validated/validated-frds.json"], [])

    def test_coherent_ready_record_passes(self):
        saved, _ = self.run_validation("RIGHT", self.full())
        self.assertEqual(len(saved["05_validated/validated-frds.json"]), 1)


if __name__ == "__main__":
    unittest.main()
