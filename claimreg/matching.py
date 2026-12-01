"""Phase V - semantic matching (spec 28, 28.1, 28.2).

* Two structurally different review passes (A: unit-centric; B: element-wise,
  reversed witness order) judge every shortlisted witness-unit pair.  They run
  in separate contexts and never see each other's output.
* Agreement -> approved relation (basis AGREED).
* Disagreement -> ``matching.dispute_policy``:
    - "adjudicate": a third, separate context decides or abstains
      (basis MODEL_ADJUDICATED - reported as such, never as agreement);
    - "abstain": the pair is ABSTAIN (basis DISPUTED), the spec's default when
      no human reviewer is available.
* Pairs outside the shortlist are NOT_ASSESSED (treated as no relation for
  coverage, and counted and disclosed in the report).  Crux identification
  later runs "completion matching" so that every witness it relies on has been
  judged against every rival unit (no prefilter there).
* Matcher qualification runs the production prompts on adversarial fixtures
  and reports results pattern by pattern.
"""

from __future__ import annotations

import random
import re

from .llm.base import LLMRequest
from .llm.jsonparse import as_list
from .util import chunked, digest, read_json, tokens, truncate_words, utcnow

RELATIONS = ("EQUIVALENT", "WITNESS_ENTAILS_UNIT", "UNIT_ENTAILS_WITNESS", "PARTIALLY_COVERS",
             "CONTRADICTS", "NO_SEMANTIC_RELATION", "ABSTAIN")
COMPLETE = ("EQUIVALENT", "WITNESS_ENTAILS_UNIT")
PARTIAL = ("UNIT_ENTAILS_WITNESS", "PARTIALLY_COVERS")

FIXTURES = [
    # (id, pattern, unit, witness, accepted relations)
    ("FX-01", "actor_object_reversal", "Drug A reduced fibrosis in obstructed rat bladders.",
     "Fibrosis in obstructed rat bladders reduced drug A exposure.",
     {"NO_SEMANTIC_RELATION", "CONTRADICTS", "ABSTAIN"}),
    ("FX-02", "actor_object_reversal", "Tamsulosin improved maximum flow rate in men with BPH.",
     "Improvements in maximum flow rate in men with BPH increased tamsulosin absorption.",
     {"NO_SEMANTIC_RELATION", "CONTRADICTS", "ABSTAIN"}),
    ("FX-03", "active_passive_actor_kept", "Shirazi measured detrusor tension after four weeks.",
     "Detrusor tension was measured by Shirazi after four weeks.", {"EQUIVALENT"}),
    ("FX-04", "active_passive_actor_kept", "The trial randomized sixty men to two treatment arms.",
     "Sixty men were randomized to two treatment arms by the trial investigators.",
     {"EQUIVALENT", "WITNESS_ENTAILS_UNIT"}),
    ("FX-05", "affirmation_vs_denial", "Drug A increased evoked detrusor tension compared with control.",
     "Drug A produced no significant increase in evoked detrusor tension compared with control.",
     {"CONTRADICTS"}),
    ("FX-06", "affirmation_vs_denial", "Carbachol-induced tension did not differ between the groups.",
     "Carbachol-induced tension differed significantly between the groups.", {"CONTRADICTS"}),
    ("FX-07", "possibility_vs_necessity", "Drug A must improve voiding in this cohort.",
     "The authors suggest that drug A may improve voiding in this cohort.",
     {"UNIT_ENTAILS_WITNESS", "PARTIALLY_COVERS"}),
    ("FX-08", "possibility_vs_necessity",
     "Drug A can reach human bladder tissue at clinically attainable oral doses.",
     "After standard clinical oral doses, drug A was measured in human bladder tissue samples.",
     {"WITNESS_ENTAILS_UNIT", "EQUIVALENT"}),
    ("FX-09", "report_vs_assertion", "Drug A reduces fibrosis in obstructed bladders.",
     "A narrative review reports, without new data, that drug A reduces fibrosis in obstructed bladders.",
     {"PARTIALLY_COVERS", "UNIT_ENTAILS_WITNESS"}),
    ("FX-10", "report_vs_assertion",
     "Chung's review reports that drug A reduces fibrosis in obstructed bladders.",
     "According to Chung's review, drug A reduces fibrosis in obstructed bladders.", {"EQUIVALENT"}),
    ("FX-11", "condition_vs_unconditional", "Drug A reaches the detrusor and contractility improves.",
     "If drug A reaches the detrusor, contractility may improve.",
     {"PARTIALLY_COVERS", "UNIT_ENTAILS_WITNESS"}),
    ("FX-12", "condition_vs_unconditional", "In obstructed rats, drug A increased evoked tension.",
     "Drug A increased evoked tension in obstructed rats.", {"EQUIVALENT"}),
    ("FX-13", "high_overlap_changed_roles",
     "Drug A plus tamsulosin increased flow more than tamsulosin alone in men with BPH.",
     "Tamsulosin plus placebo increased flow more than drug A alone in men with BPH.",
     {"NO_SEMANTIC_RELATION", "ABSTAIN", "PARTIALLY_COVERS"}),
    ("FX-14", "high_overlap_changed_roles", "Drug A 400 mg three times daily increased maximum flow rate.",
     "Drug A 400 mg once daily increased maximum flow rate.", {"PARTIALLY_COVERS", "NO_SEMANTIC_RELATION",
                                                               "ABSTAIN"}),
    ("FX-15", "must_keep_reordered", "Paruresis is characterized by difficulty urinating when others are present.",
     "Difficulty urinating when others are present characterizes paruresis.", {"EQUIVALENT"}),
    ("FX-16", "must_keep_specific_entails_general", "Drug A improved detrusor contractility in obstructed rats.",
     "After four weeks of oral dosing, drug A improved detrusor contractility in obstructed rats (12 per group).",
     {"WITNESS_ENTAILS_UNIT", "EQUIVALENT"}),
    ("FX-17", "unrelated", "Drug A reduced collagen deposition in obstructed rat bladders.",
     "Beta-blockers reduce mortality after myocardial infarction.", {"NO_SEMANTIC_RELATION"}),
    ("FX-18", "unrelated", "Adherence was assessed by returned diaries.",
     "Peak plasma concentration occurred at two hours.", {"NO_SEMANTIC_RELATION"}),
    ("FX-19", "scope_transfer", "Drug A improves voiding function in men with BPH.",
     "Drug A improved detrusor contractility in obstructed rats.", {"PARTIALLY_COVERS", "NO_SEMANTIC_RELATION"}),
    ("FX-20", "scope_transfer_null_is_not_contradiction", "Drug A improves bladder perfusion in humans.",
     "In healthy dogs, drug A did not change renal blood flow.", {"NO_SEMANTIC_RELATION", "PARTIALLY_COVERS",
                                                                  "ABSTAIN"}),
    ("FX-21", "quantity_conflict", "Mean maximum flow rate rose by 4.5 mL/s in the drug A arm of the trial.",
     "Mean maximum flow rate rose by 1.2 mL/s in the drug A arm of the trial.", {"CONTRADICTS"}),
    ("FX-22", "instance_establishes_capability",
     "At least one study reports drug A reducing serum TNF-alpha in human subjects.",
     "In 20 patients, oral drug A 400 mg three times daily reduced serum TNF-alpha by 30% after four weeks.",
     {"WITNESS_ENTAILS_UNIT", "EQUIVALENT"}),
    ("FX-23", "contradiction_needs_same_scope", "Drug A does not improve voiding function in men with BPH.",
     "Drug A improved voiding function in obstructed rats.",
     {"CONTRADICTS", "PARTIALLY_COVERS", "NO_SEMANTIC_RELATION", "ABSTAIN"}),
    ("FX-24", "contradiction_needs_same_scope", "Drug A does not improve voiding function in men with BPH.",
     "In men with BPH, drug A improved voiding function compared with placebo.", {"CONTRADICTS"}),
]

