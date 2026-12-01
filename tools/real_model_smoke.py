"""Small paid smoke test for the repaired semantic roles.

Usage: python tools/real_model_smoke.py <key-file> [--model deepseek-flash]
Keys are read by the provider and never printed or copied into artifacts.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimreg.config import DEFAULT_CONFIG
from claimreg.language import parse_conformance_review, parse_transcoder
from claimreg.llm.base import LLMRequest
from claimreg.llm.router import LLM
from claimreg.prompts import PromptLibrary
from claimreg.util import write_json


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("key_file")
    ap.add_argument("--model", default="deepseek-flash")
    args = ap.parse_args()
    root = Path(__file__).resolve().parents[1]
    out = root / ".tmp" / "real-model-smoke"
    out.mkdir(parents=True, exist_ok=True)
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    cfg["_project_dir"] = str(out)
    cfg["default_provider"] = "deepseek"
    cfg["roles"] = {r: "deepseek" for r in cfg["roles"]}
    cfg["providers"]["deepseek"] = {
        "type": "openai", "base_url": "https://api.deepseek.com/v1", "model": args.model,
        "api_key_file": str(Path(args.key_file).resolve()), "max_output_tokens": 8000,
        "temperature": 0.0, "timeout_s": 120, "json_mode": False,
        "price_per_mtok_in": 0.28, "price_per_mtok_out": 0.42,
    }
    cfg["budget"] = {"max_calls": 12, "max_usd": 1.0, "concurrency": 2, "retries": 1}
    llm = LLM(cfg, out)
    prompts = PromptLibrary(root)
    results = {}

    h = {"id": "A1-H1", "axis_id": "A1", "axis_question": "Does treatment X increase blood flow in adults?",
         "axis_boundary": "Adults", "axis_scope": "Adults",
         "statement": "Treatment X increases blood flow in adults. The hypothesis does not claim that it cures every patient.",
         "assumptions": "", "falsification": "", "corroboration": ""}
    system, user, _ = prompts.render("units_derive.md", AXIS_ID="A1", AXIS_QUESTION=h["axis_question"],
        AXIS_BOUNDARY="Adults", AXIS_SCOPE="Adults", RIVALS="(none)", HID=h["id"],
        HYPOTHESIS_TEXT=h["statement"], HEADER_DEFINITIONS="(none)", REVISION_NOTE="")
    res = llm.call(LLMRequest(role="unit_deriver", system=system, user=user, expect_json=True,
                              tag="smoke:units", meta={"hypothesis": h}))
    results["units"] = res.parsed
    write_json(out / "units.json", res.parsed or {})

    compiler_cases = {
        "contrast": "Treatment X increases blood flow rather than merely reducing pain.",
        "alternatives": "Treatment X increases blood flow or reduces vascular resistance in adults.",
    }
    results["compiler_cases"] = {}
    for name, statement in compiler_cases.items():
        case = {**h, "id": f"A1-H1-{name}", "statement": statement}
        system, user, _ = prompts.render("units_derive.md", AXIS_ID="A1", AXIS_QUESTION=h["axis_question"],
            AXIS_BOUNDARY="Adults", AXIS_SCOPE="Adults", RIVALS="(none)", HID=case["id"],
            HYPOTHESIS_TEXT=statement, HEADER_DEFINITIONS="(none)", REVISION_NOTE="")
        case_res = llm.call(LLMRequest(role="unit_deriver", system=system, user=user, expect_json=True,
                                       tag=f"smoke:units:{name}", meta={"hypothesis": case}))
        results["compiler_cases"][name] = case_res.parsed
        write_json(out / f"units-{name}.json", case_res.parsed or {})

    source = "Treatment X increased blood flow by 20% in 60 adults after four weeks."
    system, user, _ = prompts.render("frd_validate.md", LABELS="[SOURCE] = source-reported finding",
        FRD_ID="FRD-SMOKE", ORIGIN_REF="SMOKE", QID="Q1", SOURCE_FILES="smoke.md", LOCATOR="Results",
        LABEL="[SOURCE]", PROVENANCE="OWN_RESULT", STATUS="ordinary", CLAIM=source,
        VERIFICATION="Check the claim and quotation.", SOURCE_NOTE="complete source", SOURCE_TEXT=source)
    res = llm.call(LLMRequest(role="frd_validator", system=system, user=user, expect_json=True,
                              tag="smoke:frd", meta={"frd": {}, "source": "smoke.md", "source_text": source}))
    results["frd"] = res.parsed
    write_json(out / "frd.json", res.parsed or {})

    raw = "Treatment X increased blood flow in adults."
    dictionary = "D-001 - blood flow (sense: hemodynamic measurement)\nBase form: blood flow\nDefinition: flow of blood\nScope: adults\nStatus: ACTIVE\nAliases: none"
    rulebook = "R-001 Comparison unpacking: [A] increased [endpoint] in [population] -> [A] increased [endpoint] in [population]."
    system, user, _ = prompts.render("transcode.md", DICTIONARY_ID="DICT-SMOKE", DICTIONARY=dictionary,
        RULEBOOK_ID="RULE-SMOKE", RULEBOOK=rulebook, ITEMS=f"ITEM W-SMOKE · WITNESS\n{raw}")
    res = llm.call(LLMRequest(role="transcoder", system=system, user=user, expect_json=False,
                              tag="smoke:transcode", meta={"items": [{"item_id": "W-SMOKE", "type": "WITNESS", "raw": raw}]}))
    parsed = parse_transcoder(res.text)
    transcoded = (parsed.get("W-SMOKE") or {}).get("transcoded", "")
    results["transcoder"] = {"raw": raw, "transcoded": transcoded, "response": res.text}
    write_json(out / "transcoder.json", results["transcoder"])

    system, user, _ = prompts.render("transcode_review.md",
        ITEMS=f"ITEM W-SMOKE · WITNESS\nORIGINAL:\n{raw}\nTRANSCODED:\n{transcoded}")
    res = llm.call(LLMRequest(role="transcode_reviewer", system=system, user=user, expect_json=True,
                              tag="smoke:conformance", salt="blind-original-transcoded-conformance",
                              meta={"items": [{"item_id": "W-SMOKE", "type": "WITNESS", "raw": raw, "transcoded": transcoded}]}))
    try:
        review = parse_conformance_review(res.text)
    except Exception as e:
        review = {"error": str(e), "response": res.text}
    results["conformance"] = review
    write_json(out / "conformance.json", review)

    witness = "In 60 adults, treatment X increased blood flow by 20% after four weeks."
    unit = "Treatment X increases blood flow in adults."
    matcher_results = {}
    for pas in ("a", "b"):
        system, user, _ = prompts.render(f"match_{pas}.md", UNIT_ID="A1-H1-R1", UNIT_TYPE="REQUIRED_SUPPORT",
            HID="A1-H1", UNIT_TEXT=unit, SATISFIED_BY="a study in adults", HYP_BRIEF=unit,
            WITNESSES=f"[W-SMOKE] {witness}")
        res = llm.call(LLMRequest(role=f"matcher_{pas}", system=system, user=user, expect_json=True,
                                  tag=f"smoke:match:{pas}", salt=f"pass-{pas}",
                                  meta={"unit": {"unit_id": "A1-H1-R1"}, "unit_text": unit,
                                        "witnesses": {"W-SMOKE": witness}, "pass": pas}))
        matcher_results[pas] = res.parsed
    results["matching"] = matcher_results
    write_json(out / "matching.json", matcher_results)
    write_json(out / "summary.json", {"model": args.model, "usage": llm.usage_summary(),
                                      "artifacts": sorted(p.name for p in out.glob("*.json"))})
    print(json.dumps({"model": args.model, "usage": llm.usage_summary(),
                      "units": bool(results["units"]), "frd": bool(results["frd"]),
                      "transcoded": bool(transcoded), "conformance": bool(review),
                      "matching": bool(matcher_results)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
