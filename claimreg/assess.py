"""Final assessment: ACH_Eval (verbatim) applied once to the validated witness registry.

This answers a different question from crux identification (spec 33: never
claim one validates the other).  Allocations are uncalibrated working
judgments about what the record warrants, not probabilities.

The assessment spec is written for ONE enabled axis per pass ("use one axis unless a second
distinct question warrants another").  Frames created by the v2 generator can carry more than
two axes, and a single multi-axis call silently wrote allocations for only the first two axes
(the 2026-11-11 LEVO run: A3 and A4 each summed to 0).  So each axis is assessed in its own
pass — the axis's own question and hypotheses, with the coverage summary filtered to that
axis — and the per-axis vectors are merged into one record.
"""

from __future__ import annotations

import re
from dataclasses import replace

from .header import hypothesis_text
from .llm.base import LLMRequest
from .llm.jsonparse import JSONExtractError, extract_json
from .util import atomic_write_text, utcnow


def coverage_summary_text(ctx, axis_id: str | None = None) -> str:
    cov = (ctx.load("coverage", "coverage.json", default={}) or {}).get("hypotheses", {})
    if axis_id:
        cov = {hid: c for hid, c in cov.items() if str(hid).startswith(str(axis_id) + "-")}
    crux = ctx.load("crux", "05_candidates/crux-candidates.json", default={}) or {}
    units = {u["unit_id"]: u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])}
    lines = []
    for hid, c in cov.items():
        lines.append(f"{hid}: {c['status']}; required units covered {c.get('units_covered', 0)}/"
                     f"{len(c.get('required_units', []))}; deletion-minimal sets {len(c.get('sets', []))} "
                     f"({c.get('search_status')})")
        for u in c.get("uncovered_units", []):
            lines.append(f"   uncovered: {u} - {units.get(u, {}).get('text', '')}")
        # contrary findings from another scope that a set assumes do not transfer: stated to the
        # assessor in the same way as the transfers a crux candidate depends on (lines added only
        # when there are any, so a run without them sends the same text as before)
        for a in ((c.get("sets") or [{}])[0].get("contrary_assumed_not_to_transfer") or [])[:4]:
            lines.append(f"   example set assumes the contrary finding of {a['witness_id']} against "
                         f"{a['constraint_id']} does not transfer: {a['transfer']}")
        for a in (c.get("transfer_conflicts") or [])[:4]:
            lines.append(f"   transfer conflict: {a['witness_id']} could cover {a['unit_id']} only under a transfer "
                         "of scope, while its contrary finding against "
                         + ", ".join(x["constraint_id"] for x in a["contrary"]) + " depends on one too ("
                         + ("offered, for a reader to judge" if a.get("option_offered") else "not offered") + ")")
    if not axis_id:
        for cand in crux.get("candidates", []):
            lines.append(f"CRUX CANDIDATE {cand['witness_id']} (home {cand['home']}) defeats "
                         f"{', '.join(cand['defeats'])}"
                         + ("".join(f" [vs {r}: only if {a['assumption']}]"
                                    for r, asm in (cand.get("assumptions") or {}).items() for a in asm[:2])))
    for d in (crux.get("diagnostic_witnesses", []) or [])[:20]:
        if axis_id and not str(d.get("home", "")).startswith(str(axis_id) + "-"):
            continue
        lines.append(f"diagnostic (home incomplete) {d['witness_id']} home {d['home']} fails T1+T2 vs "
                     f"{d['rival']}")
    return "\n".join(lines) or "(no coverage records)"


def _axis_context(axis: dict) -> str:
    """The frozen axis definition plus its hypotheses, as the assessment prompt expects it."""
    head = f"AXIS {axis['axis_id']} ({axis.get('approval', 'UNKNOWN')}): {axis.get('question', '')}"
    if axis.get("boundary"):
        head += f"\nGoverning boundary: {axis['boundary']}"
    if axis.get("scope"):
        head += f"\nScope: {axis['scope']}"
    body = "\n\n".join(hypothesis_text(h) for h in axis.get("hypotheses", []))
    return head + ("\n\n" + body if body else "")