# What a CONTRADICTS answer must say about scope for a fixture to pass: "SCOPE" = the contradiction
# holds only if the finding transfers to the unit's scope, and the pass must say so; "" = the texts
# share a scope, and the pass must not call the contradiction conditional.  Project fixtures set the
# same thing with a "contradiction_gap" key.
FIXTURE_CONTRADICTION_GAP = {"FX-23": "SCOPE", "FX-24": ""}


def norm_rel(r: str) -> str:
    """Map an answer to one relation label.  Only an exact label, or a label followed by a
    qualifier ("EQUIVALENT (strong)"), counts; anything else ("not equivalent", "does not
    contradict", free prose) is ABSTAIN rather than a guess."""
    r = (r or "").upper().strip().strip("`'\".,;:*").replace("-", "_")
    r = re.sub(r"\s+", "_", r)
    if r in RELATIONS:
        return r
    for k in sorted(RELATIONS, key=len, reverse=True):
        if r.startswith(k) and (len(r) == len(k) or not r[len(k)].isalnum()):
            return k
    return "ABSTAIN"


GAP_TYPES = ("SCOPE", "ELEMENT", "STRENGTH", "OTHER")


def norm_gap(g) -> str:
    g = re.sub(r"[^A-Z]", "", str(g or "").upper())
    for k in GAP_TYPES:
        if g.startswith(k):
            return k
    return ""


# --------------------------------------------------------------------------- #
# texts used for matching (transcoded when the language layer produced PASS)
# --------------------------------------------------------------------------- #

def matching_texts(ctx) -> tuple[dict, dict, dict]:
    witnesses = ctx.load("witnesses", "05_released/witnesses.json", default=[]) or []
    from .frd import witness_quote_quarantine
    quarantined = witness_quote_quarantine(ctx, witnesses)
    witnesses = [w for w in witnesses if w["witness_id"] not in quarantined]
    units = ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or []
    tc = ctx.load("transcoding", "transcoded.json", default={}) or {}
    titems = {it["item_id"]: it for it in tc.get("items", [])}
    wtext, utext = {}, {}
    # only a PASS transcoding replaces the raw text; IDENTITY (language layer off) and
    # REVIEW use the current raw text, so a hand-edited unit is matched as edited
    for w in witnesses:
        it = titems.get(w["witness_id"])
        wtext[w["witness_id"]] = it["transcoded"] if it and it.get("status") == "PASS" else w["text"]
    for u in units:
        it = titems.get(u["unit_id"])
        utext[u["unit_id"]] = it["transcoded"] if it and it.get("status") == "PASS" else u["text"]
    meta = {"mode": tc.get("mode", "off"), "witness_items": len(wtext), "unit_items": len(utext),
            "quarantined_witnesses": quarantined,
            "excluded_review": [k for k, it in titems.items() if it.get("status") == "REVIEW"]}
    return wtext, utext, meta


def eligible_witnesses(ctx) -> list[dict]:
    ws = ctx.load("witnesses", "05_released/witnesses.json", default=[]) or []
    tc = ctx.load("transcoding", "transcoded.json", default={}) or {}
    review = {it["item_id"] for it in tc.get("items", []) if it.get("status") == "REVIEW"}
    from .frd import witness_quote_quarantine
    quarantine = witness_quote_quarantine(ctx, ws)
    return [w for w in ws if w["witness_id"] not in review and w["witness_id"] not in quarantine]


def expand_synonyms(toks: set, groups: list) -> set:
    """Add every member of a synonym group (``matching.synonyms``) that shares a token with ``toks``."""
    out = set(toks)
    for g in groups or []:
        gs = {t for x in g for t in tokens(str(x))}
        if gs & out:
            out |= gs
    return out


def shortlist(unit: dict, utext: str, wtexts: dict, k: int, synonyms: list | None = None) -> list[str]:
    q = set(tokens(" ".join([utext, unit.get("satisfied_by", ""), " ".join(unit.get("evidence_terms", []))])))
    q = expand_synonyms(q, synonyms)
    scored = []
    for wid, t in wtexts.items():
        tt = set(tokens(t))
        s = len(q & tt) / (1 + len(tt) ** 0.5)
        scored.append((s, wid))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [wid for _, wid in scored[:k]]


