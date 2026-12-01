"""Coverage units: the internal matching representation of each hypothesis (spec 2.2).

One model call per hypothesis.  Every unit must quote the human-written text
(or a header passage that defines a term the hypothesis uses) verbatim; the
quote is checked mechanically.  A unit whose quote cannot be found is kept
for audit but excluded from coverage (``active: false``), because an
unanchored unit may introduce a commitment the human never approved.
"""

from __future__ import annotations

import re
from copy import deepcopy

from .compiler_review import correction_note, review_many
from .corpus import find_quote
from .header import all_hypotheses, hypothesis_text
from .llm.base import LLMRequest
from .llm.jsonparse import as_list
from .util import canonical_json, read_text, sha256_text, truncate_words

TYPES = ("REQUIRED_SUPPORT", "CONTEXTUAL_CONSTRAINT", "ADVERSE_TEST",
         "CORROBORATING_EXPECTATION", "EVALUATIVE_JUDGMENT")
MATCHABLE = ("REQUIRED_SUPPORT", "CONTEXTUAL_CONSTRAINT", "ADVERSE_TEST", "CORROBORATING_EXPECTATION")
# A CONTEXTUAL_CONSTRAINT is one of two things.  A BOUNDARY declares what the hypothesis is about (its
# population, intervention, comparator, outcome, setting or time frame): it is true by the hypothesis's
# own definition, so no finding can refute it, and a study from outside it is out of scope, not a
# contradiction.  A PREMISE is a factual assumption about the world that a finding could show false.
CONSTRAINT_KINDS = ("BOUNDARY", "PREMISE")


def slot_of(u: dict) -> str:
    """The logical requirement slot for a leaf (legacy records use the unit id)."""
    return str((u or {}).get("slot_id") or (u or {}).get("unit_id") or "")


def _required_intent(u: dict) -> bool:
    if (u or {}).get("type") != "REQUIRED_SUPPORT":
        return False
    if (u or {}).get("explicit_endorsement_required"):
        return True
    return bool((u or {}).get("required_for_coverage", True)) and not (
        str((u or {}).get("form") or "").upper() == "STATED_OUTRIGHT")


def required_for_coverage(u: dict) -> bool:
    """Whether an active leaf is mandatory. Direct restatements remain matchable but optional."""
    return bool((u or {}).get("active")) and _required_intent(u)


def slot_map(units: list[dict], hypothesis_id: str | None = None) -> dict[str, list[dict]]:
    """Always-written slot -> active required leaf map, including unresolved slots."""
    out: dict[str, list[dict]] = {}
    for u in units:
        if hypothesis_id and u.get("hypothesis_id") != hypothesis_id:
            continue
        if not _required_intent(u):
            continue
        out.setdefault(slot_of(u), []).append(u)
    for leaves in out.values():
        leaves.sort(key=lambda u: u["unit_id"])
    return dict(sorted(out.items()))


def constraint_kind(u: dict, overrides: dict | None = None) -> str:
    """BOUNDARY or PREMISE for a CONTEXTUAL_CONSTRAINT unit, "" for any other unit.

    The kind comes from the unit compiler (``constraint_kind`` on the unit) or from the run's recorded
    manual override ``coverage.constraint_kinds`` ({unit_id: kind}), which wins.  A constraint nobody
    classified is a PREMISE: that keeps the rule every earlier run used."""
    if (u or {}).get("type") != "CONTEXTUAL_CONSTRAINT":
        return ""
    k = str((overrides or {}).get(u.get("unit_id")) or u.get("constraint_kind") or "").strip().upper()
    return "BOUNDARY" if k.startswith("BOUND") else "PREMISE"


def _norm_type(t: str) -> str:
    t = (t or "").upper().replace(" ", "_")
    for k in TYPES:
        if k in t or t in k:
            return k
    if t.startswith("REQ"):
        return "REQUIRED_SUPPORT"
    if t.startswith("CON"):
        return "CONTEXTUAL_CONSTRAINT"
    if t.startswith("ADV"):
        return "ADVERSE_TEST"
    if t.startswith("COR"):
        return "CORROBORATING_EXPECTATION"
    if t.startswith("EVA"):
        return "EVALUATIVE_JUDGMENT"
    return "REQUIRED_SUPPORT"


