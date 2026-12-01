"""Focused tests for blind transcoder conformance review and qualification."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from claimreg.config import load_config  # noqa: E402
from claimreg.language import (CONFORMANCE_FIXTURES, PROTECTED_PROPERTIES, _run_transcoder,
                               parse_conformance_review, parse_transcoder, qualify_conformance,
                               transcode_questions)  # noqa: E402
from claimreg.llm.base import LLMResponse  # noqa: E402
from claimreg.llm.local import LocalProvider  # noqa: E402
from claimreg.prompts import PromptLibrary  # noqa: E402
from claimreg.util import read_json, write_json  # noqa: E402
from scratch import cleanup, scratch_dir  # noqa: E402


def review_row(item_id, verdict="SAME", changed="", reason="fake blind review"):
    props = {p: "SAME" for p in PROTECTED_PROPERTIES}
    if changed:
        props[changed] = verdict if verdict in ("CHANGED", "UNSURE") else "CHANGED"
    return {"item_id": item_id, "verdict": verdict, "protected_properties": props,
            "changed_properties": [changed] if changed else [], "reason": reason}


class FakeContext:
    def __init__(self, root, mode="labels"):
        self.root = root
        self.cfg = {"language": {"mode": mode, "transcode_batch": 20, "conformance_batch": 20},
                    "witness": {"transcoded_ceiling": 80}}
        self.prompts = PromptLibrary(root)
        self.saved = {}
        self.p("language", "02_dictionary").mkdir(parents=True, exist_ok=True)
        self.p("language", "03_canonicalizer").mkdir(parents=True, exist_ok=True)
        write_json(self.p("language", "02_dictionary/dictionary-entries.json"), {"entries": []})
        self.p("language", "03_canonicalizer/rulebook.md").write_text("Preserve meaning.\n", encoding="utf-8")

    def p(self, area, rel):
        return self.root / area / rel

    def load(self, area, rel, default=None):
        return read_json(self.p(area, rel), default=default)

    def save(self, area, rel, data, tag):
        self.saved[(area, rel)] = data
        write_json(self.p(area, rel), data)


class FakeLLM:
    def __init__(self):
        self.requests = []
        self.rewrites = {}
        self.statuses = {}
        self.reviews = {}
        self.omit_transcoder = set()
        self.duplicate_transcoder = set()
        self.omit_review = set()
        self.malformed_review = False
        self.fixture_overrides = {}

    def _transcoder(self, req):
        blocks = []
        for it in req.meta.get("items", []):
            item_id = it["item_id"]
            if item_id in self.omit_transcoder:
                continue
            new = self.rewrites.get(item_id, it["raw"])
            status = self.statuses.get(item_id, "PASS")
            block = (f"### {item_id} · {it['type']} · {status}\nOriginal: {it['raw']}\n"
                     f"Transcoded: {new}\nBindings: none\nRules: none\nCheck: {status}")
            blocks.append(block)
            if item_id in self.duplicate_transcoder:
                blocks.append(block)
        return "\n\n".join(blocks)

    def _reviewer(self, req):
        fixtures = {f["id"]: f for f in CONFORMANCE_FIXTURES}
        rows = []
        for it in req.meta.get("items", []):
            item_id = it["item_id"]
            if item_id in fixtures:
                f = fixtures[item_id]
                verdict, changed = self.fixture_overrides.get(item_id, (f["expected"], f["property"]))
                rows.append(review_row(item_id, verdict, changed, "fixture"))
            elif item_id not in self.omit_review:
                verdict, changed = self.reviews.get(item_id, ("SAME", ""))
                rows.append(review_row(item_id, verdict, changed))
        if self.malformed_review and any(it["item_id"] not in fixtures for it in req.meta.get("items", [])):
            return "not json"
        return json.dumps({"items": rows})

    def call_many(self, reqs):
        self.requests.extend(reqs)
        out = []
        for req in reqs:
            text = self._transcoder(req) if req.role == "transcoder" else self._reviewer(req)
            out.append(LLMResponse(text=text, key=f"response-{len(self.requests)}", finish_reason="stop"))
        return out


class TranscodeConformanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = scratch_dir("transcode-conformance")
        self.ctx = FakeContext(self.tmp)
        self.llm = FakeLLM()
        self.ctx.llm = self.llm

    def tearDown(self):
        cleanup(self.tmp)

    def item(self, item_id="W-1", raw="Drug A increased flow in men with BPH.", typ="WITNESS"):
        return {"item_id": item_id, "type": typ, "raw": raw}

    def run_item(self, item, ceiling=None):
        qualification = _run_transcoder(self.ctx, [item], lambda it: ceiling)
        return qualification

    def test_same_requires_a_separate_blind_request_and_records_it(self):
        item = self.item()
        self.llm.rewrites[item["item_id"]] = "In men with BPH, flow increased after drug A."
        qualification = self.run_item(item)
        self.assertTrue(qualification["qualified"])
        self.assertEqual(qualification["passed"], qualification["fixtures"])
        self.assertEqual(item["status"], "PASS")
        self.assertEqual(item["conformance"]["verdict"], "SAME")
        self.assertTrue(item["review_call_key"])
        requests = [r for r in self.llm.requests if r.role == "transcode_reviewer"]
        self.assertTrue(requests)
        production = next(r for r in requests if ":conformance:" in r.tag)
        self.assertIn("ORIGINAL:\n" + item["raw"], production.user)
        self.assertIn("TRANSCODED:\n" + item["transcoded"], production.user)
        self.assertNotIn("DICTIONARY", production.user)
        self.assertNotIn("RULEBOOK", production.user)
        self.assertNotIn("Bindings:", production.user)
        self.assertNotIn("Check:", production.user)
        self.assertEqual(set(production.meta["items"][0]), {"item_id", "type", "raw", "transcoded"})
        self.assertEqual({r.role for r in self.llm.requests}, {"transcoder", "transcode_reviewer"})

    def test_changed_and_unsure_reviews_are_review(self):
        cases = [
            ("polarity", "Drug A increased flow.", "Drug A did not increase flow."),
            ("scope", "Drug A improved voiding in men with BPH.", "Drug A improved voiding in rats."),
            ("modality", "Drug A must improve voiding.", "Drug A may improve voiding."),
            ("conditions", "Drug A reaches tissue and flow improves.", "If drug A reaches tissue, flow improves."),
            ("actor_roles", "Drug A reduced fibrosis.", "Fibrosis reduced drug A exposure."),
        ]
        for prop, raw, new in cases:
            with self.subTest(prop=prop):
                self.llm.requests.clear()
                item = self.item(raw=raw)
                self.llm.rewrites[item["item_id"]] = new
                self.llm.reviews[item["item_id"]] = ("CHANGED", prop)
                self.run_item(item)
                self.assertEqual(item["status"], "REVIEW")
                self.assertEqual(item["conformance"]["protected_properties"][prop], "CHANGED")
        item = self.item()
        self.llm.reviews[item["item_id"]] = ("UNSURE", "scope")
        self.run_item(item)
        self.assertEqual(item["status"], "REVIEW")
        self.assertEqual(item["conformance"]["verdict"], "UNSURE")

    def test_missing_malformed_and_inconsistent_reviews_never_pass(self):
        for mode in ("missing", "malformed", "conflict"):
            with self.subTest(mode=mode):
                self.llm.requests.clear()
                item = self.item()
                self.llm.omit_review.clear()
                self.llm.malformed_review = False
                if mode == "missing":
                    self.llm.omit_review.add(item["item_id"])
                elif mode == "malformed":
                    self.llm.malformed_review = True
                else:
                    original = self.llm._reviewer

                    def conflict(req):
                        if not any(it["item_id"] == item["item_id"] for it in req.meta.get("items", [])):
                            return original(req)
                        row = review_row(item["item_id"])
                        row["protected_properties"]["polarity"] = "CHANGED"
                        return json.dumps({"items": [row]})

                    self.llm._reviewer = conflict
                try:
                    self.run_item(item)
                finally:
                    if mode == "conflict":
                        self.llm._reviewer = original
                self.assertEqual(item["status"], "REVIEW")
                self.assertFalse(item["conformance"]["valid"])

    def test_mechanical_or_transcoder_failure_is_review_without_production_review(self):
        item = self.item(raw="Drug A increased flow by 4.5 mL/s.")
        self.llm.rewrites[item["item_id"]] = "Drug A increased flow by 1.2 mL/s."
        self.run_item(item)
        self.assertEqual(item["status"], "REVIEW")
        self.assertIn("numbers changed", item["check"])
        self.assertFalse([r for r in self.llm.requests if r.role == "transcode_reviewer" and ":conformance:" in r.tag])

        self.llm.requests.clear()
        item = self.item()
        self.llm.statuses[item["item_id"]] = "REVIEW"
        self.run_item(item)
        self.assertEqual(item["status"], "REVIEW")
        self.assertIn("transcoder status is REVIEW", item["check"])

    def test_qualification_maps_every_fixture_across_small_batches(self):
        self.ctx.cfg["language"]["conformance_batch"] = 3
        qualification = qualify_conformance(self.ctx)
        self.assertTrue(qualification["qualified"], qualification["errors"])
        self.assertEqual(qualification["fixtures"], len(CONFORMANCE_FIXTURES))
        self.assertEqual(len({r["item_id"] for r in qualification["rows"]}), len(CONFORMANCE_FIXTURES))
        self.assertEqual(qualification["passed"], len(CONFORMANCE_FIXTURES))

    def test_fixture_contract_and_failed_qualification_withhold_pass(self):
        changed = [f for f in CONFORMANCE_FIXTURES if f["expected"] == "CHANGED"]
        self.assertEqual({f["property"] for f in changed},
                         {"polarity", "scope", "modality", "conditions", "actor_roles"})
        self.assertTrue(any(f["expected"] == "SAME" for f in CONFORMANCE_FIXTURES))
        self.llm.fixture_overrides["TC-FX-01"] = ("SAME", "")
        item = self.item()
        qualification = self.run_item(item)
        self.assertFalse(qualification["qualified"])
        self.assertIn("polarity_changed", qualification["unqualified_patterns"])
        self.assertEqual(item["status"], "REVIEW")
        self.assertIn("failed qualification", item["check"])
        self.assertFalse([r for r in self.llm.requests if r.role == "transcoder"])

    def test_duplicate_or_mismatched_transcoder_blocks_are_review(self):
        item = self.item()
        self.llm.duplicate_transcoder.add(item["item_id"])
        self.run_item(item)
        self.assertEqual(item["status"], "REVIEW")
        self.assertIn("duplicate transcoder blocks", item["check"])

        self.llm.requests.clear()
        self.llm.duplicate_transcoder.clear()
        item = self.item()
        original = self.llm._transcoder
        self.llm._transcoder = lambda req: original(req).replace("Original: " + item["raw"],
                                                                  "Original: a different item")
        try:
            self.run_item(item)
        finally:
            self.llm._transcoder = original
        self.assertEqual(item["status"], "REVIEW")
        self.assertIn("Original does not match", item["check"])

    def test_identity_mode_is_explicit_and_makes_no_calls(self):
        self.ctx.cfg["language"]["mode"] = "off"
        questions = {"Q1": {"qid": "Q1", "text": "What did the trial report?"}}
        records = transcode_questions(self.ctx, questions, ["Q1"])
        self.assertEqual(self.llm.requests, [])
        self.assertEqual(records["Q1"]["status"], "IDENTITY")
        self.assertEqual(records["Q1"]["conformance"]["semantic_review"], "NOT_RUN")
        saved = self.ctx.saved[("witnesses", "01_question-applications/transcoded-questions.json")]
        self.assertEqual(saved["items"][0]["status"], "IDENTITY")
        self.assertIn("not a semantic PASS", saved["note"])

    def test_local_rules_identity_is_review_not_semantic_pass(self):
        local = LocalProvider("local", {"model": "local-rules-v1"}, self.tmp)

        class LocalLLM:
            def call_many(inner, reqs):
                return [local.complete(req, f"local-{i}") for i, req in enumerate(reqs)]

        self.ctx.llm = LocalLLM()
        item = self.item()
        qualification = self.run_item(item)
        self.assertFalse(qualification["qualified"])
        self.assertEqual(item["status"], "REVIEW")
        self.assertIn("failed qualification", item["check"])

    def test_reviewer_role_is_registered_and_independently_routable(self):
        cfg = load_config(self.tmp)
        self.assertIn("transcode_reviewer", cfg["roles"])
        write_json(self.tmp / "project.json", {"roles": {"transcode_reviewer": "mock"}})
        cfg = load_config(self.tmp)
        self.assertEqual(cfg["roles"]["transcode_reviewer"], "mock")


class ConformanceParsingTest(unittest.TestCase):
    def test_fenced_json_trailing_comma_and_bare_array_are_accepted(self):
        row = review_row("W-1")
        fenced = "Here is the review:\n```json\n" + json.dumps({"items": [row]})[:-1] + ",\n}\n```"
        self.assertTrue(parse_conformance_review(fenced)["W-1"]["valid"])
        bare = json.dumps([row])
        self.assertEqual(parse_conformance_review(bare)["W-1"]["verdict"], "SAME")

    def test_partial_duplicate_and_unknown_property_rows_are_invalid(self):
        partial = review_row("W-1")
        del partial["protected_properties"]["conditions"]
        rows = parse_conformance_review(json.dumps({"items": [partial]}))
        self.assertFalse(rows["W-1"]["valid"])
        self.assertIn("conditions", " ".join(rows["W-1"]["issues"]))

        duplicate = parse_conformance_review(json.dumps({"items": [review_row("W-1"), review_row("W-1")]}))
        self.assertFalse(duplicate["W-1"]["valid"])
        self.assertIn("duplicate item_id", duplicate["W-1"]["issues"])

        unknown = review_row("W-1")
        unknown["changed_properties"] = ["actor"]
        rows = parse_conformance_review(json.dumps({"items": [unknown]}))
        self.assertFalse(rows["W-1"]["valid"])
        self.assertIn("unknown changed properties", " ".join(rows["W-1"]["issues"]))

    def test_invalid_json_raises_instead_of_guessing(self):
        with self.assertRaises(ValueError):
            parse_conformance_review("SAME, probably fine")

    def test_transcoder_parser_accepts_markdown_and_marks_duplicates(self):
        block = ("### **W-1** | **WITNESS** | **PASS**\n"
                 "- **Original:** Drug A increased flow.\n"
                 "- **Transcoded:** Flow increased after drug A.\n"
                 "- **Bindings:** none\n- **Rules:** none\n- **Check:** PASS")
        parsed = parse_transcoder(block)
        self.assertEqual(parsed["W-1"]["transcoded"], "Flow increased after drug A.")
        parsed = parse_transcoder(block + "\n\n" + block)
        self.assertTrue(parsed["W-1"]["duplicate"])


if __name__ == "__main__":
    unittest.main()