def route_pairs(ctx, units: dict, utexts: dict, wtexts: dict) -> tuple[dict, dict]:
    """Ask the routing role which units each witness could bear on.  Returns ({unit_id: {witness ids}},
    info).  Routing never decides a relation: it only chooses which pairs the two matching passes
    judge.  A batch the model does not answer simply contributes no routes."""
    mcfg = ctx.cfg["matching"]
    bs = int(mcfg.get("route_batch", 12))
    max_units = int(mcfg.get("route_max_units", 8))
    order = sorted(units)
    ulist = "\n".join(f"[{uid}] ({units[uid]['type']}) {truncate_words(utexts[uid], 70)}" for uid in order)
    reqs, idx = [], []
    for bno, batch in enumerate(chunked(sorted(wtexts), bs)):
        system, user, _ = ctx.prompts.render("match_route.md", UNITS=ulist, WITNESSES=_wlist(batch, wtexts),
                                             MAX_UNITS=max_units)
        reqs.append(LLMRequest(role="match_router", system=system, user=user, tag=f"route:{bno}",
                               meta={"witnesses": batch, "units": order}))
        idx.append(batch)
    results = ctx.llm.call_many(reqs) if reqs else []
    routed: dict = {}
    answered = pairs = 0
    for batch, res in zip(idx, results):
        data = res.parsed if res and isinstance(res.parsed, dict) else {}
        rows = as_list(data.get("routes") if data else (res.parsed if res else []), "routes")
        if rows:
            answered += 1
        for r in rows:
            if not isinstance(r, dict) or r.get("witness_id") not in batch:
                continue
            for uid in (r.get("unit_ids") or [])[:max_units]:
                if uid in units:
                    routed.setdefault(uid, set()).add(r["witness_id"])
                    pairs += 1
    return routed, {"mode": "model routing + lexical shortlist", "batches": len(reqs),
                    "answered_batches": answered, "routed_pairs": pairs}


def _wlist(wids: list[str], wtexts: dict) -> str:
    return "\n".join(f"[{wid}] {wtexts[wid]}" for wid in wids)


def _hyp_brief(frame: dict, hid: str) -> str:
    for ax in frame["axes"]:
        for h in ax["hypotheses"]:
            if h["id"] == hid:
                return truncate_words(h.get("statement", ""), 70) + (
                    f" [Scope: {truncate_words(ax.get('scope', ''), 40)}]" if ax.get("scope") else "")
    return ""


def _semantic_fingerprint(ctx, unit: dict, utext: str, wid: str, wtext: str, pas: str) -> str:
    """Batch-independent identity of everything that gives a pair judgment meaning."""
    role = "matcher_a" if pas == "a" else "matcher_b"
    brief = _hyp_brief(ctx.frame, unit["hypothesis_id"])
    tmpl = "match_a.md" if pas == "a" else "match_b.md"
    system, user, _ = ctx.prompts.render(
        tmpl, UNIT_ID=unit["unit_id"], UNIT_TYPE=unit["type"], HID=unit["hypothesis_id"],
        UNIT_TEXT=utext, SATISFIED_BY=unit.get("satisfied_by", "") or "(not stated)",
        HYP_BRIEF=brief, WITNESSES=_wlist([wid], {wid: wtext}))
    provider_for = getattr(ctx.llm, "provider_for", None)
    provider = provider_for(role) if provider_for else None
    provider_cfg = getattr(provider, "cfg", {}) or {}
    generation_identity = getattr(provider, "cache_identity", None)
    effective = (generation_identity(LLMRequest(role=role, system=system, user=user, salt=f"pass-{pas}"))
                 if callable(generation_identity) else getattr(provider, "identity", type(ctx.llm).__name__))
    settings = {k: provider_cfg.get(k) for k in ("temperature", "max_output_tokens", "json_mode", "extra_body",
                                               "thinking", "reasoning_effort", "top_p", "seed")}
    body = {"unit_text": utext, "unit_type": unit.get("type"), "satisfied_by": unit.get("satisfied_by", ""),
            "hypothesis_brief": brief,
            "axis_scope": next((a.get("scope", "") for a in ctx.frame.get("axes", [])
                                if a.get("axis_id") == unit.get("axis_id")), ""),
            "witness_text": wtext, "system": system, "user": user, "pass": pas,
            "model": effective, "settings": settings}
    return digest(body, 24)


def _pass_requests(ctx, unit: dict, wids: list[str], utexts: dict, wtexts: dict, stage_tag: str,
                   suffix: str, passes: tuple = ("a", "b")) -> list[tuple]:
    """The request(s) that ask pass A and/or pass B to judge ``wids`` against one unit."""
    brief = _hyp_brief(ctx.frame, unit["hypothesis_id"])
    out = []
    for pas in passes:
        tmpl, order = ("match_a.md", list(wids)) if pas == "a" else ("match_b.md", list(reversed(wids)))
        system, user, _ = ctx.prompts.render(
            tmpl, UNIT_ID=unit["unit_id"], UNIT_TYPE=unit["type"], HID=unit["hypothesis_id"],
            UNIT_TEXT=utexts[unit["unit_id"]], SATISFIED_BY=unit.get("satisfied_by", "") or "(not stated)",
            HYP_BRIEF=brief, WITNESSES=_wlist(order, wtexts))
        req = LLMRequest(role="matcher_a" if pas == "a" else "matcher_b", system=system, user=user,
                         tag=f"{stage_tag}:{pas}:{unit['unit_id']}:{suffix}", salt=f"pass-{pas}",
                         meta={"unit": unit, "unit_text": utexts[unit["unit_id"]],
                               "witnesses": {w: wtexts[w] for w in order}, "pass": pas,
                                "semantic_fingerprints": {w: _semantic_fingerprint(
                                    ctx, unit, utexts[unit["unit_id"]], w, wtexts[w], pas) for w in order}})
        out.append((pas, unit["unit_id"], order, req))
    return out


def _read_pass(out: dict, pas: str, uid: str, order: list[str], res) -> None:
    data = res.parsed if res and isinstance(res.parsed, dict) else {}
    js = as_list(data.get("judgments") if data else (res.parsed if res else []), "judgments")
    got = {}
    for j in js:
        if isinstance(j, dict) and j.get("witness_id") in order:
            got[j["witness_id"]] = j
    skipped = res is not None and "skipped by the queue operator" in str(res.parse_error or "")
    for wid in order:
        j = got.get(wid)
        rec = out.setdefault((wid, uid), {})
        if not j and rec.get(pas) not in (None, "MISSING"):
            continue                                     # a re-ask that came back empty changes nothing
        rec[pas] = norm_rel(j.get("relation")) if j else "MISSING"
        rec["trace_" + pas] = (j.get("trace") or "") if j else "no judgment returned"
        # a partial relation says what is missing; a contradiction says whether it holds only
        # if the finding transfers to the unit's scope (the same transfer standard, both directions)
        if j and (rec[pas] in PARTIAL or rec[pas] == "CONTRADICTS"):
            rec["gap_type_" + pas] = norm_gap(j.get("gap_type"))
            rec["gap_" + pas] = str(j.get("gap") or "").strip()
        rec["key_" + pas] = res.key if res else ""
        if not j and skipped:
            rec["skipped_" + pas] = True


