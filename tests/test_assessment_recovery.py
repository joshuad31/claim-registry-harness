"""Validation-aware cache hits and bounded recovery of required assessments."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fakes  # noqa: E402
from claimreg.assess import assess_stage  # noqa: E402
from claimreg.config import load_config  # noqa: E402
from claimreg.llm.base import LLMRequest, LLMResponse  # noqa: E402
from claimreg.llm.router import LLM  # noqa: E402
from claimreg.pipeline import run_pipeline  # noqa: E402
from claimreg.runctx import RunContext  # noqa: E402
from claimreg.util import read_json, write_json  # noqa: E402
from scratch import cleanup, scratch_dir  # noqa: E402


def answer(vector, note="Assessment"):
    return (note + "\n\n```json\n" + json.dumps({"allocations": {"A1": vector}}) + "\n```\n")


GOOD = answer({"A1-H1": 32, "A1-H2": 32, "A1-H3": 0})
BAD = answer({"A1-H1": 65, "A1-H2": -1, "A1-H3": 0})


class RouterValidationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir("router-validation")
        fakes.reset()
        self.provider_calls = []

        def provider(req, prov):
            self.provider_calls.append(req.tag)
            if req.tag.startswith("t"):
                return {"wrong": True}
            return GOOD if req.tag == "good" else "plain text answer"

        fakes.SCRIPTS["a"] = provider
        write_json(self.tmp / "project.json", {
            "roles": {"assessor": "a"},
            "providers": {"a": {"type": "scripted", "model": "m", "script": "a"}},
            "budget": {"concurrency": 1}})
        self.llm = LLM(load_config(self.tmp))

    def tearDown(self):
        cleanup(self.tmp)

    def test_invalid_cached_non_json_is_validated_then_fresh_answer_is_used(self):
        first = self.llm.call(LLMRequest(role="assessor", system="s", user="u",
                                        expect_json=False, tag="bad"))
        req = LLMRequest(role="assessor", system="s", user="u", expect_json=False, tag="good")
        key = self.llm.key_for(req)
        write_json(self.llm._cache_path(key), {"response": first.to_record()})
        self.provider_calls.clear()
        hit = self.llm.call(req, validate=lambda text: "" if text == GOOD else "not an assessment")
        self.assertFalse(hit.cached)
        self.assertEqual(hit.text, GOOD)
        self.assertEqual(self.provider_calls, ["good"])
        again = self.llm.call(req, validate=lambda text: "" if text == GOOD else "not an assessment")
        self.assertTrue(again.cached)
        self.assertEqual(len(self.provider_calls), 1)

    def test_cached_json_is_checked_against_the_validator(self):
        req = LLMRequest(role="assessor", system="s", user="json", tag="t")
        first = self.llm.call(req)
        self.assertEqual(first.parsed, {"wrong": True})
        key = self.llm.key_for(req)
        write_json(self.llm._cache_path(key), {"response": first.to_record()})
        self.provider_calls.clear()
        fresh = self.llm.call(req, validate=lambda value: "" if value == {"ok": True} else "bad JSON value")
        self.assertFalse(fresh.cached)
        self.assertIn("validation: bad JSON value", fresh.parse_error)
        self.assertTrue(self.provider_calls)

    def test_truncated_cached_json_is_bypassed(self):
        req = LLMRequest(role="assessor", system="s", user="u", expect_json=True, tag="cached-truncated")
        key = self.llm.key_for(req)
        bad = LLMResponse(text='{"units":', parsed=None, finish_reason="length", key=key)
        write_json(self.llm._cache_path(key), {"response": bad.to_record()})
        fakes.SCRIPTS["a"] = lambda request, prov: {"units": []}
        res = self.llm.call(req)
        self.assertFalse(res.cached)
        self.assertEqual(res.parsed, {"units": []})

    def test_truncated_json_is_retried_with_a_larger_output_budget(self):
        calls = []

        def truncated_once(req, prov):
            calls.append(req.max_output_tokens)
            if len(calls) == 1:
                return LLMResponse(text='{"units":', parsed=None, finish_reason="length")
            return {"units": [{"code": "R1"}]}

        fakes.SCRIPTS["a"] = truncated_once
        req = LLMRequest(role="assessor", system="s", user="u", expect_json=True,
                         tag="truncated", max_output_tokens=100)
        res = self.llm.call(req)
        self.assertEqual(res.parsed, {"units": [{"code": "R1"}]})
        self.assertEqual(len(calls), 2)
        self.assertGreater(calls[1], calls[0])

    def test_valid_cached_non_json_is_reused_and_explicit_bypass_gets_a_fresh_answer(self):
        req = LLMRequest(role="assessor", system="s", user="u", expect_json=False, tag="good")
        self.llm.call(req)
        hit = self.llm.call(req, validate=lambda text: "" if text == GOOD else "bad")
        self.assertTrue(hit.cached)
        self.assertEqual(len(self.provider_calls), 1)
        fresh = self.llm.call(req, use_cache=False)
        self.assertFalse(fresh.cached)
        self.assertEqual(len(self.provider_calls), 2)

    def test_request_key_includes_output_budget_and_extra_body(self):
        base = LLMRequest(role="assessor", system="s", user="u", tag="key")
        bigger = LLMRequest(role="assessor", system="s", user="u", tag="key", max_output_tokens=9000)
        thinking = LLMRequest(role="assessor", system="s", user="u", tag="key",
                              extra_body={"thinking": {"type": "disabled"}})
        self.assertNotEqual(base.key("m"), bigger.key("m"))
        self.assertNotEqual(base.key("m"), thinking.key("m"))

    def test_offline_cache_only_returns_explicit_miss_without_provider_call(self):
        self.llm.cfg["offline_cache_only"] = True
        req = LLMRequest(role="assessor", system="s", user="u", tag="offline-miss")
        res = self.llm.call(req)
        self.assertEqual(res.parsed, {})
        self.assertEqual(res.parse_error, "offline cache miss")
        self.assertEqual(self.provider_calls, [])


class AssessmentRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir("assessment-recovery")
        fakes.reset()
        self.answers = {"a": GOOD, "b": GOOD}
        fakes.SCRIPTS.update({
            "a": lambda req, prov: self.answers["a"],
            "b": lambda req, prov: self.answers["b"],
        })
        self.project = self.tmp / "project"
        write_json(self.project / "project.json", {
            "roles": {"assessor": "a", "assessor_b": "b"},
            "providers": {n: {"type": "scripted", "model": n, "script": n} for n in ("a", "b")},
            "assess": {"study_identity": False, "second_reader": "on"},
            "budget": {"concurrency": 1, "retries": 0}})
        self.ctx = RunContext(self.project, "RUN-TEST", create=True, quiet=True)
        self.ctx._frame = {"title": "Test", "gauge": 64, "axes": [{
            "axis_id": "A1", "question": "Which?", "hypotheses": [
                {"id": f"A1-H{i}", "statement": f"Statement {i}"} for i in (1, 2, 3)]}]}

    def tearDown(self):
        cleanup(self.tmp)

    def poison_cache(self, role="assessor"):
        """Replace an original cached assessment with a malformed non-JSON answer."""
        paths = sorted(self.ctx.llm.cache_dir.glob("*/*.json"))
        paths = [p for p in paths if read_json(p).get("request", {}).get("role") == role]
        self.assertEqual(len(paths), 1)
        record = read_json(paths[0])
        record["response"].update(text=BAD, parsed=None, parse_error="", cached=False)
        write_json(paths[0], record)
        return paths[0], record

    def test_disabled_assessment_replaces_stale_record_with_skip_marker(self):
        write_json(self.ctx.p("reports", "assessment.json"), {"allocations": {"A1": {"A1-H1": 64}}})
        self.ctx.cfg["assess"]["enabled"] = False
        fakes.CALLS.clear()
        result = assess_stage(self.ctx)
        self.assertTrue(result["skipped"])
        report = read_json(self.ctx.p("reports", "assessment.json"))
        self.assertTrue(report["skipped"])
        self.assertNotIn("allocations", report)
        self.assertEqual(fakes.CALLS, [])

    def test_malformed_cached_assessment_recovers_fresh_and_preserves_second_reader(self):
        assess_stage(self.ctx)
        cache_path, old_record = self.poison_cache()
        fakes.CALLS.clear()
        result = assess_stage(self.ctx)
        self.assertEqual(result["allocations"]["A1"]["A1-H1"], 32)
        self.assertEqual(result["problems"], [])
        assessor_calls = [c for c in fakes.CALLS if c[1] == "assessor"]
        self.assertEqual(len(assessor_calls), 1, assessor_calls)
        self.assertIn(":recovery", assessor_calls[0][2])
        self.assertEqual(len([c for c in fakes.CALLS if c[1] == "assessor_b"]), 0)  # valid cached second reading
        report = read_json(self.ctx.p("reports", "assessment.json"))
        self.assertEqual(report["second_reading"]["allocations"]["A1"]["A1-H1"], 32)
        self.assertEqual(read_json(cache_path), old_record, "the malformed global cache entry must remain intact")

    def test_still_invalid_after_one_fresh_attempt_fails_the_stage(self):
        assess_stage(self.ctx)
        self.poison_cache()
        self.answers["a"] = BAD
        fakes.CALLS.clear()
        with self.assertRaisesRegex(RuntimeError, "assessment stage failed"):
            assess_stage(self.ctx)
        self.assertEqual(len([c for c in fakes.CALLS if c[1] == "assessor"]), 1)
        report = read_json(self.ctx.p("reports", "assessment.json"))
        self.assertNotIn("A1", report["allocations"])
        self.assertIn("rejected_allocations", report)
        fakes.CALLS.clear()
        out = run_pipeline(self.ctx, only=["assess"])
        self.assertEqual(out["status"], "error", out)
        self.assertEqual(out["stage"], "assess")
        self.assertIn("assessment stage failed", out["error"])
        self.assertEqual(self.ctx.stage_state()["assess"]["status"], "error")
        self.assertEqual(len([c for c in fakes.CALLS if c[1] == "assessor"]), 1)

    def test_malformed_second_reader_remains_nonfatal(self):
        assess_stage(self.ctx)
        self.answers["b"] = BAD
        self.poison_cache("assessor_b")
        fakes.CALLS.clear()
        result = assess_stage(self.ctx)
        self.assertEqual(result["allocations"]["A1"]["A1-H1"], 32)
        self.assertEqual(result["problems"], [])
        report = read_json(self.ctx.p("reports", "assessment.json"))
        self.assertTrue(report["second_reading"]["problems"])
        self.assertNotIn("A1", report["second_reading"]["allocations"])


if __name__ == "__main__":
    unittest.main()