def header_definitions(frame: dict, header_text: str, max_words: int = 1600) -> str:
    parts = []
    if frame.get("mission"):
        parts.append(truncate_words(re.sub(r"\s+", " ", frame["mission"]), max_words))
    if frame.get("decisive_tests"):
        parts.append("Decisive-test map:\n" + "\n".join(f"- {t['test']}: {t['question']}"
                                                        for t in frame["decisive_tests"]))
    return "\n\n".join(parts) or "(none)"


# A REQUIRED_SUPPORT unit is matched against single witnesses (one published finding each), so it
# must be finding-sized.  These phrases mark a verdict about the evidence base instead; no single
# finding can establish one, and a required verdict would make complete coverage impossible.
_VERDICT = re.compile(
    r"\b(?:(?:available|existing|affirmative|current|the)\s+(?:\w+\s+){0,4}?evidence\s+"
    r"(?:supports?|demonstrates?|shows?|establish\w*|leaves?|cannot|does not|is (?:in)?sufficient|makes?)"
    r"|(?:supported|materially supported)\s+(?:premises?|rationale)"
    r"|(?:the|a|this)\s+(?:therapeutic\s+|mechanistic\s+|causal\s+)?rationale\b"
    r"|sufficient(?:ly)?\s+to\s+(?:specify|design|justify|warrant|fill)"
    r"|coherent\s+(?:causal\s+|mechanistic\s+)?(?:explanation|account|case)"
    r"|trial[- ]specification|specification\s+slots?"
    r"|(?:un)?resolved\s+links?|decisive\s+links?"
    r"|not\s+(?:presently\s+|yet\s+|currently\s+)?determined"
    r"|cannot\s+(?:be\s+)?(?:distinguish|specif|discriminat)\w*"
    r"|uncertainty\s+is\s+locali[sz]ed"
    r"|\bevidence\s+(?:is|are|remains?)\s+(?:un\w+|conflicting|poorly|compatible|insufficient|lacking|absent|missing)"
    r"|\bH[1-9]\b)", re.I)


def verdict_sized(text: str) -> str:
    """The phrase that marks ``text`` as a verdict about the evidence base, or ""."""
    m = _VERDICT.search(text or "")
    return m.group(0) if m else ""


# An ABSENCE unit can faithfully report that a particular passage or text lacks something.  That
# is a finding about the named text, not a verdict about the evidence base as a whole.  Keep this
# exception narrow: the compiler must explicitly classify the unit as ABSENCE and attribute the
# absence to a passage/text/document/source/record.  Other "evidence is absent" wording still
# receives the ordinary verdict-sized safeguard.
_ATTRIBUTED_ABSENCE = re.compile(
    r"\b(?:passage|text|document|source|record)\b[^.!?]{0,80}\b"
    r"(?:states?|says?|reports?|indicates?|records?|shows?|contains?)\b[^.!?]{0,100}\b"
    r"(?:absent|missing|lacks?|no\s+(?:evidence|statement|mention|rule|right|provision|claim))\b",
    re.I)


def _unit_verdict_sized(u: dict) -> str:
    text = str((u or {}).get("text") or "")
    if (u or {}).get("form") == "ABSENCE" and _ATTRIBUTED_ABSENCE.search(text):
        return ""
    return verdict_sized(text)


# A narrow guard for explicit limits on the hypothesis's commitments, not a general
# natural-language classifier. "The text does not state P" is a substantive absence
# claim and deliberately does not match this expression.
_DISCLAIMER = re.compile(
    r"\b(?:this|that|the\s+(?:hypothesis|claim|interpretation)|our\s+(?:hypothesis|claim))"
    r"(?:\s+(?:hypothesis|claim|interpretation))?\s+(?:does\s+not|doesn't)\s+"
    r"(?:claim|require|entail|imply|assert|assume)\b", re.I)