def run_passes(ctx, plan: list[tuple[dict, list[str]]], utexts: dict, wtexts: dict,
               stage_tag: str) -> dict:
    """plan: [(unit, [witness ids])].  Returns {(wid, uid): {a, trace_a, b, trace_b}}.

    A pass sometimes returns fewer rows than it was asked for.  Those pairs are asked again, of
    that pass only and in small batches (``matching.reask_batch``, ``matching.reask_rounds``), so
    that a pair is not left with one judgment because a long answer dropped a row."""
    mcfg = ctx.cfg["matching"]
    bs = int(mcfg.get("batch_size", 15))
    units = {u["unit_id"]: u for u, _ in plan}
    jobs = []
    for unit, wids in plan:
        for bno, batch in enumerate(chunked(sorted(wids), bs)):
            jobs += _pass_requests(ctx, unit, batch, utexts, wtexts, stage_tag, str(bno))
    results = ctx.llm.call_many([j[3] for j in jobs])
    out: dict = {}
    for (pas, uid, order, req), res in zip(jobs, results):
        _read_pass(out, pas, uid, order, res)
        for wid in order:
            out[(wid, uid)]["semantic_" + pas] = (req.meta.get("semantic_fingerprints") or {}).get(wid, "")
    rb = max(1, int(mcfg.get("reask_batch", 5)))
    reasked = 0
    for rnd in range(1, int(mcfg.get("reask_rounds", 2)) + 1):
        todo: dict = {}
        for (wid, uid), rec in out.items():
            for pas in ("a", "b"):
                if rec.get(pas) == "MISSING" and not rec.get("skipped_" + pas):
                    todo.setdefault((pas, uid), []).append(wid)
        if not todo:
            break
        jobs = []
        for (pas, uid), wids in sorted(todo.items()):
            for bno, batch in enumerate(chunked(sorted(wids), rb)):
                jobs += _pass_requests(ctx, units[uid], batch, utexts, wtexts, stage_tag,
                                       f"reask{rnd}:{bno}", (pas,))
        results = ctx.llm.call_many([j[3] for j in jobs])
        for (pas, uid, order, req), res in zip(jobs, results):
            before = sum(1 for w in order if out[(w, uid)].get(pas) == "MISSING")
            _read_pass(out, pas, uid, order, res)
            for wid in order:
                out[(wid, uid)]["semantic_" + pas] = (req.meta.get("semantic_fingerprints") or {}).get(wid, "")
            got = before - sum(1 for w in order if out[(w, uid)].get(pas) == "MISSING")
            reasked += got
            for w in order:
                out[(w, uid)]["reasked_" + pas] = rnd
    if reasked:
        ctx.log(f"   matching ({stage_tag}): {reasked} judgment(s) a pass had left out were obtained by asking again")
    return out


def adjudicate(ctx, pairs: dict, units: dict, utexts: dict, wtexts: dict, stage_tag: str) -> dict:
    """pairs: {(wid, uid): rec} with disagreement.  Returns {(wid, uid): (relation, trace)}."""
    by_unit: dict = {}
    for (wid, uid), rec in pairs.items():
        by_unit.setdefault(uid, []).append((wid, rec))
    reqs, idx = [], []
    for uid, items in sorted(by_unit.items()):
        u = units[uid]
        for bno, batch in enumerate(chunked(sorted(items), 12)):
            disp = "\n\n".join(
                f"[{wid}] \"{wtexts[wid]}\"\n  PASS A: {rec.get('a')} - {rec.get('trace_a', '')}\n"
                f"  PASS B: {rec.get('b')} - {rec.get('trace_b', '')}" for wid, rec in batch)
            system, user, _ = ctx.prompts.render(
                "match_adjudicate.md", UNIT_ID=uid, UNIT_TYPE=u["type"], HID=u["hypothesis_id"],
                UNIT_TEXT=utexts[uid], DISPUTES=disp)
            reqs.append(LLMRequest(role="match_adjudicator", system=system, user=user,
                                   tag=f"{stage_tag}:adj:{uid}:{bno}",
                                   meta={"unit_text": utexts[uid],
                                         "disputes": {wid: rec for wid, rec in batch}}))
            idx.append((uid, [wid for wid, _ in batch]))
    results = ctx.llm.call_many(reqs)
    out = {}
    for (uid, wids), res in zip(idx, results):
        data = res.parsed if res and isinstance(res.parsed, dict) else {}
        ds = {d.get("witness_id"): d for d in as_list(data.get("decisions") if data else [], "decisions")
              if isinstance(d, dict)}
        skipped = res is not None and "skipped by the queue operator" in str(res.parse_error or "")
        for wid in wids:
            d = ds.get(wid)
            if skipped:
                continue        # no adjudication happened: the pair stays DISPUTED (ABSTAIN)
            out[(wid, uid)] = ((norm_rel(d.get("relation")), d.get("trace", ""), res.key if res else "",
                                norm_gap(d.get("gap_type")), str(d.get("gap") or "").strip())
                               if d else ("ABSTAIN", "adjudicator returned no decision", res.key if res else "",
                                          "", ""))
    return out


def unqualified_patterns(ctx) -> list[str]:
    """Fixture patterns the matcher failed in this run's qualification (spec 28.1), or []."""
    q = read_json(ctx.p("matching", "02_match-fixtures", "qualification.json"), default=None) or {}
    return list(q.get("unqualified_patterns") or [])