def check_vector(vec, ids: list[str], gauge: int, label: str) -> tuple[dict, list[str]]:
    """An allocation is usable when it names exactly this axis's hypotheses, gives each a whole
    number from 0 to the gauge, and sums to the gauge.  Returns (vector, problems); the vector is
    empty when any problem was found, so a broken allocation is never carried into a report."""
    if not isinstance(vec, dict) or not vec:
        return {}, [f"{label}: no allocation for this axis"]
    problems = []
    unknown = sorted(k for k in vec if k not in ids)
    if unknown:
        problems.append(f"{label}: units given to {', '.join(map(str, unknown))}, which this axis does not have")
    missing = [i for i in ids if i not in vec]
    if missing:
        problems.append(f"{label}: no units stated for {', '.join(missing)}")
    out = {}
    for i in ids:
        if i not in vec:
            continue
        v = vec[i]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
            problems.append(f"{label}: {i} is not a whole number ({v!r})")
            continue
        if not 0 <= int(v) <= gauge:
            problems.append(f"{label}: {i} has {int(v)} units; each hypothesis takes 0 to {gauge}")
        out[i] = int(v)
    if not problems and sum(out.values()) != gauge:
        problems.append(f"{label}: units sum to {sum(out.values())}, not {gauge}")
    return ({} if problems else out), problems


def _parse_assessment(res, gauge: int, axis_id: str, ids: list[str] | None = None) -> tuple[dict, list[str]]:
    """The fenced JSON block from one axis's assessment, plus any problems with its vector."""
    data: dict = {}
    for block in reversed(re.findall(r"```json\s*\n(.*?)\n?```", res.text or "", re.S)):
        try:
            candidate = extract_json(block)
            if isinstance(candidate, dict) and "allocations" in candidate:
                data = candidate
                break
        except JSONExtractError:
            continue
    if not data:
        return {}, [f"{axis_id}: no allocation JSON block in the assessment"]
    vec = (data.get("allocations") or {}).get(axis_id) or {}
    if ids is None:                       # no frame to check against: range and sum only
        ids = list(vec) if isinstance(vec, dict) else []
    good, problems = check_vector(vec, ids, gauge, axis_id)
    if problems:
        data = {**data, "rejected_allocations": {axis_id: vec},
                "allocations": {k: v for k, v in (data.get("allocations") or {}).items() if k != axis_id}}
    return data, problems


def _second_reading(ctx, requests, axis_order, ids_of, gauge, first: dict, problems: list) -> dict:
    """Ask a second model the identical questions.  Returns {} when no second reader is set up."""
    mode = str((ctx.cfg.get("assess") or {}).get("second_reader", "auto")).lower()
    if mode == "off" or not requests:
        return {}
    try:
        a, b = ctx.llm.provider_for("assessor"), ctx.llm.provider_for("assessor_b")
    except Exception as e:  # noqa: BLE001
        if mode == "on":
            problems.append(f"second reader: {e}")
        return {}
    if mode != "on" and (a.name, a.model) == (b.name, b.model):
        # the same model twice is a repeat, not a second reader; say so instead of saying nothing
        return {"skipped": f"`roles.assessor_b` is the same model as the first reader ({a.name}/{a.model}), so "
                           "there was one reader. Route it to a different model for a second reading."}
    reqs = [LLMRequest(role="assessor_b", system=r.system, user=r.user, expect_json=False,
                       tag=r.tag.replace("final-assessment-", "final-assessment-second-reader-"),
                       salt="second-reader", max_output_tokens=r.max_output_tokens, meta=r.meta) for r in requests]
    out = {"model": f"{b.name}/{b.model}", "allocations": {}, "problems": [], "difference_from_first": {}}
    for ax_id, res in zip(axis_order, ctx.llm.call_many(reqs)):
        if res is None or str(getattr(res, "parse_error", "") or "").startswith("provider error"):
            out["problems"].append(f"{ax_id}: no second reading ({getattr(res, 'parse_error', 'no response')})")
            continue
        data, probs = _parse_assessment(res, gauge, ax_id, ids_of[ax_id])
        out["problems"] += probs
        vec = ((data or {}).get("allocations") or {}).get(ax_id)
        if vec:
            out["allocations"][ax_id] = vec
            if first.get(ax_id):
                out["difference_from_first"][ax_id] = max(abs(vec[h] - first[ax_id].get(h, 0)) for h in vec)
    return out