_FORMS = {"SINGLE", "COMPOUND", "STATED_OUTRIGHT", "ABSENCE"}
_READINGS = {"SINGLE", "ALL_OF", "ANY_OF", "CONTRAST", "DISCLAIMER", "VERDICT", "NOT_COMPILED"}


def _contract_problems(res, parsed: list[dict]) -> list[str]:
    """Validate fresh API output without guessing its missing Boolean structure.

    Legacy units and local-engine units do not pass through this contract. This
    validates declared structure and a few explicit contradictions; it cannot prove
    that arbitrary prose has been interpreted correctly.
    """
    data = res.parsed if res and isinstance(res.parsed, dict) else {}
    raw = data.get("units")
    if not isinstance(raw, list) or not raw:
        return ["fresh compiler output must contain a nonempty units list (use an evaluative unit for an unresolved claim)"]
    problems = []
    by_code = {}
    for n, u in enumerate(raw, 1):
        if not isinstance(u, dict):
            problems.append(f"unit {n}: expected an object")
            continue
        code = u.get("code")
        label = str(code or n)
        if not isinstance(code, str) or not code.strip() or code in by_code:
            problems.append(f"unit {label}: code must be a nonempty unique string")
        else:
            by_code[code] = u
        if u.get("type") not in TYPES:
            problems.append(f"unit {label}: unrecognized unit type")
        if not isinstance(u.get("text"), str) or not u["text"].strip():
            problems.append(f"unit {label}: nonempty text is required")
        if u.get("type") != "REQUIRED_SUPPORT":
            continue
        for field in ("slot_id", "derivation_rationale"):
            if not isinstance(u.get(field), str) or not u[field].strip():
                problems.append(f"unit {label}: explicit nonempty {field} is required; do not infer grouping")
        if u.get("form") not in _FORMS:
            problems.append(f"unit {label}: explicit valid form is required")
        for field in ("required_for_coverage", "grouping_unresolved"):
            if type(u.get(field)) is not bool:
                problems.append(f"unit {label}: explicit Boolean {field} is required")
        if "explicit_endorsement_required" in u and type(u["explicit_endorsement_required"]) is not bool:
            problems.append(f"unit {label}: explicit_endorsement_required must be Boolean when supplied")
        if type(u.get("sentence_number")) is not int or u["sentence_number"] < 1:
            problems.append(f"unit {label}: positive integer sentence_number is required")
        if u.get("form") == "STATED_OUTRIGHT" and u.get("required_for_coverage") is not False \
                and u.get("explicit_endorsement_required") is not True:
            problems.append(f"unit {label}: direct restatement is optional unless explicit endorsement is required")
        if u.get("form") != "STATED_OUTRIGHT" and u.get("required_for_coverage") is False:
            problems.append(f"unit {label}: a necessary finding cannot be silently optional; classify nonrequirements explicitly")
        if _DISCLAIMER.search(str(u.get("text") or "")) or _DISCLAIMER.search(str(u.get("source_quote") or "")):
            problems.append(f"unit {label}: explicit hypothesis disclaimer cannot license REQUIRED_SUPPORT; classify it as a BOUNDARY or request review")
    readings = data.get("sentence_readings")
    if not isinstance(readings, list) or not readings:
        problems.append("fresh compiler output must include sentence_readings with connective provenance")
        readings = []
    represented = set()
    declared_or_slots = set()
    for n, row in enumerate(readings, 1):
        if not isinstance(row, dict):
            problems.append(f"sentence reading {n}: expected an object")
            continue
        number, reading, codes = row.get("sentence_number"), row.get("reading"), row.get("unit_codes")
        if type(number) is not int or number < 1 or reading not in _READINGS:
            problems.append(f"sentence reading {n}: valid sentence_number and reading are required")
        if not isinstance(codes, list) or any(not isinstance(c, str) or c not in by_code for c in codes):
            problems.append(f"sentence reading {n}: unit_codes must name returned units")
            continue
        if not isinstance(row.get("note"), str) or not row["note"].strip():
            problems.append(f"sentence reading {n}: connective rationale note is required")
        support = [by_code[c] for c in codes if by_code[c].get("type") == "REQUIRED_SUPPORT"]
        required = [u for u in support if _required_intent(u)]
        for u in support:
            represented.add(u.get("code"))
            if u.get("sentence_number") != number:
                problems.append(f"unit {u['code']}: sentence_number disagrees with sentence_readings")
        slots = [u.get("slot_id") if isinstance(u.get("slot_id"), str) else None for u in required]
        if reading == "ANY_OF" and (len(required) < 2 or len(set(slots)) != 1):
            problems.append(f"sentence reading {n}: ANY_OF leaves must share one explicit slot")
        elif reading == "ANY_OF":
            declared_or_slots.add(slots[0])
        if reading == "ALL_OF" and len(required) > 1 and len(set(slots)) < 2:
            problems.append(f"sentence reading {n}: ALL_OF must require distinct slots")
        if reading == "SINGLE" and len(required) > 1:
            problems.append(f"sentence reading {n}: SINGLE cannot declare multiple required leaves")
        if reading in ("DISCLAIMER", "VERDICT") and support:
            problems.append(f"sentence reading {n}: {reading} cannot contain required support leaves")
        if reading == "NOT_COMPILED":
            problems.append(f"sentence reading {n}: NOT_COMPILED requires review before matching")
    for code, u in by_code.items():
        if u.get("type") == "REQUIRED_SUPPORT" and code not in represented:
            problems.append(f"unit {code}: not represented in sentence_readings")
    grouped = {}
    for u in by_code.values():
        if _required_intent(u) and isinstance(u.get("slot_id"), str):
            grouped.setdefault(u["slot_id"], []).append(u)
    for slot, leaves in grouped.items():
        if len(leaves) > 1 and slot not in declared_or_slots:
            problems.append(f"slot {slot}: multiple required leaves need explicit ANY_OF provenance")
    if len(parsed) != len(raw):
        problems.append("some returned units could not be parsed; compilation requires review")
    return list(dict.fromkeys(problems))