def combine(ctx, raw: dict, units: dict, utexts: dict, wtexts: dict, stage_tag: str) -> list[dict]:
    mcfg = ctx.cfg["matching"]
    policy = mcfg.get("dispute_policy", "adjudicate")
    # a pair only one pass judged (the other pass's request was skipped in the queue, or it left the
    # row out even after being asked again): "abstain" (default) or "accept" the single judgment,
    # labelled ONE_PASS_ONLY everywhere it is used.  It is never sent to the adjudicator: one
    # judgment is not a disagreement.
    one_pass = mcfg.get("one_pass_policy", "abstain")

    def single(v):
        return (v.get("skipped_a") or v.get("skipped_b") or
                ((v.get("a") == "MISSING") != (v.get("b") == "MISSING")))
    disputes = {k: v for k, v in raw.items() if v.get("a") != v.get("b") and not single(v)}
    adj = adjudicate(ctx, disputes, units, utexts, wtexts, stage_tag) if (disputes and policy == "adjudicate") else {}
    # spec 28.1: a matcher that failed a fixture pattern may not approve relations on its own.
    # While any pattern is unqualified, only relations both passes agree on (or a human decides)
    # create coverage, partial coverage or a contradiction; an adjudicated one is held as ABSTAIN.
    unq = unqualified_patterns(ctx) if mcfg.get("unqualified_policy", "agreed_only") == "agreed_only" else []
    rows = []
    for (wid, uid), rec in sorted(raw.items()):
        u = units[uid]
        row = {"witness_id": wid, "unit_id": uid, "hypothesis_id": u["hypothesis_id"], "axis_id": u["axis_id"],
               "unit_type": u["type"], "a": rec.get("a"), "trace_a": rec.get("trace_a", ""),
               "b": rec.get("b"), "trace_b": rec.get("trace_b", ""), "stage": stage_tag,
               "semantic_a": rec.get("semantic_a", ""), "semantic_b": rec.get("semantic_b", ""),
               "key_a": rec.get("key_a", ""), "key_b": rec.get("key_b", "")}
        ga, gb = rec.get("gap_type_a", ""), rec.get("gap_type_b", "")
        if rec.get("a") == rec.get("b") and rec.get("a") not in ("MISSING",):
            row.update(final=rec["a"], basis="AGREED", trace=rec.get("trace_a", ""))
            if rec["a"] in PARTIAL:
                # both passes must name the same kind of gap for it to be used downstream
                row.update(gap_type=ga if ga == gb else "", gap=rec.get("gap_a", "") or rec.get("gap_b", ""),
                           gap_type_a=ga, gap_type_b=gb)
            elif rec["a"] == "CONTRADICTS":
                row.update(_contradiction_gap(rec, ga, gb))
        elif rec.get("a") == "MISSING" and rec.get("b") == "MISSING":
            row.update(final="ABSTAIN", basis="MISSING", trace="neither pass returned a judgment for this pair")
        elif single(rec):
            missing_a = rec.get("skipped_a") or rec.get("a") == "MISSING"
            answered = rec.get("b") if missing_a else rec.get("a")
            tr = rec.get("trace_b", "") if missing_a else rec.get("trace_a", "")
            why = ("the other pass's request was not answered" if rec.get("skipped_a") or rec.get("skipped_b")
                   else "the other pass returned no judgment for it, also when asked again")
            if one_pass == "accept" and answered not in ("MISSING", None):
                row.update(final=answered, basis="ONE_PASS_ONLY", single_pass_relation=answered,
                           trace=f"[one pass only; {why}] {tr}")
                if answered == "CONTRADICTS":
                    row.update(_contradiction_gap(rec, ga, gb))
            else:
                row.update(final="ABSTAIN", basis="ONE_PASS_ONLY", single_pass_relation=answered,
                           trace=f"only one pass judged this pair ({answered}); {why}. Not used for "
                                 f"coverage; a human can confirm it in human-decisions.json")
        elif (wid, uid) in adj:
            rel, tr, key, gt, gap = adj[(wid, uid)]
            if rel not in (rec.get("a"), rec.get("b"), "ABSTAIN"):
                # the adjudicator chooses between the two judgments; a third answer is not a choice
                row.update(final="ABSTAIN", basis="DISPUTED", key_adj=key, adjudicator_relation=rel,
                           trace=f"pass A and pass B disagree and the adjudicator proposed {rel}, which "
                                 f"neither pass gave: {tr}")
            elif unq and rel not in ("NO_SEMANTIC_RELATION", "ABSTAIN"):
                row.update(final="ABSTAIN", basis="UNQUALIFIED_MATCHER", key_adj=key, adjudicator_relation=rel,
                           trace=f"the adjudicator chose {rel}, but this run's matcher failed the fixture "
                                 f"pattern(s) {', '.join(unq)}; until it is qualified only relations both "
                                 f"passes agree on are approved. {tr}")
            else:
                row.update(final=rel, basis="MODEL_ADJUDICATED", trace=tr, key_adj=key)
                if rel in PARTIAL:
                    row.update(gap_type=gt, gap=gap, gap_type_a=ga, gap_type_b=gb)
                elif rel == "CONTRADICTS":
                    row.update(_contradiction_gap(rec, ga, gb, gt, gap))
        else:
            row.update(final="ABSTAIN", basis="DISPUTED",
                       trace="pass A and pass B disagree; no adjudication" + (
                           " (the adjudication request was not answered)" if policy == "adjudicate" else ""))
        for pas in ("a", "b"):
            if rec.get("reasked_" + pas):
                row["reasked_" + pas] = rec["reasked_" + pas]
        rows.append(row)
    return rows


def _contradiction_gap(rec: dict, ga: str, gb: str, gt: str = "", gap: str = "") -> dict:
    """A contradiction is conditional when any reviewer who called it one says it holds only if the
    finding transfers to the unit's scope.  The transfer is kept as a named assumption, exactly as
    it is for a finding that supports a unit from another population, species, model or dose."""
    said = [(g, t) for g, t, r in ((ga, rec.get("gap_a", ""), rec.get("a")), (gb, rec.get("gap_b", ""), rec.get("b")),
                                    (gt, gap, "CONTRADICTS" if gt or gap else None))
            if r == "CONTRADICTS" and g == "SCOPE"]
    if not said:
        return {}
    text = next((t for _, t in said if t), "") or "the finding transfers to the scope this unit is about"
    return {"gap_type": "SCOPE", "gap": text, "gap_type_a": ga, "gap_type_b": gb}