def assess_stage(ctx) -> dict:
    if not ctx.cfg.get("assess", {}).get("enabled", True):
        out = {"skipped": True, "reason": "disabled by run configuration", "time": utcnow()}
        ctx.save("reports", "assessment.json", out, "final-assessment-skipped")
        return out
    frame = ctx.frame
    gauge = int(frame.get("gauge") or ctx.cfg["quest"].get("gauge", 64))
    # Large registries (300+ witnesses) make the Markdown artifact run past the provider's output
    # cap before the contract block at the end. Ask for the block first and allow more room.
    max_out = int((ctx.cfg.get("assess") or {}).get("max_output_tokens") or 48000)
    ws = ctx.load("witnesses", "05_released/witnesses.json", default=[]) or []
    reg = "\n".join(f"{w['witness_id']} | {w['vfrd_id']} | {w['qid']} | {w['source_file']} | {w['text']}" for w in ws)
    axes = frame["axes"]
    acfg = ctx.cfg.get("assess") or {}
    study_of: dict = {}
    if acfg.get("study_identity", True) and ws:
        try:
            from . import studies
            study_of = studies.witness_studies(ctx)
        except Exception as e:  # noqa: BLE001 - assess without it rather than not at all
            ctx.log(f"   assess: study identity not available ({type(e).__name__}: {e})")
    merged = {key: {} for key in ("allocations", "basis_confidence", "drivers", "strongest_objection",
                                  "reversal_finding")}
    problems: list[str] = []
    fragments: list[str] = []
    call_keys: dict[str, str] = {}
    models: dict[str, str] = {}
    requests: list[LLMRequest] = []
    axis_order: list[str] = []
    ids_of = {a["axis_id"]: [h["id"] for h in a.get("hypotheses", [])] for a in axes}
    rejected: dict = {}
    for axis in axes:
        ax_id = axis["axis_id"]
        system, user, _ = ctx.prompts.render(
            "assess.md", GAUGE=gauge, GOAL=axis.get("question", frame.get("title", "")),
            AXIS2="disabled (this pass assesses exactly one axis)",
            INVESTIGATION_ID=f"{ctx.run_id}:{ax_id}",
            HYPOTHESES=_axis_context(axis),
            WITNESSES=reg or "(no released witnesses)",
            COVERAGE_SUMMARY=coverage_summary_text(ctx, ax_id))
        user = (user + "\n\nORDER OVERRIDE (must follow): put the required fenced JSON contract block "
                "FIRST in your response, before the Markdown artifact. The witness registry is long and "
                "the artifact may be cut off; the allocation block must not be lost. One fenced ```json "
                "block, allocations for this axis only, integer units summing to the gauge.")
        if study_of:
            from . import studies
            user += "\n\n" + studies.STUDY_NOTE + "\n\nSTUDIES (study: witness ids):\n" + studies.studies_block(study_of)
        requests.append(LLMRequest(role="assessor", system=system, user=user, expect_json=False,
                                   tag=f"final-assessment-{ax_id}", max_output_tokens=max_out,
                                   meta={"frame": frame, "gauge": gauge, "axis": ax_id}))
        axis_order.append(ax_id)

    def answers(reqs, *, fresh=False):
        return ctx.llm.call_many(reqs, use_cache=not fresh) if reqs else []

    # The axes are independent, so ask for all of them at once instead of one slow call after another.
    responses = answers(requests)
    invalid = {}
    for ax_id, res in zip(axis_order, responses):
        if res is None:
            invalid[ax_id] = [f"{ax_id}: no assessment response"]
            continue
        if str(getattr(res, "parse_error", "") or "").startswith("provider error"):
            invalid[ax_id] = [f"{ax_id}: {res.parse_error}"]
            continue
        _, axis_problems = _parse_assessment(res, gauge, ax_id, ids_of[ax_id])
        if axis_problems:
            invalid[ax_id] = axis_problems
    # One bounded, fresh recovery round.  A separate salt leaves the old global cache intact and
    # prevents an invalid recovery answer from being reused on a resume.
    recovery = [replace(requests[i], user=requests[i].user + "\n\nThe previous assessment was malformed: "
                        + "; ".join(invalid[ax_id])
                        + "\nReply again with the complete required fenced JSON contract first.",
                        tag=requests[i].tag + ":recovery", salt="assessment-recovery")
                for i, ax_id in enumerate(axis_order) if ax_id in invalid]
    recovered = answers(recovery, fresh=True)
    recovered_by_axis = {req.meta["axis"]: res for req, res in zip(recovery, recovered)}
    for ax_id in list(invalid):
        res = recovered_by_axis.get(ax_id)
        data, axis_problems = (_parse_assessment(res, gauge, ax_id, ids_of[ax_id])
                               if res is not None else ({}, invalid[ax_id]))
        if axis_problems:
            problems.extend(axis_problems)
            rejected.update((data or {}).get("rejected_allocations") or {})
        else:
            del invalid[ax_id]
            responses[axis_order.index(ax_id)] = res
    for ax_id, res in zip(axis_order, responses):
        if ax_id in invalid:
            continue
        if res is None or str(getattr(res, "parse_error", "") or "").startswith("provider error"):
            continue
        fragments.append(f"<!-- axis {ax_id} -->\n{res.text}")
        call_keys[ax_id], models[ax_id] = res.key, res.model
        data, axis_problems = _parse_assessment(res, gauge, ax_id, ids_of[ax_id])
        if axis_problems:
            problems.extend(axis_problems)
        if (data or {}).get("rejected_allocations"):
            rejected.update(data["rejected_allocations"])
        for key in merged:
            value = (data or {}).get(key) or {}
            if isinstance(value, dict) and value.get(ax_id) not in (None, ""):
                merged[key][ax_id] = value[ax_id]
    # the same assessment read by a second model: two models have been measured about ten units
    # apart on the same evidence, so one reading alone hides the largest known source of variation
    second = _second_reading(ctx, requests, axis_order, ids_of, gauge, merged["allocations"], problems)
    audit = {}
    if study_of:
        from . import studies
        audit = {ax: studies.driver_audit(merged["drivers"].get(ax), study_of) for ax in merged["drivers"]}
    atomic_write_text(ctx.p("reports", "assessment-fragment.md"),
                      "\n\n".join(fragments) or "(no assessment fragment was produced)")
    out = {"gauge": gauge, **merged, "problems": problems,
           **({"rejected_allocations": rejected} if rejected else {}), "call_keys": call_keys, "models": models,
           **({"second_reading": second} if second.get("allocations") is not None else {}),
           **({"second_reader_note": second["skipped"]} if second.get("skipped") else {}),
           **({"study_identity": {"given_to_assessor": True, "driver_audit": audit}} if study_of else {}),
           "time": utcnow(),
           "caveat": "Uncalibrated working judgments about what this run's validated record warrants; "
                     "not probabilities of truth and not validated by the crux result."}
    ctx.save("reports", "assessment.json", out, "final-assessment")
    if invalid:
        detail = "; ".join(f"{ax}: {'; '.join(probs)}" for ax, probs in invalid.items())
        raise RuntimeError(f"assessment stage failed: no valid assessment after one fresh recovery attempt: {detail}")
    return {"allocations": merged["allocations"], "problems": problems}
