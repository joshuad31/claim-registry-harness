"""Independent semantic conformance review for compiled coverage requirements.

The structural compiler contract in ``units.py`` checks metadata and connective consistency.  This
review compares the proposed requirements with the controlling hypothesis and governing boundary.  It
is deliberately fail-closed: missing, malformed, changed or uncertain reviews cannot approve units for
matching.
"""
from __future__ import annotations

import re

from .llm.base import LLMRequest
from .util import canonical_json

PROTECTED_PROPERTIES = (
    "boolean_logic", "negation", "modality", "actor_action", "scope",
    "added_obligations", "omitted_necessary_clauses", "anchor_applicability",
)
VERDICTS = ("PASS", "REVISE", "UNSURE")
PROPERTY_VERDICTS = ("SAME", "CHANGED", "UNSURE")


def _label(value, allowed) -> str:
    """Return an exact permitted enum after formatting-only normalization.

    Case, surrounding whitespace and matching Markdown emphasis/backtick wrappers are harmless.
    Nothing after the enum is ignored: qualified approvals, template alternatives and mixed values
    such as ``PASS / UNSURE`` are invalid rather than being interpreted as approval.
    """
    if not isinstance(value, str):
        return ""
    label = value.strip()
    while len(label) >= 2 and label[0] in "`*_" and label[-1] == label[0]:
        label = label[1:-1].strip()
    label = re.sub(r"\s+", " ", label)
    folded = label.casefold()
    for candidate in allowed:
        if folded == candidate.casefold():
            return candidate
    return ""


def _label_problem(field: str, value, allowed) -> str:
    shown = repr(value)
    return f"{field} must be exactly one of {', '.join(allowed)}; got {shown}"


def parse_review(res, hypothesis_id: str) -> dict:
    """Validate one review without treating incomplete output as approval."""
    data = res.parsed if res is not None and isinstance(res.parsed, dict) else {}
    problems = []
    if data.get("hypothesis_id") != hypothesis_id:
        problems.append(f"hypothesis_id must be {hypothesis_id!r}")
    verdict = _label(data.get("verdict"), VERDICTS)
    if not verdict:
        problems.append(_label_problem("verdict", data.get("verdict"), VERDICTS))
    raw_props = data.get("protected_properties")
    props = {}
    if not isinstance(raw_props, dict):
        problems.append("protected_properties object is required")
    else:
        for key in PROTECTED_PROPERTIES:
            props[key] = _label(raw_props.get(key), PROPERTY_VERDICTS)
            if not props[key]:
                problems.append(_label_problem(f"protected property {key}", raw_props.get(key), PROPERTY_VERDICTS))
    raw_issues = data.get("issues")
    issues = []
    if not isinstance(raw_issues, list):
        problems.append("issues array is required")
    else:
        for n, row in enumerate(raw_issues, 1):
            if not isinstance(row, dict):
                problems.append(f"issue {n}: expected an object")
                continue
            prop = _label(row.get("property"), PROTECTED_PROPERTIES)
            codes = row.get("unit_codes")
            if not prop:
                problems.append(_label_problem(f"issue {n} property", row.get("property"), PROTECTED_PROPERTIES))
            if not isinstance(codes, list) or any(not isinstance(c, str) or not c.strip() for c in codes):
                problems.append(f"issue {n}: unit_codes must be an array of strings")
                codes = []
            problem = str(row.get("problem") or "").strip()
            correction = str(row.get("required_correction") or "").strip()
            if not problem or not correction:
                problems.append(f"issue {n}: problem and required_correction are required")
            issues.append({"property": prop, "unit_codes": codes, "problem": problem,
                           "required_correction": correction})
    reasoning = str(data.get("reasoning") or "").strip()
    if not reasoning:
        problems.append("nonempty reasoning is required")
    changed = [k for k, v in props.items() if v and v != "SAME"]
    if verdict == "PASS" and (changed or issues):
        problems.append("PASS cannot contain CHANGED/UNSURE properties or issues")
    if verdict == "REVISE" and not issues:
        problems.append("REVISE must identify at least one issue")
    passed = verdict == "PASS" and not problems and not changed and not issues
    return {
        "hypothesis_id": hypothesis_id,
        "verdict": verdict or "INVALID",
        "passed": passed,
        "protected_properties": props,
        "issues": issues,
        "reasoning": reasoning,
        "problems": problems,
        "call_key": getattr(res, "key", "") if res is not None else "",
        "model": getattr(res, "model", "") if res is not None else "",
        "parse_error": getattr(res, "parse_error", "") if res is not None else "no response",
        "raw": data,
        "raw_text": getattr(res, "text", "") if res is not None else "",
    }


def review_request(ctx, hypothesis: dict, compilation: dict, definitions: str, note: str = "") -> LLMRequest:
    system, user, _ = ctx.prompts.render(
        "compiler_review.md", AXIS_ID=hypothesis["axis_id"],
        AXIS_QUESTION=hypothesis.get("axis_question", ""),
        AXIS_BOUNDARY=hypothesis.get("axis_boundary", "") or "(none)",
        AXIS_SCOPE=hypothesis.get("axis_scope", "") or "(none)",
        HID=hypothesis["id"], HYPOTHESIS_TEXT=compilation["hypothesis_text"],
        HEADER_DEFINITIONS=definitions, COMPILATION_JSON=canonical_json(compilation["payload"]),
        REVIEW_NOTE=note)
    return LLMRequest(role="unit_reviewer", system=system, user=user,
                      tag=f"units-review:{hypothesis['id']}" + (":re-review" if note else ""),
                      meta={"hypothesis": hypothesis})


def review_many(ctx, hypotheses: list[dict], compilations: dict[str, dict], definitions: str,
                note: str = "") -> dict[str, dict]:
    requests = [review_request(ctx, h, compilations[h["id"]], definitions, note) for h in hypotheses]
    responses = ctx.llm.call_many(requests)
    return {h["id"]: parse_review(res, h["id"]) for h, res in zip(hypotheses, responses)}


def correction_note(review: dict, previous=None) -> str:
    """A bounded compiler correction request derived from a failed review."""
    issues = review.get("issues") or []
    detail = [{"property": i.get("property", ""), "unit_codes": i.get("unit_codes", []),
               "problem": i.get("problem", ""), "required_correction": i.get("required_correction", "")}
              for i in issues]
    return ("\nCONFORMANCE REVIEW REQUESTED. An independent reviewer found that the proposed requirements "
            "do not faithfully preserve the hypothesis/governing boundary.\n"
            f"Reviewer verdict: {review.get('verdict', 'INVALID')}\n"
            f"Reviewer reasoning: {review.get('reasoning') or '(none recorded)'}\n"
            f"Reviewer problems: {review.get('problems') or []}\n"
            f"Issues: {detail}\n"
            + (f"Previous compilation:\n{canonical_json(previous)}\n" if previous is not None else "")
            + "Return the complete corrected unit list with valid structure and exact source quotations. "
            "Do not merely agree with the reviewer; correct the compilation itself.\n")