def qualify(ctx) -> dict:
    if not ctx.cfg["matching"].get("qualify", True):
        return {"skipped": True, "note": "matching.qualify is false: the matcher was not qualified"}
    extra = read_json(ctx.project_dir / "01_FRAME" / "match-fixtures.json", default=None)
    fixtures = list(FIXTURES)
    if extra:
        fixtures += [(f["id"], f["pattern"], f["unit"], f["witness"], set(f["accept"])) for f in extra]
    need_gap = dict(FIXTURE_CONTRADICTION_GAP)
    need_gap.update({f["id"]: norm_gap(f["contradiction_gap"]) for f in (extra or []) if "contradiction_gap" in f})
    units, utexts, wtexts, plan = {}, {}, {}, []
    for fid, pat, unit, wit, acc in fixtures:
        uid = f"{fid}-U"
        wid = f"{fid}-W"
        u = {"unit_id": uid, "hypothesis_id": "FIXTURE", "axis_id": "FIXTURE",
             "type": "REQUIRED_SUPPORT", "text": unit, "satisfied_by": ""}
        units[uid] = u
        utexts[uid] = unit
        wtexts[wid] = wit
        plan.append((u, [wid]))
    frame_backup = ctx._frame
    ctx._frame = {"axes": []}
    try:
        raw = run_passes(ctx, plan, utexts, wtexts, "qualify")
    finally:
        ctx._frame = frame_backup
    rows, per = [], {}
    for fid, pat, unit, wit, acc in fixtures:
        rec = raw.get((f"{fid}-W", f"{fid}-U"), {})
        def ok(pas):
            if rec.get(pas) not in acc:
                return False
            if rec.get(pas) == "CONTRADICTS" and fid in need_gap:
                return (rec.get("gap_type_" + pas, "") == "SCOPE") == (need_gap[fid] == "SCOPE")
            return True
        a_ok, b_ok = ok("a"), ok("b")
        rows.append({"fixture": fid, "pattern": pat, "accept": sorted(acc), "pass_a": rec.get("a"),
                     "pass_b": rec.get("b"), "a_ok": a_ok, "b_ok": b_ok,
                     **({"contradiction_must_be_conditional": need_gap[fid] == "SCOPE",
                         "gap_type_a": rec.get("gap_type_a", ""), "gap_type_b": rec.get("gap_type_b", "")}
                        if fid in need_gap else {}),
                     "trace_a": rec.get("trace_a", ""), "trace_b": rec.get("trace_b", "")})
        p = per.setdefault(pat, {"n": 0, "a_ok": 0, "b_ok": 0})
        p["n"] += 1
        p["a_ok"] += int(a_ok)
        p["b_ok"] += int(b_ok)
    qualified = sorted(p for p, d in per.items() if d["a_ok"] == d["n"] and d["b_ok"] == d["n"])
    out = {"fixtures": len(rows), "pass_a_correct": sum(r["a_ok"] for r in rows),
           "pass_b_correct": sum(r["b_ok"] for r in rows), "per_pattern": per,
           "qualified_patterns": qualified,
           "unqualified_patterns": sorted(set(per) - set(qualified)), "rows": rows,
           "consequence": ("" if set(per) == set(qualified) else
                           "At least one pattern failed. While that is so, only relations both passes agree on "
                           "(or a human decides) are approved; a relation the adjudicator would have chosen is "
                           "held as ABSTAIN, basis UNQUALIFIED_MATCHER, and listed in the review packet "
                           "(matching.unqualified_policy: agreed_only | disclose)."),
           "disclosure": ("Fixtures use generic 'drug A' vocabulary plus any project fixtures in "
                          "01_FRAME/match-fixtures.json. Passing them qualifies the matcher only for "
                          "these tested patterns; it does not prove general language understanding."),
           "time": utcnow()}
    ctx.save("matching", "02_match-fixtures/qualification.json", out, "matcher-qualification")
    return {k: out[k] for k in ("fixtures", "pass_a_correct", "pass_b_correct", "unqualified_patterns")}


def matching_progress(rows: list[dict]) -> dict:
    """Scheduled rows are not completed judgments. Keep the denominators explicit."""
    unique = {(r.get("witness_id"), r.get("unit_id")): r for r in rows}
    counts = {"pairs_planned": len(unique), "pairs_with_any_judgment": 0,
              "pairs_both_passes_judged": 0, "pairs_decided": 0,
              "pairs_missing_both": 0, "pairs_one_pass": 0, "pairs_review": 0}
    for row in unique.values():
        basis = row.get("basis", "")
        has_a = row.get("a") not in (None, "", "MISSING")
        has_b = row.get("b") not in (None, "", "MISSING")
        # Old records sometimes omit pass fields; their recorded decision basis still
        # distinguishes completed agreement from missing or provisional answers.
        if not has_a and not has_b and basis in ("AGREED", "MODEL_ADJUDICATED", "DISPUTED", "UNQUALIFIED_MATCHER"):
            has_a = has_b = True
        elif not has_a and not has_b and basis == "ONE_PASS_ONLY":
            has_a = True
        human = basis == "HUMAN"
        counts["pairs_with_any_judgment"] += bool(has_a or has_b or human)
        counts["pairs_both_passes_judged"] += bool(has_a and has_b)
        counts["pairs_missing_both"] += not (has_a or has_b or human)
        counts["pairs_one_pass"] += bool(has_a != has_b and not human)
        decided = row.get("final") not in (None, "", "ABSTAIN", "MISSING") and (human or (has_a and has_b))
        counts["pairs_decided"] += bool(decided)
        counts["pairs_review"] += bool((has_a and has_b or human) and not decided)
    counts["pairs_assessed"] = counts["pairs_decided"]
    return counts