def _parse_units(h: dict, res, anchor_text: str) -> list[dict]:
    data = res.parsed if res and isinstance(res.parsed, dict) else {}
    seen: set = set()
    out = []
    for i, u in enumerate(as_list(data.get("units") if data else [], "units"), 1):
        if not isinstance(u, dict) or not (u.get("text") or "").strip():
            continue
        typ = _norm_type(u.get("type", ""))
        code = re.sub(r"[^A-Za-z0-9]", "", str(u.get("code") or f"U{i}")) or f"U{i}"
        uid = f"{h['id']}-{code}"
        while uid in seen:
            uid += "x"
        seen.add(uid)
        quote = (u.get("source_quote") or "").strip()
        qc = find_quote(anchor_text, quote, 0.9) if quote else {"found": False, "method": "none"}
        rec = {
            "unit_id": uid, "hypothesis_id": h["id"], "axis_id": h["axis_id"], "type": typ,
            "text": u["text"].strip(), "serves": str(u.get("serves") or "").strip(),
            "source_quote": quote, "quote_check": qc,
            "evidence_terms": [t for t in (u.get("evidence_terms") or []) if isinstance(t, str)],
            "satisfied_by": u.get("satisfied_by", ""),
            "call_key": res.key if res else ""}
        if typ == "CONTEXTUAL_CONSTRAINT":
            rec["constraint_kind"] = constraint_kind({"type": typ, "constraint_kind": u.get("constraint_kind")})
        if typ == "REQUIRED_SUPPORT":
            form = str(u.get("form") or "SINGLE").upper().replace(" ", "_")
            rec.update({
                "slot_id": str(u.get("slot_id") or uid),
                "form": form if form in {"SINGLE", "COMPOUND", "STATED_OUTRIGHT", "ABSENCE"} else "SINGLE",
                "required_for_coverage": u.get("required_for_coverage", True) is not False,
                "explicit_endorsement_required": bool(u.get("explicit_endorsement_required")),
                "grouping_unresolved": bool(u.get("grouping_unresolved")),
                "sentence_number": u.get("sentence_number"),
                "derivation_rationale": str(u.get("derivation_rationale") or u.get("note") or ""),
            })
            flags = []
            if re.search(r"\b(?:rather than|instead of|not merely|not only|as opposed to)\b", rec["text"], re.I):
                flags.append("contrast_in_leaf")
            if rec["form"] == "COMPOUND":
                flags.append("compound_leaf")
            if rec["grouping_unresolved"]:
                flags.append("grouping_unresolved")
            rec["flags"] = flags
        out.append(rec)
    return out


