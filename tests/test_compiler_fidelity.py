"""Fresh compiler output must not silently invent grouping or require disclaimers."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claimreg.coverage import build_problem, solve
from claimreg.llm.base import LLMResponse
from claimreg.units import derive_units, required_for_coverage, slot_map


OR_TEXT = "The mechanism operates through route A or route B."
DISCLAIMER = "This does not entail continuation of every Jubilee provision."


def leaf(code, text, quote, slot=None, **kw):
    return {"code": code, "type": "REQUIRED_SUPPORT", "text": text, "source_quote": quote,
            "slot_id": slot or code, "form": "SINGLE", "required_for_coverage": True,
            "grouping_unresolved": False, "sentence_number": 1,
            "derivation_rationale": "One alternative in the quoted mechanism sentence.", **kw}


def payload(units, reading="SINGLE", **kw):
    return {"units": units, "sentence_readings": [{"sentence_number": 1, "reading": reading,
            "unit_codes": [u["code"] for u in units], "note": "Explicit connective from the hypothesis."}], **kw}


class CompilerFidelityTest(unittest.TestCase):
    def context(self, statement, responses, api=True, finding_sized=True):
        self.saved, self.calls = {}, []
        values = list(responses)

        def answer(reqs):
            out = []
            for request in reqs:
                self.calls.append(request)
                value = values.pop(0) if len(values) > 1 else values[0]
                out.append(LLMResponse(text="{}", parsed=deepcopy(value),
                                       key=f"reply-{len(self.calls)}", model="scripted-api"))
            return out

        return SimpleNamespace(
            frame={"axes": [{"axis_id": "A1", "hypotheses": [{"id": "A1-H1", "axis_id": "A1",
                                                                  "statement": statement}]}]},
            cfg={"units": {"finding_sized": finding_sized}},
            p=lambda *args: Path("__compiler_fixture_has_no_header__"),
            prompts=SimpleNamespace(render=lambda *a, **kw: ("system", kw.get("REVISION_NOTE", ""), None)),
            llm=SimpleNamespace(call_many=answer, is_api_role=lambda role: api),
            save=lambda kind, rel, data, *args: self.saved.update({rel: deepcopy(data)}))

    def assert_review(self, statement, data, phrase):
        ctx = self.context(statement, [data])
        with self.assertRaisesRegex(RuntimeError, phrase):
            derive_units(ctx)
        self.assertEqual(len(self.calls), 2)  # one bounded revision, not endless retries
        self.assertFalse(any(u["active"] for u in self.saved["coverage-units.json"]))
        self.assertTrue(self.saved["01_hypothesis-units/compilation.json"]["A1-H1"]["problems"])

    def test_missing_or_metadata_requires_review_instead_of_defaulting_to_and(self):
        data = {"units": [{"code": "R1", "type": "REQUIRED_SUPPORT", "text": "Route A operates.",
                            "source_quote": OR_TEXT},
                           {"code": "R2", "type": "REQUIRED_SUPPORT", "text": "Route B operates.",
                            "source_quote": OR_TEXT}]}
        self.assert_review(OR_TEXT, data, "slot_id")
        units = self.saved["coverage-units.json"]
        pb, _ = build_problem("A1-H1", units, {}, [], [])
        self.assertTrue(pb.unknown_slots)
        self.assertNotEqual(solve(pb)["status"], "COMPLETE")

    def test_misclassified_explicit_disclaimer_requires_review(self):
        self.assert_review(DISCLAIMER, payload([leaf("R1", DISCLAIMER, DISCLAIMER)]), "disclaimer")

    def test_required_finding_cannot_invert_its_quoted_disclaimer(self):
        inverted = "Continuation of every Jubilee provision is required."
        self.assert_review(DISCLAIMER, payload([leaf("R1", inverted, DISCLAIMER)]), "disclaimer")

    def test_structural_validation_cannot_be_disabled_with_verdict_lint(self):
        ctx = self.context(OR_TEXT, [{"units": [{"code": "R1", "type": "REQUIRED_SUPPORT",
                                               "text": "Route A operates.", "source_quote": OR_TEXT}]}],
                           finding_sized=False)
        with self.assertRaisesRegex(RuntimeError, "slot_id"):
            derive_units(ctx)

    def test_revision_replaces_connective_provenance_and_call_key(self):
        bad = {"units": [{"code": "R1", "type": "REQUIRED_SUPPORT", "text": "Route A operates.",
                           "source_quote": OR_TEXT}]}
        good = payload([leaf("R1", "Route A operates.", OR_TEXT, "choice"),
                        leaf("R2", "Route B operates.", OR_TEXT, "choice")], "ANY_OF")
        summary = derive_units(self.context(OR_TEXT, [bad, good]))
        self.assertEqual(summary["revised_hypotheses"], ["A1-H1"])
        units = self.saved["coverage-units.json"]
        self.assertEqual(list(slot_map(units)), ["choice"])
        self.assertTrue(all(u["active"] and u["slot_op"] == "ANY_OF" for u in units))
        compilation = self.saved["01_hypothesis-units/compilation.json"]["A1-H1"]
        self.assertEqual(compilation["sentence_readings"][0]["reading"], "ANY_OF")
        self.assertEqual(compilation["call_key"], "reply-2")
        self.assertEqual(compilation["initial_call_key"], "reply-1")

    def test_any_of_with_distinct_slots_is_rejected(self):
        data = payload([leaf("R1", "Route A operates.", OR_TEXT),
                        leaf("R2", "Route B operates.", OR_TEXT)], "ANY_OF")
        self.assert_review(OR_TEXT, data, "ANY_OF")

    def test_all_of_with_shared_slot_is_rejected(self):
        text = "The mechanism needs both route A and route B."
        data = payload([leaf("R1", "Route A operates.", text, "both"),
                        leaf("R2", "Route B operates.", text, "both")], "ALL_OF")
        self.assert_review(text, data, "ALL_OF")

    def test_valid_and_keeps_two_requirements(self):
        text = "The mechanism needs both route A and route B."
        data = payload([leaf("R1", "Route A operates.", text),
                        leaf("R2", "Route B operates.", text)], "ALL_OF")
        derive_units(self.context(text, [data]))
        self.assertEqual(len(slot_map(self.saved["coverage-units.json"])), 2)

    def test_mixed_and_of_or_expression_keeps_both_levels(self):
        text = "The mechanism requires route A and either route B or route C."
        data = payload([leaf("R1", "Route A operates.", text),
                        leaf("R2", "Route B operates.", text, "choice"),
                        leaf("R3", "Route C operates.", text, "choice")], "ALL_OF")
        data["sentence_readings"].append({"sentence_number": 1, "reading": "ANY_OF",
                                          "unit_codes": ["R2", "R3"], "note": "B and C are alternatives."})
        derive_units(self.context(text, [data]))
        self.assertEqual(list(slot_map(self.saved["coverage-units.json"])), ["R1", "choice"])

    def test_substantive_absence_claim_remains_required(self):
        text = "The text does not state a general household reversion rule."
        data = payload([leaf("R1", text, text, form="ABSENCE")])
        derive_units(self.context(text, [data]))
        self.assertTrue(required_for_coverage(self.saved["coverage-units.json"][0]))

    def test_correct_boundary_disclaimer_does_not_require_support(self):
        data = payload([{"code": "C1", "type": "CONTEXTUAL_CONSTRAINT", "constraint_kind": "BOUNDARY",
                         "text": DISCLAIMER, "source_quote": DISCLAIMER}], "DISCLAIMER")
        derive_units(self.context(DISCLAIMER, [data]))
        unit = self.saved["coverage-units.json"][0]
        self.assertTrue(unit["active"])
        self.assertFalse(required_for_coverage(unit))

    def test_direct_restatement_is_optional_or_explicitly_required(self):
        text = "An author explicitly endorses a recurring Jubilee framework."
        for required in (False, True):
            with self.subTest(required=required):
                data = payload([leaf("R1", text, text, form="STATED_OUTRIGHT",
                                     required_for_coverage=required, explicit_endorsement_required=required)])
                derive_units(self.context(text, [data]))
                self.assertEqual(required_for_coverage(self.saved["coverage-units.json"][0]), required)

    def test_bad_metadata_type_produces_review_error_not_parser_crash(self):
        self.assert_review(OR_TEXT, payload([leaf("R1", "Route A operates.", OR_TEXT, slot_id=[])]), "slot_id")

    def test_string_boolean_cannot_turn_optional_restatement_into_requirement(self):
        self.assert_review(OR_TEXT, payload([leaf("R1", OR_TEXT, OR_TEXT, form="STATED_OUTRIGHT",
                                                 required_for_coverage=False,
                                                 explicit_endorsement_required="false")]), "must be Boolean")

    def test_necessary_leaf_cannot_silently_become_optional(self):
        self.assert_review(OR_TEXT, payload([leaf("R1", "Route A operates.", OR_TEXT,
                                                 required_for_coverage=False)]), "silently optional")

    def test_legacy_local_units_do_not_acquire_fresh_api_requirements(self):
        data = {"units": [{"code": "R1", "type": "REQUIRED_SUPPORT", "text": "Route A operates.",
                           "source_quote": OR_TEXT}]}
        derive_units(self.context(OR_TEXT, [data], api=False))
        self.assertTrue(self.saved["coverage-units.json"][0]["active"])
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