def match_stage(ctx) -> dict:
    from .frd import assert_current_quotes
    assert_current_quotes(ctx)
    mcfg = ctx.cfg["matching"]
    wtexts_all, utexts, meta = matching_texts(ctx)
    elig = {w["witness_id"] for w in eligible_witnesses(ctx)}
    wtexts = {k: v for k, v in wtexts_all.items() if k in elig}
    units = {u["unit_id"]: u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])
             if u.get("active")}
    k = int(mcfg.get("shortlist_k", 30))
    k2 = int(mcfg.get("shortlist_k_secondary", 15))
    exhaustive = len(wtexts) <= int(mcfg.get("exhaustive_threshold", 45))
    # With a model matcher, a model also routes witnesses to the units they could bear on, so the
    # pairs that get judged no longer depend on shared vocabulary alone.  The lexical shortlist is
    # kept (halved) as a second net.  "route": auto (model roles only) | on | off.
    route_mode = str(mcfg.get("route", "auto")).lower()
    use_router = (not exhaustive) and (route_mode == "on" or (
        route_mode == "auto" and ctx.llm.is_api_role("matcher_a") and ctx.llm.is_api_role("match_router")))
    routed, route_info = (route_pairs(ctx, units, utexts, wtexts) if use_router else ({}, {}))
    if use_router and route_info.get("answered_batches", 0) > 0:
        k, k2 = max(5, k // 2), max(3, k2 // 2)
    plan = []
    for uid, u in sorted(units.items()):
        kk = k if u["type"] in ("REQUIRED_SUPPORT", "CONTEXTUAL_CONSTRAINT") else k2
        wids = sorted(wtexts) if exhaustive else shortlist(u, utexts[uid], wtexts, kk, mcfg.get("synonyms"))
        wids = sorted(set(wids) | set(routed.get(uid, ())))
        plan.append((u, wids))
    # Reuse a pair only when both original request keys still match. The key covers the
    # rendered prompts (therefore witness/leaf text, scope, satisfied_by and type), model
    # identity, settings and pass salt. Grouping changes never invalidate pair judgments.
    previous = {(r.get("witness_id"), r.get("unit_id")): r
                for r in (ctx.load("matching", "03_match-records/relations.json", default=[]) or [])}
    reusable, remaining = {}, []
    for u, wids in plan:
        todo = []
        for wid in wids:
            old = previous.get((wid, u["unit_id"]), {})
            keys = {pas: _semantic_fingerprint(ctx, u, utexts[u["unit_id"]], wid, wtexts[wid], pas)
                    for pas in ("a", "b")}
            if (old.get("semantic_a") and old.get("semantic_b") and old.get("a") not in (None, "MISSING")
                    and old.get("b") not in (None, "MISSING")
                    and old.get("semantic_a") == keys["a"] and old.get("semantic_b") == keys["b"]):
                reusable[(wid, u["unit_id"])] = {"a": old["a"], "b": old["b"],
                                                 "trace_a": old.get("trace_a", ""), "trace_b": old.get("trace_b", ""),
                                                 "key_a": old["key_a"], "key_b": old["key_b"],
                                                 "semantic_a": old["semantic_a"], "semantic_b": old["semantic_b"],
                                                 "gap_type_a": old.get("gap_type_a", ""), "gap_type_b": old.get("gap_type_b", ""),
                                                 "gap_a": old.get("gap_a", ""), "gap_b": old.get("gap_b", "")}
            else:
                todo.append(wid)
        if todo:
            remaining.append((u, todo))
    fresh = run_passes(ctx, remaining, utexts, wtexts, "match") if remaining else {}
    raw = {**reusable, **fresh}
    rows = combine(ctx, raw, units, utexts, wtexts, "match")
    assessed = {(r["witness_id"], r["unit_id"]) for r in rows}
    not_assessed = len(units) * len(wtexts) - len(assessed)
    ctx.save("matching", "03_match-records/relations.json", rows, "match-relations")
    disputes = [r for r in rows if r["basis"] != "AGREED"]
    ctx.save("matching", "04_disagreements-and-review/disputes.json", disputes, "match-disputes")
    summary = {"units": len(units), "witnesses": len(wtexts), **matching_progress(rows),
               "pairs_eligible": len(units) * len(wtexts),
               "pairs_reused_by_semantic_input_key": len(reusable),
               "pairs_not_assessed_prefilter": not_assessed, "exhaustive": exhaustive,
               "agreed": sum(1 for r in rows if r["basis"] == "AGREED"),
               "model_adjudicated": sum(1 for r in rows if r["basis"] == "MODEL_ADJUDICATED"),
               "disputed_abstain": sum(1 for r in rows if r["basis"] == "DISPUTED"),
               "missing_both_passes": sum(1 for r in rows if r["basis"] == "MISSING"),
               "one_pass_only": sum(1 for r in rows if r["basis"] == "ONE_PASS_ONLY"),
               "held_unqualified_matcher": sum(1 for r in rows if r["basis"] == "UNQUALIFIED_MATCHER"),
               "adjudicator_gave_a_third_answer": sum(1 for r in rows if r.get("adjudicator_relation")
                                                      and r["basis"] == "DISPUTED"),
               "judgments_obtained_by_asking_again": sum(bool(r.get("reasked_a")) + bool(r.get("reasked_b"))
                                                         for r in rows if r["basis"] != "ONE_PASS_ONLY"),
               "contradictions_conditional_on_scope": sum(1 for r in rows if r["final"] == "CONTRADICTS"
                                                          and r.get("gap_type") == "SCOPE"),
               "complete_relations": sum(1 for r in rows if r["final"] in COMPLETE),
               "contradictions": sum(1 for r in rows if r["final"] == "CONTRADICTS"),
               "partial_relations": sum(1 for r in rows if r["final"] in PARTIAL),
               "partial_scope_gap": sum(1 for r in rows if r["final"] in PARTIAL and r.get("gap_type") == "SCOPE"),
               "routing": route_info or {"mode": "lexical shortlist only"},
               "text_mode": meta["mode"]}
    ctx.save("matching", "03_match-records/summary.json", summary, "match-summary")
    summary.update(write_review_packet(ctx))
    return summary


def completion_match(ctx, pairs: set[tuple[str, str]]) -> list[dict]:
    """Judge additional (witness, unit) pairs (no prefilter) and merge them into relations.json."""
    rows = ctx.load("matching", "03_match-records/relations.json", default=[]) or []
    have = {(r["witness_id"], r["unit_id"]) for r in rows}
    need = sorted(p for p in pairs if p not in have)
    if not need:
        return []
    wtexts, utexts, _ = matching_texts(ctx)
    units = {u["unit_id"]: u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])}
    by_u: dict = {}
    for wid, uid in need:
        if wid in wtexts and uid in units:
            by_u.setdefault(uid, []).append(wid)
    plan = [(units[uid], wids) for uid, wids in sorted(by_u.items())]
    raw = run_passes(ctx, plan, utexts, wtexts, "complete")
    new = combine(ctx, raw, units, utexts, wtexts, "complete")
    rows.extend(new)
    ctx.save("matching", "03_match-records/relations.json", rows, "match-relations")
    return new


HUMAN_FILE = "04_disagreements-and-review/human-decisions.json"


def human_decisions(ctx) -> dict:
    """Human relation decisions, if a reviewer supplied any.

    File: ``07_MATCHING/04_disagreements-and-review/human-decisions.json``::

        {"decisions": [{"witness_id": "W-...", "unit_id": "A1-H1-R1",
                        "relation": "NO_SEMANTIC_RELATION", "reviewer": "Josh",
                        "note": "the witness reports a different population"}]}

    A human decision overrides the model relation for that pair (basis HUMAN) in
    every later stage; the model's relation is kept beside it.  After adding or
    editing the file, re-run from coverage:  cr run <project> --from coverage
    """
    data = ctx.load("matching", HUMAN_FILE, default=None)
    if not data:
        return {}
    items = data.get("decisions", []) if isinstance(data, dict) else data
    out = {}
    for d in items or []:
        if isinstance(d, dict) and d.get("witness_id") and d.get("unit_id") and d.get("relation"):
            rel = norm_rel(str(d["relation"]))
            out[(d["witness_id"], d["unit_id"])] = {**d, "relation": rel}
    return out


