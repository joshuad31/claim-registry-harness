"""Fail-closed validation of independent compiler-conformance reviews."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimreg.compiler_review import PROTECTED_PROPERTIES, parse_review
from claimreg.llm.base import LLMResponse


def review(verdict="PASS", **changes):
    out = {"hypothesis_id": "H1", "verdict": verdict,
           "protected_properties": {k: "SAME" for k in PROTECTED_PROPERTIES},
           "issues": [], "reasoning": "The proposal preserves the text."}
    out.update(changes)
    return out


def parsed(data):
    return LLMResponse(text="{}", parsed=data, key="k", model="m")


class CompilerReviewParserTest(unittest.TestCase):
    def test_complete_same_pass_is_accepted(self):
        self.assertTrue(parse_review(parsed(review()), "H1")["passed"])

    def test_pass_with_changed_property_is_rejected(self):
        props = {k: "SAME" for k in PROTECTED_PROPERTIES}
        props["negation"] = "CHANGED"
        self.assertFalse(parse_review(parsed(review(protected_properties=props)), "H1")["passed"])

    def test_missing_property_is_not_approval(self):
        props = {k: "SAME" for k in PROTECTED_PROPERTIES if k != "scope"}
        self.assertFalse(parse_review(parsed(review(protected_properties=props)), "H1")["passed"])

    def test_unsure_is_not_approval(self):
        self.assertFalse(parse_review(parsed(review("UNSURE")), "H1")["passed"])


if __name__ == "__main__":
    unittest.main()
