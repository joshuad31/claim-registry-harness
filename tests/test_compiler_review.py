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


def parsed(data, text="{}"):
    return LLMResponse(text=text, parsed=data, key="k", model="m")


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

    def test_harmless_case_whitespace_and_markdown_wrappers_are_normalized(self):
        data = review("  `pass`  ")
        data["protected_properties"] = {k: "**same**" for k in PROTECTED_PROPERTIES}
        self.assertTrue(parse_review(parsed(data), "H1")["passed"])

    def test_ambiguous_verdict_labels_are_rejected(self):
        for value in ("PASS / UNSURE", "PASS | REVISE | UNSURE", "PASS (qualified)",
                      "PASS.", "APPROVED", "", None, 1):
            with self.subTest(value=value):
                result = parse_review(parsed(review(value)), "H1")
                self.assertFalse(result["passed"])
                self.assertTrue(any("verdict must be exactly one of" in p for p in result["problems"]))

    def test_ambiguous_protected_property_labels_are_rejected(self):
        for value in ("SAME / CHANGED", "SAME | CHANGED", "SAME-ish", "", None, 1):
            with self.subTest(value=value):
                data = review()
                data["protected_properties"]["negation"] = value
                result = parse_review(parsed(data), "H1")
                self.assertFalse(result["passed"])
                self.assertTrue(any("protected property negation must be exactly one of" in p
                                    for p in result["problems"]))

    def test_ambiguous_issue_property_name_is_rejected(self):
        data = review("REVISE")
        data["issues"] = [{"property": "negation / modality", "unit_codes": ["R1"],
                           "problem": "mixed label", "required_correction": "choose one property"}]
        result = parse_review(parsed(data), "H1")
        self.assertFalse(result["passed"])
        self.assertTrue(any("issue 1 property must be exactly one of" in p for p in result["problems"]))

    def test_pass_with_an_issue_is_contradictory(self):
        data = review()
        data["issues"] = [{"property": "scope", "unit_codes": ["R1"],
                           "problem": "scope changed", "required_correction": "restore scope"}]
        result = parse_review(parsed(data), "H1")
        self.assertFalse(result["passed"])
        self.assertIn("PASS cannot contain CHANGED/UNSURE properties or issues", result["problems"])

    def test_original_response_text_is_retained_for_audit(self):
        result = parse_review(parsed(review(), '{"original": "response text"}'), "H1")
        self.assertEqual(result["raw_text"], '{"original": "response text"}')


if __name__ == "__main__":
    unittest.main()