def _compute_slot_metadata(units: list[dict]) -> None:
    """Compute the Boolean metadata consumed by matching from the effective leaves."""
    by_h: dict[str, list[dict]] = {}
    for u in units:
        if u.get("type") == "REQUIRED_SUPPORT":
            by_h.setdefault(u.get("hypothesis_id"), []).append(u)
    for mine in by_h.values():
        slots = slot_map(mine)
        for u in mine:
            u["slot_op"] = "ANY_OF" if len(slots.get(slot_of(u), [])) > 1 else "SINGLE"
        for u in mine:
            if required_for_coverage(u):
                u["slot_has_inactive_leaves"] = any(
                    x.get("type") == "REQUIRED_SUPPORT" and slot_of(x) == slot_of(u)
                    and x.get("required_for_coverage", True) and not x.get("active") for x in mine)


def _prepare_effective_units(parsed: list[dict], lint: bool) -> tuple[list[dict], int]:
    """Apply every meaning/eligibility normalization before conformance approval.

    The returned records are the representation matching and coverage will consume.  Review may
    add audit metadata later, but a PASS must never precede a later demotion, exclusion or grouping
    change.  Structural/conformance failures are applied by the caller only after review, because
    those failures are precisely what the review is deciding.
    """
    units = deepcopy(parsed)
    demoted = 0
    for u in units:
        typ, qc = u["type"], u["quote_check"]
        reason = ""
        if lint and typ == "REQUIRED_SUPPORT" and _unit_verdict_sized(u):
            u["derived_type"] = typ
            typ = u["type"] = "EVALUATIVE_JUDGMENT"
            reason = ("verdict-sized after one revision (\"" + _unit_verdict_sized(u) + "\"): recorded as an "
                      "evaluative judgment; no single finding could establish it")
            demoted += 1
        active = typ in MATCHABLE and bool(qc.get("found"))
        u["active"] = active
        u["inactive_reason"] = ("" if active else reason or (
            "evaluative judgment: reported, not matched" if typ == "EVALUATIVE_JUDGMENT"
            else "source_quote not found verbatim in the frozen hypothesis/header text (unanchored)"))
    _compute_slot_metadata(units)
    return units, demoted


def _effective_fingerprint(units: list[dict]) -> str:
    """Content identity of the approved semantic representation (audit call keys excluded)."""
    rows = [{k: deepcopy(v) for k, v in u.items() if k != "call_key"} for u in units]
    return sha256_text(canonical_json(rows))


def _problems(units: list[dict]) -> list[str]:
    """What a model-written unit list still gets wrong: verdict-sized required units and
    quotations that are not in the frozen text."""
    out = []
    for u in units:
        if u["type"] == "EVALUATIVE_JUDGMENT":
            continue
        v = _unit_verdict_sized(u) if u["type"] == "REQUIRED_SUPPORT" else ""
        if v:
            out.append(f"{u['unit_id'].split('-')[-1]} is verdict-sized (\"{v}\"): rewrite it as the finding-sized "
                       f"facts it rests on, or record it as EVALUATIVE_JUDGMENT.")
        if not u["quote_check"]["found"]:
            out.append(f"{u['unit_id'].split('-')[-1]}: source_quote is not an exact quotation of the hypothesis "
                       f"or header text; copy at least 6 consecutive words character for character.")
    if units and not any(u["type"] != "EVALUATIVE_JUDGMENT" for u in units):
        pass   # a purely evaluative hypothesis is allowed
    return out


