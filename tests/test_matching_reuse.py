"""Semantic-input fingerprints control pair reuse, not leaf text alone."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claimreg.matching import _semantic_fingerprint


class MatchingFingerprintTest(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(
            frame={"axes": [{"axis_id": "A1", "scope": "adults",
                             "hypotheses": [{"id": "A1-H1", "statement": "The treatment helps adults."}]}]},
            prompts=SimpleNamespace(render=lambda template, **kw: ("system " + template, str(kw), None)),
            llm=SimpleNamespace(provider_for=lambda role: SimpleNamespace(
                identity="provider:model", cfg={"temperature": 0.2, "max_output_tokens": 100, "json_mode": False})))
        self.unit = {"unit_id": "A1-H1-R1", "hypothesis_id": "A1-H1", "axis_id": "A1",
                     "type": "REQUIRED_SUPPORT", "satisfied_by": "a trial in adults", "text": "Treatment helps."}

    def fp(self, unit=None, witness="Witness text."):
        return _semantic_fingerprint(self.ctx, unit or self.unit, "Treatment helps.", "W", witness, "a")

    def test_same_semantic_inputs_are_stable(self):
        self.assertEqual(self.fp(), self.fp())

    def test_satisfied_by_change_forces_rematch_even_with_same_text(self):
        changed = {**self.unit, "satisfied_by": "a trial in children"}
        self.assertNotEqual(self.fp(), self.fp(changed))

    def test_prompt_change_forces_rematch(self):
        baseline = self.fp()
        self.ctx.prompts = SimpleNamespace(render=lambda template, **kw: ("changed instructions", str(kw), None))
        self.assertNotEqual(baseline, self.fp())

    def test_witness_scope_and_model_changes_force_rematch(self):
        baseline = self.fp()
        self.assertNotEqual(baseline, self.fp(witness="Witness text in children."))
        self.ctx.llm = SimpleNamespace(provider_for=lambda role: SimpleNamespace(identity="other:model", cfg={}))
        self.assertNotEqual(baseline, self.fp())


if __name__ == "__main__":
    unittest.main()