def rejected_human_decisions(ctx) -> list[dict]:
    """Human decisions that name a witness or unit this run does not have (typos, held witnesses,
    inactive units).  They are ignored, never applied, and listed in the report."""
    hd = human_decisions(ctx)
    if not hd:
        return []
    released = {w["witness_id"] for w in (ctx.load("witnesses", "05_released/witnesses.json", default=[]) or [])}
    active = {u["unit_id"] for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])
              if u.get("active")}
    out = []
    for (wid, uid), d in hd.items():
        why = []
        if wid not in released:
            why.append(f"no released witness {wid}")
        if uid not in active:
            why.append(f"no active unit {uid}")
        if why:
            out.append({**d, "rejected_because": "; ".join(why)})
    return out


def relations_index(ctx, *, audit_recorded: bool = False) -> dict:
    """Current usable relations, or explicitly the historical record for forensic verification.

    ``audit_recorded`` does not license fresh coverage, matching, or reports. A verifier
    checks whether saved certificates follow saved judgments and separately rechecks the
    source quotations; absent third-party sources must not erase that historical record.
    """
    rows = ctx.load("matching", "03_match-records/relations.json", default=[]) or []
    idx = {(r["witness_id"], r["unit_id"]): r for r in rows}
    hd = human_decisions(ctx)
    if hd:
        units = {u["unit_id"]: u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])}
        bad = {(d["witness_id"], d["unit_id"]) for d in rejected_human_decisions(ctx)}
        hd = {k: v for k, v in hd.items() if k not in bad}
        for (wid, uid), d in hd.items():
            base = idx.get((wid, uid))
            note = f"human decision ({d.get('reviewer') or 'reviewer not named'}): {d.get('note', '')}".strip()
            if base:
                idx[(wid, uid)] = {**base, "model_final": base.get("final"), "model_basis": base.get("basis"),
                                   "final": d["relation"], "basis": "HUMAN", "trace": note}
            elif uid in units:
                u = units[uid]
                idx[(wid, uid)] = {"witness_id": wid, "unit_id": uid, "hypothesis_id": u["hypothesis_id"],
                                   "axis_id": u["axis_id"], "unit_type": u["type"], "final": d["relation"],
                                   "basis": "HUMAN", "trace": note, "stage": "human"}
    if audit_recorded:
        return idx
    from .frd import witness_quote_quarantine
    quarantine = witness_quote_quarantine(ctx)
    return {key: row for key, row in idx.items() if key[0] not in quarantine}


def write_review_packet(ctx) -> dict:
    """A reading packet for a human reviewer plus a blank decisions template.

    It lists every pair whose relation drives a result: complete relations (coverage),
    contradictions (crux), and every pair the two passes disagreed on."""
    rows = list(relations_index(ctx).values())
    ws = {w["witness_id"]: w for w in (ctx.load("witnesses", "05_released/witnesses.json", default=[]) or [])}
    units = {u["unit_id"]: u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])}
    groups = [
        ("Complete relations (these build coverage sets)", [r for r in rows if r.get("final") in COMPLETE]),
        ("Contradictions (these drive crux tests)", [r for r in rows if r.get("final") == "CONTRADICTS"]),
        ("Disagreements between pass A and pass B", [r for r in rows if r.get("basis") in ("MODEL_ADJUDICATED", "DISPUTED")]),
        ("Held because the matcher failed a qualification pattern (the adjudicator's choice is shown)",
         [r for r in rows if r.get("basis") == "UNQUALIFIED_MATCHER"]),
        ("Judged by one pass only (needs confirmation)", [r for r in rows if r.get("basis") == "ONE_PASS_ONLY"
                                                          and r.get("single_pass_relation") in COMPLETE + ("CONTRADICTS",)]),
    ]
    lines = ["# Matching review packet", "",
             "Each entry is one witness judged against one coverage unit. To overrule a relation, add an entry to "
             "`human-decisions.json` in this folder (a blank template is next to this file) and run "
             "`cr run <project> --from coverage`. Relations: EQUIVALENT, WITNESS_ENTAILS_UNIT (these two give "
             "complete coverage), UNIT_ENTAILS_WITNESS, PARTIALLY_COVERS, CONTRADICTS, NO_SEMANTIC_RELATION, ABSTAIN.",
             ""]
    seen = set()
    n = 0
    for title, items in groups:
        lines += [f"## {title} ({len(items)})", ""]
        for r in sorted(items, key=lambda x: (x["unit_id"], x["witness_id"])):
            u = units.get(r["unit_id"], {})
            w = ws.get(r["witness_id"], {})
            lines += [f"### {r['unit_id']} x {r['witness_id']}",
                      f"- Unit ({u.get('type', r.get('unit_type', ''))}): {u.get('text', '')}",
                      f"- Witness: {w.get('text', '')}",
                      f"- Source: {w.get('source_file', '')} {w.get('locator', '')}".rstrip(),
                      f"- Pass A: {r.get('a', '')} - {r.get('trace_a', '')}",
                      f"- Pass B: {r.get('b', '')} - {r.get('trace_b', '')}",
                      f"- Final: **{r.get('final')}** ({r.get('basis')}) - {r.get('trace', '')}"]
            if r.get("final") == "CONTRADICTS" and r.get("gap_type") == "SCOPE":
                lines.append(f"- Holds only if: {r.get('gap', '')}")
            lines.append("")
            if (r["witness_id"], r["unit_id"]) not in seen:
                seen.add((r["witness_id"], r["unit_id"]))
                n += 1
    from .util import atomic_write_text
    atomic_write_text(ctx.p("matching", "04_disagreements-and-review", "review-packet.md"), "\n".join(lines))
    tmpl = {"instructions": "Copy entries into human-decisions.json (same shape) to overrule a relation. "
                            "relation must be one of " + ", ".join(RELATIONS) + ".",
            "decisions": [{"witness_id": "W-...", "unit_id": f"{(getattr(ctx, 'axis_id', None) or 'A1')}-H1-R1"
                           if getattr(ctx, "axis_id", None) != "SHARED" else "<unit id>",
                           "relation": "NO_SEMANTIC_RELATION",
                           "reviewer": "your name", "note": "why"}]}
    from .util import write_json
    write_json(ctx.p("matching", "04_disagreements-and-review", "human-decisions.template.json"), tmpl)
    return {"review_pairs": n, "human_decisions": len(human_decisions(ctx))}