def derive_units(ctx) -> dict:
    frame = ctx.frame
    header_text = read_text(ctx.p("frame", "header.md")) if ctx.p("frame", "header.md").exists() else ""
    defs = header_definitions(frame, header_text)
    hyps = all_hypotheses(frame)
    ucfg = ctx.cfg.get("units", {}) or {}
    # the lint and the revision round apply to units written by a model API only; the local engine's
    # clause-level units are verbatim anchors and are left exactly as they are, and a file-queue
    # operator is not sent a second request
    api = ctx.llm.is_api_role("unit_deriver")
    lint = bool(ucfg.get("finding_sized", True)) and api

    def request(h, note=""):
        rivals = [x for x in hyps if x["axis_id"] == h["axis_id"] and x["id"] != h["id"]]
        system, user, _ = ctx.prompts.render(
            "units_derive.md", AXIS_ID=h["axis_id"], AXIS_QUESTION=h.get("axis_question", ""),
            AXIS_BOUNDARY=h.get("axis_boundary", "") or "(none)", AXIS_SCOPE=h.get("axis_scope", "") or "(none)",
            RIVALS="; ".join(f"{r['id']}: {truncate_words(r.get('statement', ''), 40)}" for r in rivals) or "(none)",
            HID=h["id"], HYPOTHESIS_TEXT=hypothesis_text(h), HEADER_DEFINITIONS=defs, REVISION_NOTE=note)
        return LLMRequest(role="unit_deriver", system=system, user=user,
                          tag=f"units:{h['id']}" + (":rev" if note else ""), meta={"hypothesis": h})

    results = ctx.llm.call_many([request(h) for h in hyps])
    anchor_text = "\n".join(hypothesis_text(h) for h in hyps) + "\n" + header_text + "\n" + defs
    per_h = {h["id"]: _parse_units(h, res, anchor_text) for h, res in zip(hyps, results)}
    final_res = {h["id"]: res for h, res in zip(hyps, results)}
    initial_keys = {h["id"]: getattr(res, "key", "") for h, res in zip(hyps, results)}
    attempts = {h["id"]: [] for h in hyps}

    def problems(h, parsed, res):
        return ((_problems(parsed) if lint else []) + (_contract_problems(res, parsed) if api else []))

    revised = []
    if api:
        todo = [(h, problems(h, per_h[h["id"]], final_res[h["id"]])) for h in hyps]
        todo = [(h, pr) for h, pr in todo if pr or not per_h[h["id"]]]
        if todo:
            reqs = []
            for h, pr in todo:
                prev = [{"code": u["unit_id"].split("-")[-1], "type": u["type"], "text": u["text"]}
                        for u in per_h[h["id"]]]
                note = ("\nREVISION REQUESTED. Your previous unit list was:\n" + str(prev)[:6000]
                        + "\nProblems found mechanically:\n- " + "\n- ".join(pr or ["no usable units were returned"])
                        + "\nReturn the complete corrected unit list.\n")
                reqs.append(request(h, note))
            for (h, pr), res in zip(todo, ctx.llm.call_many(reqs)):
                second = _parse_units(h, res, anchor_text)
                second_problems = problems(h, second, res)
                attempts[h["id"]].append({"call_key": getattr(res, "key", ""), "problems": second_problems})
                if second and len(second_problems) <= len(pr):
                    per_h[h["id"]] = second
                    final_res[h["id"]] = res
                    revised.append(h["id"])
    contract_errors = {h["id"]: _contract_problems(final_res[h["id"]], per_h[h["id"]])
                       for h in hyps} if api else {}

    # Semantic normalization is part of the proposal, not a post-approval rewrite.  Prepare the
    # exact effective units before the first review and prepare every corrected proposal the same
    # way before its re-review.
    prepared: dict[str, list[dict]] = {}
    demoted_counts: dict[str, int] = {}
    for h in hyps:
        prepared[h["id"]], demoted_counts[h["id"]] = _prepare_effective_units(per_h[h["id"]], lint)
    demoted = sum(demoted_counts.values())

    def review_payload(h, effective):
        data = final_res[h["id"]].parsed if final_res[h["id"]] and isinstance(final_res[h["id"]].parsed, dict) else {}
        reviewer_units = deepcopy(effective)
        for u in reviewer_units:
            u["mandatory"] = required_for_coverage(u)
        return {"hypothesis_text": hypothesis_text(h),
                "effective_fingerprint": _effective_fingerprint(effective),
                "payload": {"compiler_output": data,
                            "effective_units": reviewer_units,
                            "computed_slots": {s: [u["unit_id"] for u in leaves]
                                               for s, leaves in slot_map(effective).items()},
                            "optional_leaves": [u["unit_id"] for u in effective
                                                if u.get("type") == "REQUIRED_SUPPORT"
                                                and not required_for_coverage(u)],
                            "contract_problems": contract_errors.get(h["id"], [])}}

    review_records = {h["id"]: {"status": "NOT_RUN", "reason": "deterministic/local compiler"} for h in hyps}
    conformance_errors = {}
    if api and not any(contract_errors.values()):
        payloads = {h["id"]: review_payload(h, prepared[h["id"]]) for h in hyps}
        reviewed_payloads = dict(payloads)
        initial_reviews = review_many(ctx, hyps, payloads, defs)
        final_reviews = dict(initial_reviews)
        correction_reviews = {}
        correction_problems = {}
        todo = [h for h in hyps if not initial_reviews[h["id"]]["passed"]]
        if todo:
            responses = ctx.llm.call_many([
                request(h, correction_note(initial_reviews[h["id"]], final_res[h["id"]].parsed)) for h in todo])
            corrected = []
            for h, res in zip(todo, responses):
                second = _parse_units(h, res, anchor_text)
                second_problems = problems(h, second, res)
                correction_problems[h["id"]] = second_problems
                attempts[h["id"]].append({"kind": "conformance_correction", "call_key": getattr(res, "key", ""),
                                          "problems": second_problems})
                if second and not second_problems:
                    effective, count = _prepare_effective_units(second, lint)
                    per_h[h["id"]] = second
                    prepared[h["id"]] = effective
                    demoted_counts[h["id"]] = count
                    final_res[h["id"]] = res
                    corrected.append(h)
                    if h["id"] not in revised:
                        revised.append(h["id"])
            demoted = sum(demoted_counts.values())
            if corrected:
                payloads = {h["id"]: review_payload(h, prepared[h["id"]]) for h in corrected}
                reviewed_payloads.update(payloads)
                correction_reviews = review_many(ctx, corrected, payloads, defs,
                                                 note="RE-REVIEW AFTER ONE BOUNDED CORRECTION.")
                final_reviews.update(correction_reviews)
        for h in hyps:
            hid = h["id"]
            final = final_reviews[hid]
            approved_fingerprint = reviewed_payloads[hid]["effective_fingerprint"]
            if final["passed"] and _effective_fingerprint(prepared[hid]) != approved_fingerprint:
                final["passed"] = False
                final["problems"].append("effective requirements changed after conformance approval")
                conformance_errors[hid] = ["compiler conformance review failed: effective requirements changed after approval"]
            review_records[hid] = {
                "status": "PASS" if final["passed"] else "REVIEW_REQUIRED",
                "effective_fingerprint": approved_fingerprint,
                "initial": initial_reviews[hid],
                "correction": {"attempted": hid in correction_problems,
                               "compiler_problems": correction_problems.get(hid, []),
                               "review": correction_reviews.get(hid)},
                "final": final,
            }
            if not final["passed"] and hid not in conformance_errors:
                detail = list(final.get("problems") or [])
                if final.get("reasoning"):
                    detail.append(f"reviewer {final.get('verdict', 'INVALID')}: {final['reasoning']}")
                detail.extend(f"{i.get('property', 'issue')}: {i.get('problem', 'review failed')}"
                              for i in final.get("issues", []))
                if not detail:
                    detail.append(f"reviewer verdict {final.get('verdict', 'INVALID')}")
                conformance_errors[hid] = ["compiler conformance review failed: " + "; ".join(detail)]
    elif api:
        for h in hyps:
            review_records[h["id"]] = {"status": "NOT_RUN", "reason": "structural compiler contract failed",
                                       "problems": contract_errors.get(h["id"], [])}
    units = []
    for h in hyps:
        hid = h["id"]
        errors = contract_errors.get(hid, []) + conformance_errors.get(hid, [])
        effective = deepcopy(prepared[hid])
        if errors:
            for u in effective:
                u["compilation_issues"] = errors
                if u.get("type") == "REQUIRED_SUPPORT":
                    u["grouping_unresolved"] = True
                u["active"] = False
                u["inactive_reason"] = "compiler output requires review: " + "; ".join(errors)
            _compute_slot_metadata(effective)
        # With no errors, ``effective`` is exactly the representation that received PASS.  Only
        # audit records are added below; meaning, obligation, eligibility and grouping are frozen.
        units.extend(effective)
    compilations = {}
    for h in hyps:
        res = final_res[h["id"]]
        data = res.parsed if res and isinstance(res.parsed, dict) else {}
        mine = [u for u in units if u["hypothesis_id"] == h["id"] and u["type"] == "REQUIRED_SUPPORT"]
        compilations[h["id"]] = {
            "slots": {s: [u["unit_id"] for u in leaves] for s, leaves in slot_map(mine).items()},
            "optional_leaves": [u["unit_id"] for u in mine if not required_for_coverage(u)],
            "sentence_readings": data.get("sentence_readings") or [],
            "notes": data.get("notes") or "",
            "call_key": getattr(res, "key", ""), "initial_call_key": initial_keys[h["id"]],
            "revision_attempts": attempts[h["id"]],
            "problems": contract_errors.get(h["id"], []) + conformance_errors.get(h["id"], []),
            "conformance_review": review_records[h["id"]],
        }
    ctx.save("frame", "coverage-units.json", units, "coverage-units")
    ctx.save("matching", "01_hypothesis-units/units.json", units, "coverage-units")
    ctx.save("matching", "01_hypothesis-units/compilation.json", compilations, "requirement-compilation")
    unresolved = {hid: contract_errors.get(hid, []) + conformance_errors.get(hid, [])
                  for hid in {**contract_errors, **conformance_errors}
                  if contract_errors.get(hid) or conformance_errors.get(hid)}
    if unresolved:
        detail = "; ".join(f"{hid}: " + "; ".join(errors) for hid, errors in unresolved.items())
        raise RuntimeError("requirement compilation requires review after bounded correction: " + detail)
    by_h = {}
    for u in units:
        by_h.setdefault(u["hypothesis_id"], {}).setdefault(u["type"], 0)
        by_h[u["hypothesis_id"]][u["type"]] += 1
    no_required = [h["id"] for h in hyps
                   if not any(u["active"] and u["type"] == "REQUIRED_SUPPORT"
                              for u in units if u["hypothesis_id"] == h["id"])]
    return {"units": len(units), "active": sum(1 for u in units if u["active"]),
            "unanchored": sum(1 for u in units if u["type"] != "EVALUATIVE_JUDGMENT" and not u["active"]),
            "revised_hypotheses": revised, "verdict_sized_demoted": demoted,
            "conformance_review": {"passed": sum(1 for r in review_records.values() if r.get("status") == "PASS"),
                                   "review_required": sum(1 for r in review_records.values() if r.get("status") == "REVIEW_REQUIRED"),
                                   "not_run": sum(1 for r in review_records.values() if r.get("status") == "NOT_RUN")},
            "hypotheses_without_required_units": no_required,
            "by_hypothesis": by_h}
