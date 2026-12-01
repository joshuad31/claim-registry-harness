"""Final outputs: metrics, the analyst-facing crux report (< 4,000 words), and an
HTML audit browser that walks crux -> witness -> FRD -> verbatim source quote ->
producing question -> Archivist answer.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from .header import all_hypotheses
from .llm.base import LLMRequest
from .util import (atomic_write_text, read_json, read_jsonl, read_text, tokens, truncate_words, utcnow,
                   word_count)


def providers_used(ctx) -> list[str]:
    """Every provider:model that answered a call in this run, from the run's own call log."""
    log = ctx.run_dir / "00_RUN-CONTROL" / "model-and-human-decisions" / "llm-calls.jsonl"
    try:
        rows = read_jsonl(log)
    except OSError:
        return []
    return sorted({f"{r.get('provider')}:{r.get('model')}" for r in rows if r.get("provider")})


def _bytes(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _study_metrics(ctx, retained, ws, set_ws, crux_ws) -> dict:
    """Counts of studies beside the counts of findings and witnesses (claimreg/studies.py)."""
    from . import studies
    try:
        by_frd = studies.frd_studies(ctx, retained)
        of = {w["witness_id"]: by_frd.get(w.get("vfrd_id")) for w in ws}
        cf, cw = studies.count(by_frd.values()), studies.count(of.values())
        cs, cc = studies.count(of.get(w) for w in set_ws), studies.count(of.get(w) for w in crux_ws)
        return {"studies_behind_retained_frds": cf["n_studies"], "secondary_reports_among_frds": cf["n_secondary_reports"],
                "studies_behind_witnesses": cw["n_studies"], "witness_independence_ratio": cw["independence_ratio"],
                "studies_behind_set_witnesses": cs["n_studies"], "studies_behind_crux_witnesses": cc["n_studies"]}
    except Exception as e:  # noqa: BLE001 - a metric must never stop a report
        return {"studies_not_counted": f"{type(e).__name__}: {e}"}


def compute_metrics(ctx) -> dict:
    corpus_bytes = ctx.corpus.total_bytes()
    cands = ctx.load("frds", "01_candidates/candidates.json", default=[]) or []
    vals = ctx.load("frds", "04_validation-results/validations.json", default=[]) or []
    retained = ctx.load("frds", "05_validated/retained-frds.json", default=None)
    if retained is None:
        retained = ctx.load("frds", "05_validated/validated-frds.json", default=[]) or []
    ws = ctx.load("witnesses", "05_released/witnesses.json", default=[]) or []
    cov = (ctx.load("coverage", "coverage.json", default={}) or {}).get("hypotheses", {})
    crux = ctx.load("crux", "05_candidates/crux-candidates.json", default={}) or {}
    responses = ctx.load("discovery", "02_query-responses/responses.json", default=[]) or []
    set_ws = sorted({w for c in cov.values() for s in c.get("sets", []) for w in s["witnesses"]})
    crux_ws = sorted({c["witness_id"] for c in crux.get("candidates", [])})
    wtext = {w["witness_id"]: w["text"] for w in ws}
    per_resp: dict = {}
    for c in cands:
        per_resp[c["qid"]] = per_resp.get(c["qid"], 0) + 1
    m = {
        "corpus_bytes": corpus_bytes,
        "responses_usable": sum(1 for r in responses if r.get("usable")),
        "frd_candidates": len(cands), "validations": len(vals), "frds_retained": len(retained),
        "witnesses_released": len(ws), "witnesses_in_sets": len(set_ws), "crux_witnesses": len(crux_ws),
        "frd_db_bytes": _bytes(cands), "validated_db_bytes": _bytes(retained),
        "witness_db_bytes": _bytes(ws),
        "set_witness_text_bytes": sum(len(wtext.get(w, "").encode("utf-8")) for w in set_ws),
        **_study_metrics(ctx, retained, ws, set_ws, crux_ws),
        "frds_per_response_max": max(per_resp.values()) if per_resp else 0,
        "responses_over_4_frds": sum(1 for v in per_resp.values() if v > 4),
    }
    small, large = 1e6, 12e6
    if corpus_bytes <= small:
        frd_target = 0.25
    elif corpus_bytes >= large:
        frd_target = 0.08
    else:
        frd_target = 0.25 + (corpus_bytes - small) / (large - small) * (0.08 - 0.25)
    t = []

    def tgt(name, value, target, ok, note=""):
        t.append({"metric": name, "value": value, "target": target, "met": ok, "note": note})

    r1 = m["frd_db_bytes"] / max(1, corpus_bytes)
    tgt("FRD database / corpus", round(r1, 4), f"<= {frd_target:.3f}", r1 <= frd_target)
    r2 = m["validated_db_bytes"] / max(1, m["frd_db_bytes"])
    tgt("validated FRD db / FRD db", round(r2, 3), "< 2.0", r2 < 2.0,
        "validated records carry the validator's explanation and the quotation check")
    r3 = m["witness_db_bytes"] / max(1, m["validated_db_bytes"])
    tgt("witness db / validated FRD db", round(r3, 3), "<= 0.25", r3 <= 0.25)
    r4 = m["witnesses_in_sets"] / max(1, m["witnesses_released"])
    tgt("witnesses used by deletion-minimal sets", round(r4, 3), "< 0.33", (r4 < 0.33) if set_ws else None,
        "not applicable: no hypothesis has complete coverage" if not set_ws else "")
    if set_ws:
        r5 = 1 - m["crux_witnesses"] / max(1, len(set_ws))
        tgt("set witnesses eliminated by crux identification", round(r5, 3), ">= 0.50", r5 >= 0.5)
    r6 = m["set_witness_text_bytes"] / max(1, corpus_bytes)
    tgt("final witness text / corpus", round(r6, 5), "about 0.01", (r6 <= 0.02) if set_ws else None,
        "not applicable: no coverage sets" if not set_ws else "")
    tgt("FRDs per response (max)", m["frds_per_response_max"], "<= 4", m["frds_per_response_max"] <= 4)
    m["targets"] = t
    m["note"] = ("Targets come from 'Problems with the ACH architecture' and are design goals, not "
                 "demonstrated properties. Byte sizes are of the complete JSON databases.")
    return m


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #

def _load_all(ctx) -> dict:
    d = {}
    d["frame"] = ctx.frame
    d["units"] = {u["unit_id"]: u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])}
    d["witnesses"] = {w["witness_id"]: w for w in (ctx.load("witnesses", "05_released/witnesses.json", default=[]) or [])}
    d["held"] = ctx.load("witnesses", "04_repaired-or-held/held.json", default=[]) or []
    ret = ctx.load("frds", "05_validated/retained-frds.json", default=None)
    if ret is None:
        ret = ctx.load("frds", "05_validated/validated-frds.json", default=[]) or []
    from .frd import current_quote_audit, witness_quote_quarantine
    audit = current_quote_audit(ctx)
    d["vfrds"] = {v["vfrd_id"]: v for v in audit["records"]}
    d["quote_quarantine"] = witness_quote_quarantine(ctx, list(d["witnesses"].values()))
    d["questions"] = {q["qid"]: q for q in (ctx.load("discovery", "01_issued-questions/questions.json", default=[]) or [])}
    d["responses"] = {r["qid"]: r for r in (ctx.load("discovery", "02_query-responses/responses.json", default=[]) or [])}
    d["coverage"] = (ctx.load("coverage", "coverage.json", default={}) or {}).get("hypotheses", {})
    d["ledger"] = ctx.load("coverage", "premise-ledger.json", default={}) or {}
    d["crux"] = ctx.load("crux", "05_candidates/crux-candidates.json", default={}) or {}
    d["tests"] = ctx.load("crux", "03_portability-tests/tests.json", default=[]) or []
    from .matching import relations_index
    d["relations"] = list(relations_index(ctx).values())   # includes human decisions, if any
    from .matching import matching_progress
    d["match_summary"] = ctx.load("matching", "03_match-records/summary.json", default={}) or {}
    raw_relations = ctx.load("matching", "03_match-records/relations.json", default=[]) or []
    d["match_summary"].update(matching_progress(raw_relations))
    d["qualification"] = ctx.load("matching", "02_match-fixtures/qualification.json", default={}) or {}
    d["assessment"] = ctx.load("reports", "assessment.json", default={}) or {}
    d["closeout"] = ctx.load("discovery", "06_closeout/closeout.json", default={}) or {}
    d["stages"] = ctx.stage_state()
    d["retention"] = ctx.load("frds", "06_source-assignment-audit/retention.json", default={}) or {}
    d["transcoding"] = ctx.load("transcoding", "transcoded.json", default={}) or {}
    d["joint"] = ctx.load("matching", "03_match-records/joint-groups.json", default=[]) or []
    from .joint import incompatibility_records
    d["incompat"] = {"records": incompatibility_records(ctx)}
    d["constraint_kinds"] = dict((ctx.cfg.get("coverage") or {}).get("constraint_kinds") or {})
    # how each hypothesis was compiled into units; a run whose coverage stage predates the view
    # gets it built here from the same saved records
    req = ctx.load("coverage", "HYPOTHESIS-REQUIREMENTS.json", default=None)
    if not req:
        try:
            from .requirements import build_view
            from .util import read_text
            hp = ctx.p("frame", "header.md")
            req = build_view(ctx.frame, list(d["units"].values()), d["coverage"], d["ledger"],
                             read_text(hp) if hp.exists() else "", d["constraint_kinds"],
                             ctx.load("matching", "01_hypothesis-units/compilation.json", default={}) or {})
        except Exception:  # noqa: BLE001 - a reading aid
            req = {}
    d["requirements"] = req or {}
    from .reading_packet import quarantine_reader_data, stale_input_stages
    d["stale_prerequisites"] = stale_input_stages(ctx)
    return quarantine_reader_data(d)


def _study_phrase(ctx, d, wids) -> str:
    from . import studies
    return studies.phrase(studies.count([study_of(ctx, d, w) for w in wids]))


def _direct(c: dict) -> str:
    """'2 of 5 parts directly, 5 with a named transfer' - direct support and assumed support, apart."""
    n, cov = len(c.get("required_units", [])), c.get("units_covered", 0)
    strict = c.get("units_covered_strict", cov)
    return (f"{strict} of {n} required parts covered directly"
            + (f", {cov} with a named transfer" if cov != strict else "") + _assumed(c))


def _assumed(c: dict) -> str:
    """For a hypothesis covered only with assumptions: how many of each kind its first set makes."""
    s = (c.get("sets") or [{}])[0]
    con = len(s.get("contrary_assumed_not_to_transfer", []))
    if not con:
        return ""
    return (f"; its example set grants {len(s.get('assumptions', []))} transfer(s) for support and assumes "
            f"{con} contrary finding(s) do not transfer")


def _budget_note(r: dict) -> str:
    if not r or "within_budget" not in r:
        return ""
    if r["within_budget"]:
        return f"; within the {r.get('budget_pct')}% size budget"
    return (f"; **over the {r.get('budget_pct')}% size budget** ({r.get('validated_db_bytes_after', 0):,} of "
            f"{r.get('budget_bytes', 0):,} bytes) because at most {r.get('max_archivable', 0)} FRDs may be archived "
            f"(the top 80% are kept)")


def _skipped_requests(ctx) -> dict:
    """Queued requests the operator marked skipped, counted by role."""
    from .llm.queue_tools import queue_dir
    from .util import read_json as _rj
    qd = queue_dir(ctx.project_dir, ctx.cfg["providers"].get("queue", {}).get("dir", "queue"))
    out: dict = {}
    for f in sorted((qd / "done").glob("*.skip.json")) if (qd / "done").exists() else []:
        key = f.name[:-len(".skip.json")]
        rec = _rj(qd / "pending" / f"{key}.json", default=None) or {}
        role = rec.get("role", "?")
        out[role] = out.get(role, 0) + 1
    return out


def _held_reasons(held: list[dict]) -> list[tuple[str, int]]:
    """Held witnesses grouped by a short reason."""
    c: dict = {}
    for h in held:
        r = str(h.get("held_reason", "held"))
        if "skipped by the queue operator" in r:
            r = "not audited (the audit request was not answered)"
        elif "no usable audit answer" in r:
            r = "not audited (no usable audit answer)"
        else:
            r = r.split(" - ")[0]
        c[r] = c.get(r, 0) + 1
    return sorted(c.items(), key=lambda x: -x[1])


def study_of(ctx, d, wid: str) -> dict:
    """The study a witness's finding rests on (claimreg/studies.py).  Witnesses are never merged;
    this only says which of them are the same study told again."""
    from . import studies
    if "_studies" not in d:
        d["_studies"] = (studies.load_map(ctx), None)
        d["_studies"] = (d["_studies"][0], studies._citation_index(d["_studies"][0]))
    smap, index = d["_studies"]
    w = d["witnesses"].get(wid, {})
    v = d["vfrds"].get(w.get("vfrd_id")) or {"vfrd_id": w.get("vfrd_id"), "source_file": w.get("source_file")}
    return studies.attribute(v, smap, ctx.corpus, index)


def crux_groups(ctx, d) -> list[dict]:
    """Crux candidates grouped by underlying study: studies first, then secondary reports."""
    groups: dict = {}
    for c in d["crux"].get("candidates", []):
        st = study_of(ctx, d, c["witness_id"])
        own = st["role"] in ("direct", "restated")
        key = (st["study"], not own)
        g = groups.setdefault(key, {"study": st["study"], "unidentified_secondary": not own, "candidates": [],
                                    "restated_in": set(), "summarises": set()})
        g["candidates"].append(c)
        if st["role"] == "restated":
            g["restated_in"].add(st["via"])
        g["summarises"].update(st.get("summarises", []))
    out = sorted(groups.values(), key=lambda g: (g["unidentified_secondary"], -len(g["candidates"]), g["study"]))
    for g in out:
        g["restated_in"], g["summarises"] = sorted(g["restated_in"]), sorted(g["summarises"])
    return out


def _ladder_lines(ctx, frame) -> list[str]:
    """The frames scored for this run's axes, each with how many scorings its number rests on."""
    log = read_json(Path(ctx.project_dir) / "01_FRAME" / "FRAME-LADDER.json", default=[]) or []
    axes = {a["axis_id"] for a in frame.get("axes", [])}
    rows = [e for e in log if e.get("axis") in axes and e.get("vectors")]
    out = []
    for e in rows[-6:]:
        pref, vs = e.get("preferred"), e.get("vectors") or []
        each = ", ".join(str(v.get(pref, "?")) for v in vs)
        out.append(f"- Axis {e['axis']}, frame `{e.get('frame_key', '')}`, on {e.get('basis', '')} (run `{e.get('run', '')}`): "
                   f"{pref} {(e.get('mean') or {}).get(pref, '?')} of {e.get('gauge', '')} over {len(vs)} "
                   f"scoring{'s' if len(vs) != 1 else ''} ({each}) by {e.get('scored_by', 'a model not recorded')}; target {e.get('target', '')}; {e.get('standing', '')}")
    return out


def _lineage(d, wid) -> str:
    w = d["witnesses"].get(wid, {})
    v = d["vfrds"].get(w.get("vfrd_id"), {})
    q = d["questions"].get(w.get("qid"), {})
    quote = truncate_words(v.get("source_text", ""), 45)
    return (f"FRD `{w.get('vfrd_id', '?')}` · QID `{w.get('qid', '?')}` · source `{w.get('source_file', '?')}`"
            f" ({w.get('locator', '')})\n  - question: {truncate_words(q.get('text', ''), 35)}\n"
            f"  - source quote (checked against the file): \"{quote}\"")


# --------------------------------------------------------------------------- #
# evidence packets: a compact per-hypothesis reading of the witness registry
# (useful before, and independent of, complete coverage or crux results)
# --------------------------------------------------------------------------- #

_COMPLETE = ("EQUIVALENT", "WITNESS_ENTAILS_UNIT")
_PARTIAL = ("UNIT_ENTAILS_WITNESS", "PARTIALLY_COVERS")
_BASIS_RANK = {"HUMAN": 0, "AGREED": 1, "MODEL_ADJUDICATED": 2}


def evidence_packets(d: dict) -> list[dict]:
    """For every hypothesis: controlling claims, strongest objections, material
    qualifications and gaps, each tied to witnesses and their source passages."""
    by_h: dict = {}
    for r in d["relations"]:
        by_h.setdefault(r.get("hypothesis_id"), []).append(r)
    alloc = {}
    for ax, vec in ((d.get("assessment") or {}).get("allocations") or {}).items():
        alloc.update(vec or {})

    def wref(wid):
        w = d["witnesses"].get(wid, {})
        return {"witness_id": wid, "text": w.get("text", ""), "source_file": w.get("source_file", ""),
                "locator": w.get("locator", ""), "vfrd_id": w.get("vfrd_id", "")}

    def ranked(rows):
        return sorted(rows, key=lambda r: (_BASIS_RANK.get(r.get("basis"), 3), r["unit_id"], r["witness_id"]))

    def nearest(rows, unit_text, k=2):
        """The judged witnesses closest to a unit by word overlap, for a gap with no partial.

        This is a reading aid only: overlap is not a relation, and the line is labelled as such.
        It exists so that an uncovered part says what the nearest evidence says, instead of
        telling the reader that nothing in the registry is near it."""
        ut = set(tokens(unit_text))
        scored = []
        for r in rows:
            w = d["witnesses"].get(r["witness_id"], {})
            wt = set(tokens(w.get("text", "")))
            ov = len(ut & wt) / max(1, len(ut))
            if ov > 0:
                scored.append((ov, r, w))
        scored.sort(key=lambda x: (-x[0], x[1]["witness_id"]))
        return [{**wref(r["witness_id"]), "relation": r["final"], "basis": r.get("basis"),
                 "overlap": round(ov, 2)} for ov, r, w in scored[:k]]

    from .units import constraint_kind
    kinds = d.get("constraint_kinds") or {}

    def con(r, kind):
        """An objection row; one that holds only under a transfer of scope says so, as support does."""
        if r.get("gap_type") == "SCOPE":
            return {"kind": kind + " if the finding transfers", "conditional": True,
                    "transfer": r.get("gap") or "the finding transfers to the scope this part is about"}
        return {"kind": kind}

    out = []
    for ax in d["frame"]["axes"]:
        for h in ax["hypotheses"]:
            hid = h["id"]
            units = [u for u in d["units"].values() if u["hypothesis_id"] == hid and u.get("active")]
            rows = by_h.get(hid, [])
            rel_of = {}
            for r in rows:
                rel_of.setdefault(r["unit_id"], []).append(r)
            cov = d["coverage"].get(hid, {})
            pk = {"hypothesis_id": hid, "axis_id": ax["axis_id"], "approval": ax.get("approval", ""),
                  "title": h.get("title", ""), "statement": h.get("statement", ""),
                  "coverage_status": cov.get("status", "n/a"),
                  "required_covered": f"{cov.get('units_covered', 0)}/{len(cov.get('required_units', []))}",
                  "allocation": alloc.get(hid), "controlling": [], "objections": [], "qualifications": [],
                  "corroboration": [], "gaps": []}
            for u in sorted(units, key=lambda u: u["unit_id"]):
                rs = rel_of.get(u["unit_id"], [])
                full = ranked([r for r in rs if r["final"] in _COMPLETE])
                part = ranked([r for r in rs if r["final"] in _PARTIAL])
                contra = ranked([r for r in rs if r["final"] == "CONTRADICTS"])
                base = {"unit_id": u["unit_id"], "unit_type": u["type"], "unit_text": u["text"]}
                if u["type"] == "REQUIRED_SUPPORT":
                    if full:
                        pk["controlling"].append({**base, "witnesses": [
                            {**wref(r["witness_id"]), "relation": r["final"], "basis": r.get("basis")} for r in full[:2]],
                            "more": max(0, len(full) - 2)})
                    else:
                        pk["gaps"].append({**base, "partly": [
                            {**wref(r["witness_id"]), "relation": r["final"], "basis": r.get("basis")} for r in part[:2]],
                            "nearest": nearest(rs, u["text"]) if not part else []})
                    for r in contra[:2]:
                        pk["objections"].append({**base, **con(r, "contradicts a required part"), "rank": 0,
                                                 **wref(r["witness_id"]), "basis": r.get("basis"),
                                                 "trace": r.get("trace", "")})
                elif u["type"] == "ADVERSE_TEST":
                    for r in full[:2]:
                        pk["objections"].append({**base, "kind": "meets an adverse test", "rank": 1,
                                                 **wref(r["witness_id"]), "basis": r.get("basis"),
                                                 "trace": r.get("trace", "")})
                elif u["type"] == "CONTEXTUAL_CONSTRAINT":
                    boundary = constraint_kind(u, kinds) == "BOUNDARY"
                    hard = [r for r in contra if r.get("gap_type") != "SCOPE" and not boundary]
                    cond = [r for r in contra if r.get("gap_type") == "SCOPE" and not boundary]
                    pk["qualifications"].append({
                        **base, "boundary": boundary, "supported_by": [wref(r["witness_id"]) for r in full[:2]],
                        "contradicted_by": [wref(r["witness_id"]) for r in hard[:2]],
                        "contradicted_if_transferred": [{**wref(r["witness_id"]), "transfer": r.get("gap", "")}
                                                        for r in cond[:2]],
                        "outside_scope": [wref(r["witness_id"]) for r in contra[:2]] if boundary else []})
                elif u["type"] == "CORROBORATING_EXPECTATION":
                    if full or contra:
                        pk["corroboration"].append({**base, "met_by": [wref(r["witness_id"]) for r in full[:2]],
                                                    "contradicted_by": [wref(r["witness_id"]) for r in contra[:2]]})
                    for r in contra[:1]:
                        pk["objections"].append({**base, **con(r, "contradicts an expected corollary"), "rank": 2,
                                                 **wref(r["witness_id"]), "basis": r.get("basis"),
                                                 "trace": r.get("trace", "")})
            pk["objections"].sort(key=lambda o: (o["rank"], _BASIS_RANK.get(o.get("basis"), 3), o["unit_id"]))
            out.append(pk)
    return out


def render_packets(ctx, packets: list[dict]) -> str:
    def src(x):
        return f"`{x.get('source_file', '')}`" + (f" ({x['locator']})" if x.get("locator") else "")

    L = [f"# Evidence packets — {ctx.frame.get('title', 'investigation')}", "",
         f"Run `{ctx.run_id}` · generated {utcnow()}", "",
         "> One compact packet per hypothesis, read off the validated witness registry: what establishes each "
         "required part, the strongest evidence against, the conditions the hypothesis depends on, and what no "
         "witness establishes. Every witness traces to a validated FRD and a verbatim source quotation (open "
         "`report.html` and click the witness). Relations are the matching record's judgments "
         "(model or local engine, per the run's call log) unless marked HUMAN. "
         "**Best understood from this corpus and this run**; a listed witness is a faithful extract of its "
         "source, not a finding that the source is right.", ""]
    for pk in packets:
        al = f" · ACH_Eval allocation {pk['allocation']}" if pk.get("allocation") is not None else ""
        L += [f"## {pk['hypothesis_id']} — {pk['title']}", "",
              f"*Axis {pk['axis_id']} ({pk['approval'].replace('_', '-').lower()}) · coverage "
              f"{pk['coverage_status'].replace('_', ' ').lower()} · required parts established "
              f"{pk['required_covered']}{al}*", "",
              f"{truncate_words(pk['statement'], 60)}", ""]
        L.append("**Controlling claims** — witnesses that fully establish a required part")
        if not pk["controlling"]:
            L.append("- none")
        for c in pk["controlling"]:
            L.append(f"- `{c['unit_id']}` {truncate_words(c['unit_text'], 30)}")
            for w in c["witnesses"]:
                L.append(f"  - `{w['witness_id']}` [{w['relation']}, {w['basis']}]: {w['text']} — {src(w)}")
            if c.get("more"):
                L.append(f"  - *{c['more']} more in the registry*")
        L += ["", "**Strongest objections**"]
        if not pk["objections"]:
            L.append("- none found among the judged pairs")
        for o in pk["objections"][:5]:
            L.append(f"- `{o['witness_id']}` {o['kind']} `{o['unit_id']}` ({truncate_words(o['unit_text'], 22)}) "
                     f"[{o['basis']}]: {o['text']} — {src(o)}")
            if o.get("conditional"):
                L.append(f"  - counts against this if the finding transfers: {truncate_words(o['transfer'], 40)}")
        L += ["", "**Material qualifications** — conditions the hypothesis depends on"]
        if not pk["qualifications"]:
            L.append("- none stated")
        for q in pk["qualifications"]:
            sup = ", ".join(f"`{w['witness_id']}`" for w in q["supported_by"]) or "no witness"
            con = ", ".join(f"`{w['witness_id']}`" for w in q["contradicted_by"])
            if q.get("boundary"):
                out_ = ", ".join(f"`{w['witness_id']}`" for w in q["outside_scope"])
                L.append(f"- `{q['unit_id']}` *the hypothesis is about:* {truncate_words(q['unit_text'], 30)}"
                         + (f" — outside this hypothesis's scope: {out_}" if out_ else ""))
                continue
            L.append(f"- `{q['unit_id']}` {truncate_words(q['unit_text'], 30)} — supported by {sup}"
                     + (f"; contradicted by {con}" if con else ""))
            for w in q.get("contradicted_if_transferred", []):
                L.append(f"  - counts against this if the finding transfers: `{w['witness_id']}` "
                         f"({truncate_words(w['transfer'], 35)})")
        if pk["corroboration"]:
            L += ["", "**Expected corollaries**"]
            for c in pk["corroboration"]:
                met = ", ".join(f"`{w['witness_id']}`" for w in c["met_by"]) or "not met"
                con = ", ".join(f"`{w['witness_id']}`" for w in c["contradicted_by"])
                L.append(f"- `{c['unit_id']}` {truncate_words(c['unit_text'], 25)} — met by {met}"
                         + (f"; contradicted by {con}" if con else ""))
        L += ["", "**Gaps** — required parts no witness establishes"]
        if not pk["gaps"]:
            L.append("- none")
        for g in pk["gaps"]:
            L.append(f"- `{g['unit_id']}` {truncate_words(g['unit_text'], 30)}"
                     + ("" if (g["partly"] or g.get("nearest")) else " — no witness in the registry establishes it"))
            for w in g["partly"]:
                L.append(f"  - partly: `{w['witness_id']}` [{w['relation'].replace('_', ' ').lower()}, "
                         f"{w.get('basis', '')}] {truncate_words(w['text'], 35)} — {src(w)}")
            for w in g.get("nearest", []):
                L.append(f"  - nearest judged evidence, **not a match** (word overlap {w['overlap']:.2f}, "
                         f"relation {w['relation'].replace('_', ' ').lower()}): `{w['witness_id']}` "
                         f"{truncate_words(w['text'], 35)} — {src(w)}")
        L.append("")
    return "\n".join(L)


def build_report(ctx, metrics: dict, summary_text: str | None, stamp: bool = True,
                 summary_record: bool = False) -> str:
    """``stamp=False`` leaves out the generation time, so the text given to the summary model is
    identical on every rerun (and its cached answer is reused).  ``summary_record=True`` builds the
    record the summary model reads; reader-only details are left out of it."""
    d = _load_all(ctx)
    frame = d["frame"]
    L = []
    L.append(f"# Crux report — {frame.get('title', 'investigation')}")
    L.append("")
    L.append(f"Run `{ctx.run_id}`" + (f" · generated {utcnow()}" if stamp else "") + " · harness claimreg")
    L.append("")
    L.append("> Everything below is **best understood from this corpus and this run**. The protocol does "
             "not guarantee that every relevant item was extracted from the corpus, and a crux result does "
             "not establish a witness's truth, authority, independence or dispositive weight.")
    L.append("")
    reading = (ctx.load("reports", "reading-packets.json", default={}) or {}).get("packets", [])
    if d.get("stale_prerequisites"):
        L += ["**STALE INPUTS — INSPECTION ONLY:** " + ", ".join(d["stale_prerequisites"]) +
              ". Old quotations are shown for inspection; no current coverage, crux or assessment conclusion is claimed.", ""]
    if d.get("quote_quarantine"):
        L += ["**QUOTATION REVIEW REQUIRED:** " + str(len(d["quote_quarantine"])) +
              " witness(es) are quarantined because their parent quotations fail the current check or are missing. "
              "They are excluded from support and objections. Historical coverage, crux and assessment conclusions "
              "must be recomputed after repair; a missing current result is not a negative scientific finding.", ""]
    if reading:
        L += ["## Recommended reading", "",
              "Open [`READING-PACKET.md`](READING-PACKET.md) for the source quotations, one recommended valid "
              "reading set per completely covered hypothesis, and best-available quotations for incomplete "
              "hypotheses. Coverage presents support; it does not mean a hypothesis defeated its rivals.", ""]
        for packet in reading:
            L.append(f"- **{packet['hypothesis_id']}** — {packet['coverage_status']}; "
                     + (f"{len(packet['recommended'])} quotations in the recommended set" if packet["complete"]
                        else "partial reading; no complete valid set"))
        L.append("")
    if summary_text:
        L += ["## Analyst summary (generated from the run record; adds no evidence)", "", summary_text, ""]
    # pipeline table
    m = metrics
    L += ["## The run at a glance", "",
          "| Stage | Result |", "|---|---|",
          f"| Corpus | {len(ctx.corpus.filenames)} sources, {m['corpus_bytes']:,} bytes |",
          f"| Discovery | {len(d['questions'])} questions, {m['responses_usable']} usable answers "
          f"({d['closeout'].get('status', 'n/a')}) |",
          f"| FRDs | {m['frd_candidates']} candidates → {m['frds_retained']} retained READY"
          + _budget_note(d["retention"]) + " |",
          f"| Witnesses | {m['witnesses_released']} released, {len(d['held'])} held"
          + (f"; they rest on {m['studies_behind_witnesses']} studies" if m.get("studies_behind_witnesses") is not None
             else "") + " |",
          f"| Matching | {d['match_summary'].get('pairs_decided', 0)} pairs decided of "
          f"{d['match_summary'].get('pairs_planned', 0)} selected; "
          f"{d['match_summary'].get('pairs_with_any_judgment', 0)} got at least one pass "
          f"({d['match_summary'].get('agreed', 0)} agreed, {d['match_summary'].get('model_adjudicated', 0)} "
          f"model-adjudicated) |",
          f"| Coverage | " + "; ".join(f"{h}: {c['status'].replace('_', ' ').lower()} "
                                       f"({_direct(c)}, {len(c.get('sets', []))} sets)"
                                       for h, c in d["coverage"].items()) + " |",
          f"| Crux | {len(d['crux'].get('candidates', []))} candidates; "
          f"{len(d['crux'].get('diagnostic_witnesses', []))} diagnostic witnesses (extended review) |", ""]
    # how the hypotheses were compiled: the short form, before any coverage or crux result
    rq = (d.get("requirements") or {}).get("hypotheses", {})
    if rq:
        L += ["## How each hypothesis was compiled", "",
              "Coverage and the crux tests are run against the units each hypothesis was compiled into, not "
              "against its sentences. `08_COVERAGE/HYPOTHESIS-REQUIREMENTS.md` shows the compilation sentence by "
              "sentence; read it before the results below.", ""]
        for ax in frame["axes"]:
            for h in ax["hypotheses"]:
                v = rq.get(h["id"])
                if not v:
                    continue
                c = v["counts"]
                un = v["unmapped_sentences"]
                off = v["diagnostics"].get("required_units_anchored_only_on_corroboration_or_falsification_text", [])
                L.append(f"- **{h['id']}** - {c['REQUIRED_SUPPORT']} required, {c['CONTEXTUAL_CONSTRAINT']} "
                         f"constraint, {c['ADVERSE_TEST']} adverse-test, {c['CORROBORATING_EXPECTATION']} expected, "
                         f"{c['EVALUATIVE_JUDGMENT']} evaluative unit(s) from {len(v['sentences'])} sentences; "
                         + (f"{len(un)} sentence(s) have no unit and are checked by nothing "
                            f"({', '.join(map(str, un))})" if un else "every sentence has a unit")
                         + (f"; {len(off)} required unit(s) are anchored only on corroboration or falsification "
                            "text" if off else "") + ".")
        L.append("")
    # premise ledger: where each required part stands
    led = d.get("ledger", {}).get("hypotheses", {})
    if led:
        name = {"ESTABLISHED": "established", "CONTESTED": "contested", "SUPPORTED_WITH_ASSUMPTION":
                "supported if a transfer is granted", "PARTIAL_ONLY": "partly supported",
                "CONTRADICTED": "contradicted", "UNADDRESSED": "not addressed",
                "CONTESTED_IF_TRANSFERRED": "established, contested only if a finding transfers",
                "CONTRADICTED_IF_TRANSFERRED": "contradicted only if a finding transfers"}
        L += ["## What each hypothesis rests on", "",
              "Each hypothesis is broken into required parts that one published finding could establish. "
              "`08_COVERAGE/PREMISE-LEDGER.md` lists every part with its witnesses; this is the short form.", ""]
        for ax in frame["axes"]:
            for h in ax["hypotheses"]:
                rows = [r for r in led.get(h["id"], []) if r["type"] == "REQUIRED_SUPPORT"]
                cov = d["coverage"].get(h["id"], {})
                if not rows:
                    L.append(f"- **{h['id']}** - no finding-sized requirement"
                             + (": a judgment about the state of the evidence, which stands to the extent its "
                                "rivals' parts stay open." if cov.get("residual") else "."))
                    continue
                counts = {}
                for r in rows:
                    counts[r["status"]] = counts.get(r["status"], 0) + 1
                L.append(f"- **{h['id']}** - {cov.get('status', 'n/a').replace('_', ' ').lower()}: "
                         + ", ".join(f"{n} {name[s]}" for s, n in counts.items()))
                for r in rows:
                    if r["status"] == "ESTABLISHED":
                        continue
                    extra = ""
                    if r["status"] == "CONTESTED":
                        extra = (f" (for: {', '.join('`' + w + '`' for w in r['established_by'][:2])}; "
                                 f"against: {', '.join('`' + w + '`' for w in r['contradicted_by'][:2])})")
                    elif r["status"] == "SUPPORTED_WITH_ASSUMPTION" and r["assumed_from"]:
                        a = r["assumed_from"][0]
                        extra = f" (`{a['witness_id']}`, if: {truncate_words(a['assumption'], 22)})"
                    elif r["status"] == "CONTRADICTED":
                        extra = f" (against: {', '.join('`' + w + '`' for w in r['contradicted_by'][:2])})"
                    elif r["status"] in ("CONTESTED_IF_TRANSFERRED", "CONTRADICTED_IF_TRANSFERRED"):
                        a = r["contradicted_if_transferred"][0]
                        extra = (f" (against, if the finding transfers: `{a['witness_id']}`: "
                                 f"{truncate_words(a['transfer'], 22)})")
                    L.append(f"  - {name[r['status']]} `{r['unit_id']}`: {truncate_words(r['text'], 28)}{extra}")
        L.append("")
    # crux candidates
    L += ["## Crux candidates", ""]
    cands = d["crux"].get("candidates", [])
    if not cands:
        L += ["No witness qualified as a crux candidate against any rival. A crux candidate must belong to a "
              "deletion-minimal coverage set of its home hypothesis; see the coverage section for which "
              "hypotheses reached complete coverage and which required parts remain uncovered.", ""]
    groups = crux_groups(ctx, d) if cands else []
    if cands:
        cond = [c for c in cands if c.get("defeats_only_with_assumptions")]
        homes = sorted({c["home"] for c in cands} | {r for c in cands for r in c["defeats"]})
        L += [f"{len(cands)} candidate witness{'es' if len(cands) != 1 else ''} from "
              f"{len({d['witnesses'].get(c['witness_id'], {}).get('source_file') for c in cands})} source file(s): "
              f"{_study_phrase(ctx, d, [c['witness_id'] for c in cands])}. Witnesses of one study are one study "
              "told more than once, not independent support. Which finding is which study is in "
              "`01_FRAME/STUDY-MAP.md`; it is worked out from file names, titles, provenance labels and "
              "author-year citations, and can be corrected there. Study identity is shown beside these results; "
              "it changes no coverage set, no crux test and no score, which are decided from the text alone."
              + (f" {len(cond)} of the {len(cands)} defeat a rival only if a finding transfers to the scope the "
                 "rival's part is about; the transfer is named under each." if cond else ""), "",
              "Coverage behind these results: " + "; ".join(
                  f"{h} {_direct(d['coverage'].get(h, {}))}" for h in homes if d["coverage"].get(h)) + ".", ""]
    shown = 0
    for g in groups:
        label = (f"`{g['study']}`" + ((" (a summary of " + ", ".join(f"`{x}`" for x in g["summarises"]) + "; not a "
                                       "study of its own)") if g["unidentified_secondary"] and g["summarises"] else
                                      " (a secondary report; the original study is not identified)"
                                      if g["unidentified_secondary"] else "")
                 + (f", also as restated in {', '.join('`' + x + '`' for x in g['restated_in'])}"
                    if g["restated_in"] else ""))
        L += [f"### Study {label} — {len(g['candidates'])} candidate witness"
              f"{'es' if len(g['candidates']) != 1 else ''}", ""]
        for k, c in enumerate(g["candidates"]):
            w = d["witnesses"].get(c["witness_id"], {})
            if k or shown >= 12:
                # the same study again: named, with its text, without repeating the test detail
                L.append(f"- also `{c['witness_id']}` (defeats {', '.join(c['defeats'])}): "
                         f"{truncate_words(w.get('text', ''), 30)}")
                continue
            shown += 1
            L += [f"**{c['witness_id']}** — home {c['home']}, defeats {', '.join(c['defeats'])}"
                  + (" (home coverage depends on named assumptions)"
                     if c.get("home_coverage") == "COMPLETE_WITH_ASSUMPTIONS" else ""), "",
                  f"> {w.get('text', '')}", ""]
            for r in c["defeats"]:
                t = next((x for x in d["tests"] if x["witness_id"] == c["witness_id"] and x["rival"] == r), None)
                if not t:
                    continue
                hits = t["t1_certificate"].get("conflicting_rule_bundle", [])
                for h in hits[:3]:
                    u = d["units"].get(h["unit_id"], {})
                    L.append(f"- **vs {r}** — T1 FAIL: conflicts with `{h['unit_id']}` ({h['unit_group']}): "
                             f"\"{truncate_words(u.get('text', ''), 40)}\" — trace: {truncate_words(h.get('trace', ''), 45)} "
                             f"[{h.get('basis', '')}]")
                t2 = t["t2_certificate"]
                forb = [x["unit_id"] for x in t2.get("required_units_forbidden", [])]
                blk = [x["unit_id"] for x in t2.get("required_units_blocked_by_incompatibility", [])]
                L.append(f"  - T2 FAIL: required units forbidden {forb or 'none'}; blocked by incompatibility "
                         f"{blk or 'none'}" + ("; no arrangement of the rival's remaining options is valid"
                                              if t2.get("no_joint_arrangement") else ""))
                for asm in (c.get("assumptions") or {}).get(r, [])[:3]:
                    L.append(f"  - **only if** (`{asm['unit_id']}`): {truncate_words(asm['assumption'], 35)}")
            L += ["", "- Lineage: " + _lineage(d, c["witness_id"]), ""]
        L.append("")
    # coverage
    L += ["## Coverage of each hypothesis", ""]
    for ax in frame["axes"]:
        L.append(f"**Axis {ax['axis_id']}** ({ax.get('approval', 'UNKNOWN').replace('_', '-').lower()}): "
                 f"{truncate_words(ax.get('question', ''), 40)}")
        L.append("")
        for h in ax["hypotheses"]:
            c = d["coverage"].get(h["id"], {})
            L.append(f"- **{h['id']}** — {c.get('status', 'n/a')}; required units covered "
                     f"{c.get('units_covered', 0)}/{len(c.get('required_units', []))}; "
                     f"{len(c.get('sets', []))} deletion-minimal set(s) [{c.get('search_status', '')}]")
            for uid in c.get("required_units", []):
                opts = c.get("options", {}).get(uid)
                if not opts:
                    L.append(f"  - uncovered `{uid}`: {truncate_words(d['units'].get(uid, {}).get('text', ''), 35)}")
                elif not summary_record:
                    basis = {(r["witness_id"], r["unit_id"]): r.get("basis", "") for r in d["relations"]}
                    ws = ", ".join(" + ".join(f"`{w}`" for w in o["witnesses"])
                                   + (f" [{basis.get((o['witnesses'][0], uid), 'joint group')}]"
                                      if len(o["witnesses"]) == 1 else " [joint group]") for o in opts[:3])
                    L.append(f"  - covered `{uid}` by {ws}"
                             + (f" and {len(opts) - 3} more" if len(opts) > 3 else ""))
            if c.get("sets"):
                s = c["sets"][0]
                L.append(f"  - example set `{s['set_id']}`: " + ", ".join(f"`{w}`" for w in s["witnesses"]))
                sup, con_ = s.get("assumptions", []), s.get("contrary_assumed_not_to_transfer", [])
                if con_:
                    L.append(f"    - this set relies on {len(sup)} transfer(s) granted for support and {len(con_)} "
                             "contrary finding(s) assumed not to transfer:")
                for a in sup[:4]:
                    L.append(f"    - assumes for `{a['unit_id']}` (from `{a['witness_id']}`): "
                             f"{truncate_words(a['assumption'], 30)}")
                for a in con_[:4]:
                    L.append(f"    - assumes the contrary finding of `{a['witness_id']}` against "
                             f"`{a['constraint_id']}` does not transfer: {truncate_words(a['transfer'], 30)}")
                for a in s.get("transfer_conflicts", [])[:4]:
                    L.append(f"    - **transfer conflict, for a reader to judge:** `{a['witness_id']}` is granted a "
                             f"transfer to cover `{a['unit_id']}` ({truncate_words(a['support_transfer'], 22)}) and "
                             "denied one against " + ", ".join(
                                 f"`{x['constraint_id']}` ({truncate_words(x['transfer'], 22)})" for x in a["contrary"]))
            for a in [x for x in c.get("transfer_conflicts", []) if not x.get("option_offered")][:4]:
                L.append(f"  - not offered (TRANSFER_CONFLICT): `{a['witness_id']}` could cover `{a['unit_id']}` only "
                         "under a transfer of scope, and its contrary finding against "
                         + ", ".join(f"`{x['constraint_id']}`" for x in a["contrary"])
                         + " would transfer with it")
            for w, cs in sorted((c.get("outside_scope") or {}).items())[:4]:
                L.append(f"  - outside this hypothesis's scope: `{w}` (against the boundary "
                         + ", ".join(f"`{x}`" for x in cs) + "); not an objection")
            ev = [u for u in d["units"].values() if u["hypothesis_id"] == h["id"] and u["type"] == "EVALUATIVE_JUDGMENT"]
            if ev:
                L.append(f"  - evaluative judgments left to the analyst: " +
                         "; ".join(truncate_words(u["text"], 18) for u in ev[:3]))
        L.append("")
    # diagnostic
    diag = d["crux"].get("diagnostic_witnesses", [])
    if diag:
        L += ["## Diagnostic witnesses (extended review, spec Route B — not crux candidates)", "",
              "These witnesses fully cover at least one required part of a hypothesis that lacks complete "
              "coverage, and fail both portability tests against a rival. They show where the evidence "
              "discriminates even though no complete coverage set exists.", ""]
        seen = set()
        for x in diag:
            if len(seen) >= int(ctx.cfg["crux"].get("diagnostic_top_n", 15)):
                break
            key = (x["witness_id"], x["rival"])
            if key in seen:
                continue
            seen.add(key)
            w = d["witnesses"].get(x["witness_id"], {})
            hits = x["t1_certificate"].get("conflicting_rule_bundle", [])
            L.append(f"- `{x['witness_id']}` (supports {x['home']}; conflicts with {x['rival']} unit "
                     f"{', '.join(h['unit_id'] for h in hits[:2])}): {truncate_words(w.get('text', ''), 45)}")
        L.append("")
    # assessment
    a = d["assessment"]
    if a.get("allocations"):
        L += ["## Final assessment (ACH_Eval on the validated witness registry)", "",
              "Uncalibrated working judgments, not probabilities; they answer a different question from "
              "crux identification.", ""]
        for ax, vec in a["allocations"].items():
            L.append(f"- Axis {ax}: " + ", ".join(f"{k} {v}/{a.get('gauge', '')}" for k, v in vec.items())
                     + (f" — basis/confidence: {a.get('basis_confidence', {}).get(ax, '')}" if a.get("basis_confidence") else ""))
            for drv in (a.get("drivers", {}) or {}).get(ax, [])[:3]:
                L.append(f"  - driver: {truncate_words(str(drv), 40)}")
            if (a.get("strongest_objection") or {}).get(ax):
                L.append(f"  - strongest objection: {truncate_words(a['strongest_objection'][ax], 45)}")
            sr = a.get("second_reading") or {}
            if (sr.get("allocations") or {}).get(ax):
                L.append(f"  - second reader ({sr.get('model', '')}): "
                         + ", ".join(f"{k} {v}/{a.get('gauge', '')}" for k, v in sr["allocations"][ax].items())
                         + f" — the two readers differ by up to {sr.get('difference_from_first', {}).get(ax, '?')} "
                           f"units (first reader: {(a.get('models') or {}).get(ax, 'not recorded')}). Neither is the "
                           "correct one; the gap is how much the reader matters.")
            au = ((a.get("study_identity") or {}).get("driver_audit") or {}).get(ax) or {}
            for rpt in au.get("one_study_cited_as_several_drivers", [])[:3]:
                L.append(f"  - note: {rpt.get('drivers') or len(rpt['rows'])} drivers"
                         + (f" for {rpt['favors']}" if rpt.get("favors") else "")
                         + f" rest on one study (`{rpt['study']}`)"
                         + (": " + ", ".join(f"`{w}`" for w in rpt["rows"][:4]) if rpt["rows"] else ""))
            if au and au.get("drivers") and au.get("checked") is False:
                L.append("  - note: the drivers name no row and no study, so whether one study was counted more "
                         "than once could not be checked.")
            elif au.get("checked") and not au.get("one_study_cited_as_several_drivers"):
                L.append(f"  - the drivers rest on {au['effective_studies']} different "
                         f"stud{'y' if au['effective_studies'] == 1 else 'ies'}; none is cited as more than one driver"
                         + (f" ({len(au['drivers_naming_no_row_or_study'])} driver(s) name no row or study)"
                            if au.get("drivers_naming_no_row_or_study") else "") + ".")
        if a.get("second_reader_note"):
            L.append(f"- One reader: {a['second_reader_note']}")
        L.append("")
    elif a.get("skipped"):
        L += ["## Final assessment", "",
              f"Skipped: {a.get('reason', 'disabled by run configuration')}. No current allocation is reported.", ""]
    lad = _ladder_lines(ctx, frame) if not summary_record else []
    if a.get("skipped"):
        lad = [line for line in lad if f"`{ctx.run_id}`" not in line]
    if lad:
        L += ["## Frames scored", "",
              "Every frame scored for these axes (`01_FRAME/FRAME-LADDER.md`). A mean over one scoring and a "
              "mean over three are not the same strength of reading.", ""] + lad + [""]
    # metrics
    L += ["## Compression against the Problems-note targets", "", "| Metric | Value | Target | Met |",
          "|---|---|---|---|"]
    for t in metrics["targets"]:
        met = "n/a" if t["met"] is None else ("yes" if t["met"] else "no")
        L.append(f"| {t['metric']} | {t['value']} | {t['target']} | {met} |")
    L.append("")
    # limitations
    q = d["qualification"]
    ms = d["match_summary"]
    lim = [
        f"Engines that answered calls in this run: {', '.join(providers_used(ctx)) or 'not recorded'} "
        f"(see `00_RUN-CONTROL/model-and-human-decisions/llm-calls.jsonl`). A local engine judges by "
        f"explicit lexical and structural rules, not model understanding; every relation is labelled "
        f"with its basis and can be overruled.",
        f"Semantic matching is judged by the configured matcher. {ms.get('agreed', 0)} relations were approved "
        f"by agreement of two independent passes; {ms.get('model_adjudicated', 0)} disagreements were settled "
        f"by a third independent context (not a human), which may only choose one of the two passes' answers; "
        f"{ms.get('disputed_abstain', 0)} remain ABSTAIN"
        + (f"; {ms.get('held_unqualified_matcher')} relations the adjudicator would have approved are held as "
           f"ABSTAIN because the matcher failed a qualification pattern" if ms.get('held_unqualified_matcher') else "")
        + (f"; {ms.get('contradictions_conditional_on_scope')} contradictions hold only if a finding transfers "
           f"to the unit's scope" if ms.get('contradictions_conditional_on_scope') else "")
        + (f"; {ms.get('missing_both_passes')} pairs got no judgment from either pass"
           if ms.get('missing_both_passes') else "")
        + ((f"; {ms.get('one_pass_only')} pairs were judged by one pass only (the other pass gave no judgment, "
            f"also when asked again) and count as ABSTAIN until a human confirms them"
            if ctx.cfg['matching'].get('one_pass_policy', 'abstain') != 'accept' else
            f"; {ms.get('one_pass_only')} pairs were judged by ONE pass only (the other pass's batch was not "
            f"answered); under the declared one_pass_policy=accept their single judgment is used and labelled "
            f"ONE_PASS_ONLY wherever it appears") if ms.get('one_pass_only') else "")
        + (f"; {sum(1 for r in d['relations'] if r.get('basis') == 'HUMAN')} relations were set by a human reviewer"
           if any(r.get('basis') == 'HUMAN' for r in d['relations']) else "") + ".",
        f"{ms.get('pairs_not_assessed_prefilter', 0)} witness-unit pairs were outside the selected shortlist and "
        f"were not judged, so they do not establish absence of support; missed matches are a source of false cruxes "
        f"(spec 29.1). Every witness "
        f"used in crux testing was judged against every rival unit.",
        f"Matcher qualification: pass A {q.get('pass_a_correct', '?')}/{q.get('fixtures', '?')}, pass B "
        f"{q.get('pass_b_correct', '?')}/{q.get('fixtures', '?')} fixtures; unqualified patterns: "
        f"{', '.join(q.get('unqualified_patterns', [])) or 'none'}.",
        f"Language layer: {d['transcoding'].get('mode', 'off')}"
        + (" (identity transcoder: matching used raw witness and unit text)." if d['transcoding'].get('mode', 'off') == 'off'
           else f"; {sum(1 for i in d['transcoding'].get('items', []) if i.get('status') == 'REVIEW')} items withheld as REVIEW."
           + (lambda ws: (f" Questions were transcoded before the witnesses were built: "
                          f"{sum(1 for w in ws if w.get('question_form') == 'transcoded')} released witnesses were "
                          f"built from a transcoded question and "
                          f"{sum(1 for w in ws if w.get('question_form') == 'raw')} from the raw question, because "
                          "its transcoding did not pass (a declared variant).")
              if any(w.get("question_form") for w in ws) else "")(list(d["witnesses"].values()))),
        f"Witness ceiling: {ctx.cfg['witness']['raw_ceiling']} words, with "
        f"{sum(1 for w in d['witnesses'].values() if w.get('ceiling_exception'))} recorded per-witness "
        f"exceptions up to {ctx.cfg['witness']['exception_ceiling']} words; {len(d['held'])} witnesses held"
        + (" (" + "; ".join(f"{n} {why}" for why, n in _held_reasons(d['held'])) + ")" if d['held'] else "") + ".",
        "Incompatibility approval uses the harness definition (two passes agree on same-quantity conflict or "
        f"opposite polarity at the same scope): {sum(1 for r in d['incompat'].get('records', []) if r.get('approved'))} approved.",
        "Coverage units are an internal representation derived by the configured engine from the "
        "human-written hypotheses; each unit's anchor quotation was checked verbatim against the frozen text.",
    ]
    for ax in frame["axes"]:
        if ax.get("approval") == "TEST_ONLY":
            lim.append(f"Axis {ax['axis_id']} is marked TEST-ONLY in the header (not human-approved).")
    imported = [k for k, v in d["stages"].items() if str(v.get("status")) == "imported"]
    if imported:
        lim.append("Stages imported from an earlier run rather than executed here: " + ", ".join(imported) + ".")
    if not summary_record:
        from .matching import rejected_human_decisions
        rej = rejected_human_decisions(ctx)
        if rej:
            lim.append(f"{len(rej)} human relation decision(s) were ignored because they name a witness or unit "
                       f"this run does not have: " + "; ".join(f"{r['witness_id']} x {r['unit_id']} "
                                                                f"({r['rejected_because']})" for r in rej[:5]) + ".")
        sk = _skipped_requests(ctx)
        if sk:
            lim.append(f"{sum(sk.values())} queued model requests were never answered and were marked skipped "
                       f"(by role: " + ", ".join(f"{k} {v}" for k, v in sorted(sk.items())) + "). Each counts as a "
                       "failed call: nothing was invented in its place. Reasons are in the project's "
                       "`queue/done/*.skip.json` files and `queue/OPERATOR-NOTES.md`.")
    L += ["## Limitations and disclosures", ""] + [f"- {x}" for x in lim] + [""]
    L += ["## Audit trail", "",
          "- `EVIDENCE-PACKETS.md` in this folder: per hypothesis, the controlling claims, strongest objections, "
          "material qualifications and gaps, each tied to witnesses and source files.",
          "- `report.html` in this folder: click any crux or witness to see its FRD, the verbatim source quote, "
          "the producing question and the Archivist answer.",
          "- Machine records: `07_MATCHING/03_match-records/relations.json`, `08_COVERAGE/coverage.json`, "
          "`09_CRUX/03_portability-tests/tests.json`, `00_RUN-CONTROL/model-and-human-decisions/llm-calls.jsonl`.",
          "- Every model call's exact prompt and answer is in the project's `cache/llm` folder, keyed by the "
          "call log.", ""]
    text = "\n".join(L)
    maxw = int(ctx.cfg["report"].get("max_words", 3900))
    toks = list(re.finditer(r"\S+", text))
    if len(toks) > maxw - 15:                     # leave room for the truncation note itself
        text = (text[:toks[maxw - 16].end()]
                + "\n\n*(Report truncated at the word limit; see the JSON records.)*\n")
    return text


def _html(ctx, d, report_md: str, metrics: dict) -> str:
    def slim_v(v):
        return {k: v.get(k) for k in ("vfrd_id", "frd_id", "qid", "source_file", "citation", "claim",
                                      "source_text", "verdict", "verdict_explanation", "quote_check",
                                      "evidence_label")}
    rel = [r for r in d["relations"] if r.get("final") not in ("NO_SEMANTIC_RELATION",)]
    data = {
        "run": ctx.run_id, "frame": d["frame"], "units": list(d["units"].values()),
        "witnesses": list(d["witnesses"].values()), "held": d["held"],
        "vfrds": [slim_v(v) for v in d["vfrds"].values()],
        "questions": [{k: q.get(k) for k in ("qid", "round", "text", "sources_as_sent", "status")}
                      for q in d["questions"].values()],
        "responses": [{"qid": r["qid"], "usable": r.get("usable"), "cited": r.get("cited_sources", []),
                       "text": r.get("text", "")} for r in d["responses"].values()],
        "coverage": d["coverage"], "crux": d["crux"], "relations": rel,
        "tests": [t for t in d["tests"] if t.get("tests_failed")], "metrics": metrics,
        "assessment": d["assessment"], "report": report_md, "packets": d.get("packets", []),
        "reading_packets": (ctx.load("reports", "reading-packets.json", default={}) or {}).get("packets", []),
        "requirements": (d.get("requirements") or {}).get("hypotheses", {}),
    }
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return HTML_TEMPLATE.replace("__TITLE__", html.escape(d["frame"].get("title", "Claim Registry run"))) \
        .replace("__DATA__", payload)


def report_stage(ctx) -> dict:
    metrics = compute_metrics(ctx)
    ctx.save("reports", "metrics.json", metrics, "metrics")
    from .reading_packet import write_reading_packet
    reading_summary = write_reading_packet(ctx)
    summary_text = None
    from .reading_packet import stale_input_stages
    from .frd import current_quote_audit
    inspection_only = bool(stale_input_stages(ctx) or current_quote_audit(ctx)["failed"])
    if ctx.cfg["report"].get("llm_summary", True) and not inspection_only:
        d = _load_all(ctx)
        record = build_report(ctx, metrics, None, stamp=False, summary_record=True)
        system, user, _ = ctx.prompts.render("report_summary.md", MAX_WORDS=350, RECORD=truncate_words(record, 3500))
        from .llm.base import ProviderError
        try:
            res = ctx.llm.call(LLMRequest(role="reporter", system=system, user=user, tag="report-summary",
                                          meta={"record": record, "metrics": metrics,
                                                "coverage": d["coverage"],
                                                "quest": (ctx.stage_state().get("quest", {}) or {}).get(
                                                    "summary", {}),
                                                "crux": {"candidates": len((d["crux"] or {}).get(
                                                    "candidates", []))}}))
        except ProviderError as e:
            # The analyst summary is optional. A missing replay cache or provider outage must
            # not prevent the deterministic report and reading packet from being produced.
            ctx.log(f"   report: optional analyst summary unavailable ({e})")
            res = None
        if res is not None and isinstance(res.parsed, dict):
            summary_text = str(res.parsed.get("summary", "")).strip() or None
    md = build_report(ctx, metrics, summary_text)
    atomic_write_text(ctx.p("reports", "CRUX-REPORT.md"), md)
    ctx.register(ctx.p("reports", "CRUX-REPORT.md"), "crux-report")
    d = _load_all(ctx)
    packets = evidence_packets(d)
    ctx.save("reports", "evidence-packets.json", packets, "evidence-packets")
    atomic_write_text(ctx.p("reports", "EVIDENCE-PACKETS.md"), render_packets(ctx, packets))
    ctx.register(ctx.p("reports", "EVIDENCE-PACKETS.md"), "evidence-packets-md")
    d["packets"] = packets
    atomic_write_text(ctx.p("reports", "report.html"), _html(ctx, d, md, metrics))
    ctx.register(ctx.p("reports", "report.html"), "audit-browser")
    return {"report_words": word_count(md), "crux_candidates": len(d["crux"].get("candidates", [])),
            "reading_packet": reading_summary}


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ — Claim Registry audit browser</title>
<style>
:root{--bg:#fbfaf7;--fg:#1d1d1b;--mut:#6b6a66;--line:#dedbd3;--acc:#7a3e12;--card:#fff;--ok:#2f6b3a;--bad:#9b2c2c;--warn:#8a6d1a}
@media (prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecebe6;--mut:#a3a199;--line:#33322e;--acc:#e0a46b;--card:#1f1e1b;--ok:#7fc28d;--bad:#e58b8b;--warn:#d9bd62}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 Georgia,'Iowan Old Style',serif}
header{padding:20px 24px;border-bottom:1px solid var(--line)}h1{font-size:22px;margin:0 0 4px}small,.mut{color:var(--mut)}
nav{display:flex;gap:4px;flex-wrap:wrap;padding:8px 24px;border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--bg)}
nav button{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--fg);padding:5px 12px;border-radius:14px;cursor:pointer}
nav button.on{background:var(--acc);color:var(--bg);border-color:var(--acc)}
main{padding:16px 24px;max-width:1100px}.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:10px 0}
.k{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12.5px}.tag{display:inline-block;font:12px ui-monospace,monospace;padding:1px 6px;border-radius:9px;border:1px solid var(--line);margin-right:4px}
.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}a{color:var(--acc);cursor:pointer;text-decoration:underline}
blockquote{margin:6px 0;padding:4px 10px;border-left:3px solid var(--acc);background:rgba(127,127,127,.06)}
pre{white-space:pre-wrap;font:13px/1.45 ui-monospace,Menlo,Consolas,monospace;background:rgba(127,127,127,.07);padding:10px;border-radius:6px;max-height:420px;overflow:auto}
input{font:inherit;padding:6px 10px;width:100%;max-width:420px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--fg)}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid var(--line);padding:4px 6px;text-align:left;vertical-align:top;font-size:14px}
#detail{position:fixed;right:0;top:0;bottom:0;width:min(560px,100%);background:var(--bg);border-left:1px solid var(--line);overflow:auto;padding:16px;display:none;box-shadow:-6px 0 18px rgba(0,0,0,.15)}
#detail .x{float:right;cursor:pointer;font-size:20px}
</style></head><body>
<header><h1>__TITLE__</h1><small id="sub"></small></header>
<nav id="nav"></nav><main id="main"></main><div id="detail"><span class="x" onclick="hide()">×</span><div id="dbody"></div></div>
<script>
const D=__DATA__;const REPORT=D.report||'';
const W=Object.fromEntries(D.witnesses.concat(D.held).map(w=>[w.witness_id,w]));const V=Object.fromEntries(D.vfrds.map(v=>[v.vfrd_id,v]));
const Q=Object.fromEntries(D.questions.map(q=>[q.qid,q]));const R=Object.fromEntries(D.responses.map(r=>[r.qid,r]));const U=Object.fromEntries(D.units.map(u=>[u.unit_id,u]));
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
document.getElementById('sub').textContent=`Run ${D.run} · ${D.witnesses.length} released witnesses · ${D.vfrds.length} validated FRDs · ${D.questions.length} questions`;
const tabs={Report:showReport,Reading:showReading,Requirements:showReq,Evidence:showP,Cruxes:showCrux,Coverage:showCov,Witnesses:showW,FRDs:showF,Questions:showQ,Metrics:showM};
const nav=document.getElementById('nav');for(const t in tabs){const b=document.createElement('button');b.textContent=t;b.onclick=()=>{[...nav.children].forEach(x=>x.classList.remove('on'));b.classList.add('on');tabs[t]()};nav.appendChild(b)}nav.children[0].click();
function M(h){document.getElementById('main').innerHTML=h}
function hide(){document.getElementById('detail').style.display='none'}
function detail(h){document.getElementById('dbody').innerHTML=h;document.getElementById('detail').style.display='block'}
function wl(id){return `<a onclick="openW('${id}')" class="k">${esc(id)}</a>`}
function showReport(){M(`<div class="card"><pre>${esc(REPORT)}</pre></div>`)}
function progressText(m){m=m||{};return `${m.pairs_decided||0} decided of ${m.pairs_planned||0} selected pairs; ${m.pairs_missing_both||0} not judged by either pass; ${m.pairs_one_pass||0} one-pass only; ${m.pairs_review||0} awaiting review; ${m.pairs_excluded_quotation||0} quotation-quarantined (overlaps other counts); ${m.pairs_not_selected||0} additional eligible pairs not selected. Selected pairs are not an exhaustive corpus search.`}
function showReading(){M((D.reading_packets||[]).map(p=>`<div class="card"><h2>${esc(p.hypothesis_id)} — ${esc(p.title)}</h2><p class="mut">${esc(p.coverage_status.replaceAll('_',' '))} · ${p.complete?'complete reading set':'partial reading'}</p><p>${esc(p.recommendation_reason)}</p>${Object.keys(p.quote_quarantine||{}).length?`<p class="warn"><b>Quotation review required:</b> ${Object.entries(p.quote_quarantine).map(([w,q])=>esc(w+' / '+q.vfrd_id+': '+q.reason)).join(' | ')}</p>`:''}${(p.stale_prerequisites||[]).length?`<p class="warn"><b>STALE INPUTS — INSPECTION ONLY:</b> ${p.stale_prerequisites.map(esc).join(', ')}</p>`:''}${p.recommended.map(w=>`<blockquote>${esc(w.source_quote||w.text)}</blockquote><small class="mut">${esc(w.source_file)} · ${esc(w.locator)}</small>`).join('')}${(p.assumptions.length||p.contrary_assumed_not_to_transfer.length)?`<p class="warn"><b>Complete only with named assumptions:</b> ${p.assumptions.map(a=>esc(a.assumption)).concat(p.contrary_assumed_not_to_transfer.map(a=>esc(a.transfer))).join(' | ')}</p>`:''}<h4>Support by part</h4>${p.slots.map(s=>`<div><b>${esc(s.slot_id)} — ${esc(s.status.replaceAll('_',' '))}</b><p class="mut">${esc(progressText(s.matching_progress))}</p>${s.best.map(w=>`<div>${wl(w.witness_id)}<blockquote>${esc(w.source_quote||w.text)}</blockquote></div>`).join('')}${s.partial.map(w=>`<div class="warn">partial ${wl(w.witness_id)}: ${esc(w.text)}</div>`).join('')}</div>`).join('')}</div>`).join('')||'<p class="mut">No reading packet.</p>')}
function showReq(){const RQ=D.requirements||{};let h='<p class="mut">Coverage sets and crux tests are decided against the units below, not against the hypothesis sentences. Read this before the coverage and crux results. It is computed from saved records: no model call, not an approval step, no effect on any result.</p>';
for(const ax of D.frame.axes){for(const hy of ax.hypotheses){const v=RQ[hy.id];if(!v)continue;const by=Object.fromEntries(v.units.map(u=>[u.unit_id,u]));const c=v.counts;
h+=`<div class="card"><h2>${esc(v.hypothesis_id)} <small class="mut">${esc(v.title)}</small></h2><p class="mut">${c.REQUIRED_SUPPORT} required · ${c.CONTEXTUAL_CONSTRAINT} constraint · ${c.ADVERSE_TEST} adverse-test · ${c.CORROBORATING_EXPECTATION} expected · ${c.EVALUATIVE_JUDGMENT} evaluative${v.rivals.length?' · the compiled theory the crux tests are run against when a witness of '+esc(v.rivals.join(', '))+' is tested':''}</p>
<h4>The hypothesis as written, and what each sentence produced</h4>${v.sentences.map(s=>`<div><span class="k">${s.n}</span> <small class="mut">${esc(s.part_label)}</small> ${esc(s.text)}${s.units.length?s.units.map(id=>`<div style="margin-left:22px"><span class="k">${esc(id)}</span> <span class="tag">${esc(by[id].role)}</span> <small class="mut">anchored on: “${esc(by[id].anchor_quote)}”</small></div>`).join(''):'<div style="margin-left:22px" class="'+(v.unmapped_sentences.includes(s.n)?'bad':'mut')+'">no unit</div>'}</div>`).join('')}
${v.unmapped_sentences.length?`<p class="bad"><b>Written by you, checked by nothing:</b> sentence ${v.unmapped_sentences.join(', ')}. No unit is anchored there, so neither coverage nor the crux tests see it.</p>`:'<p class="ok">Every sentence has at least one unit anchored on it.</p>'}
${v.header_anchored_units.length?`<p class="mut">Anchored on header passages or another hypothesis, not on this text: ${esc(v.header_anchored_units.join(', '))}</p>`:''}
<h4>Requirements</h4><table><tr><th>unit</th><th>role</th><th>text</th><th>satisfied by</th><th>state</th><th>options</th></tr>${v.units.filter(u=>u.type!='EVALUATIVE_JUDGMENT').map(u=>`<tr><td class="k">${esc(u.unit_id)}</td><td>${esc(u.role)}</td><td>${esc(u.text)}<br><small class="mut">serves: ${esc(u.serves)}</small></td><td>${esc(u.satisfied_by)}</td><td>${u.active?esc(String(u.status).replace(/_/g,' ').toLowerCase()):'<span class="warn">not used: '+esc(u.inactive_reason)+'</span>'}</td><td>${u.coverage?u.coverage.strict_options+' direct, '+u.coverage.conditional_options+' with a transfer':'–'}</td></tr>`).join('')}</table>
<h4>How the text was read</h4><p>${esc(v.how_read.solver_rule)} That is ${esc(v.how_read.this_is)}.</p>${v.how_read.conjunctions.map(x=>`<div>Sentence ${x.sentence} was read as requiring ALL of: <span class="k">${esc(x.units.join(', '))}</span></div>`).join('')}${v.how_read.alternatives.map(a=>`<div><span class="k">${esc(a.unit_id)}</span> was read as requiring ANY ONE of: ${a.alternatives.map(x=>'('+esc(x.label)+') '+esc(x.text)).join('; ')}</div>`).join('')}${v.how_read.alternatives_unclear.map(x=>`<div class="warn"><span class="k">${esc(x)}</span> may list alternatives in another form; for a person to check</div>`).join('')}<div class="mut">Why each sentence was divided as it was: ${esc(v.how_read.why_divided_this_way)}</div>
${(v.not_requirements.evaluative.length||v.not_requirements.inactive.length)?`<h4>Not requirements</h4><p class="mut">Judged in the final assessment, not by witness matching.</p>${v.not_requirements.evaluative.map(e=>`<div><span class="k">${esc(e.unit_id)}</span> ${esc(e.text)}${e.derived_type?' <span class="warn">demoted: '+esc(e.reason)+'</span>':''}</div>`).join('')}${v.not_requirements.inactive.map(e=>`<div><span class="k">${esc(e.unit_id)}</span> ${esc(e.text)} <span class="warn">${esc(e.reason)}</span></div>`).join('')}`:''}
<h4>What complete coverage would let a reader conclude</h4><p>State in this run: <b>${esc(v.coverage.status||'n/a')}</b>${v.coverage.required?` · ${v.coverage.covered_directly} of ${v.coverage.required} required parts matched directly, ${v.coverage.covered_only_with_a_transfer} only with a transfer`:''}</p><b>It means</b><ul>${v.complete_coverage.means.map(m=>`<li>${esc(m)}</li>`).join('')}</ul><b>It does not mean</b><ul>${v.complete_coverage.does_not_mean.map(m=>`<li>${esc(m)}</li>`).join('')}</ul>
${(()=>{const g=v.diagnostics;const l=[];(g.required_units_without_an_option||[]).forEach(x=>l.push(esc(x)+' has no coverage option'));(g.required_units_anchored_on_the_same_words||[]).forEach(x=>l.push(esc(x.join(', '))+' are anchored on the same words'));(g.anchor_occurs_more_than_once||[]).forEach(a=>l.push('the anchor of '+esc(a.unit_id)+' occurs '+a.occurrences+' times; which one licensed the unit is NOT RECORDED'));(g.required_units_anchored_only_on_corroboration_or_falsification_text||[]).forEach(a=>l.push(esc(a.unit_id)+' is a requirement anchored only on “'+esc(a.part)+'” text'));(g.required_units_with_an_anchor_under_six_words||[]).forEach(a=>l.push(esc(a.unit_id)+' is anchored on '+a.words+' words'));return l.length?'<h4>Worth a look</h4><p class="mut">Mechanical hints; none changes a result.</p><ul>'+l.map(x=>'<li>'+x+'</li>').join('')+'</ul>':''})()}</div>`}}
M(h||'<p class="mut">No requirements record.</p>')}
function wit(w){return `${wl(w.witness_id)}${w.relation?` <small class="mut">${esc(w.relation)} · ${esc(w.basis)}</small>`:''}<blockquote>${esc(w.text)}</blockquote><small class="mut">${esc(w.source_file)}${w.locator?' · '+esc(w.locator):''}</small>`}
function showP(){M((D.packets||[]).map(p=>`<div class="card"><h2>${esc(p.hypothesis_id)} <small class="mut">${esc(p.title)}</small></h2><p class="mut">Axis ${esc(p.axis_id)} (${esc(p.approval)}) · coverage ${esc(p.coverage_status.replaceAll('_',' '))} · required parts established ${esc(p.required_covered)}${p.allocation!=null?' · allocation '+esc(p.allocation):''}</p><p>${esc(p.statement)}</p>
<h4>Controlling claims</h4>${p.controlling.length?p.controlling.map(c=>`<div><span class="k">${esc(c.unit_id)}</span> ${esc(c.unit_text)}${c.witnesses.map(wit).join('')}</div>`).join(''):'<p class="mut">none</p>'}
<h4>Strongest objections</h4>${p.objections.length?p.objections.slice(0,5).map(o=>`<div><span class="tag bad">${esc(o.kind)}</span> <span class="k">${esc(o.unit_id)}</span> ${esc(o.unit_text)}${o.conditional?' <span class="mut">counts against this if the finding transfers: '+esc(o.transfer)+'</span>':''}${wit(o)}</div>`).join(''):'<p class="mut">none found among judged pairs</p>'}
<h4>Material qualifications</h4>${p.qualifications.length?p.qualifications.map(q=>`<div><span class="k">${esc(q.unit_id)}</span> ${esc(q.unit_text)} — supported by ${q.supported_by.map(w=>wl(w.witness_id)).join(', ')||'<span class="warn">no witness</span>'}${q.contradicted_by.length?' · contradicted by '+q.contradicted_by.map(w=>wl(w.witness_id)).join(', '):''}${(q.contradicted_if_transferred||[]).length?' · counts against this if the finding transfers: '+q.contradicted_if_transferred.map(w=>wl(w.witness_id)+' ('+esc(w.transfer)+')').join(', '):''}${(q.outside_scope||[]).length?' · outside the scope of this hypothesis: '+q.outside_scope.map(w=>wl(w.witness_id)).join(', '):''}</div>`).join(''):'<p class="mut">none stated</p>'}
<h4>Gaps</h4>${p.gaps.length?p.gaps.map(g=>`<div><span class="k">${esc(g.unit_id)}</span> ${esc(g.unit_text)} ${g.partly.length?'— partly: '+g.partly.map(w=>wl(w.witness_id)).join(', '):'<span class="bad">— nothing addresses it</span>'}</div>`).join(''):'<p class="mut">none</p>'}</div>`).join('')||'<p class="mut">No packets.</p>')}
function showCrux(){const c=D.crux.candidates||[];const g=D.crux.diagnostic_witnesses||[];
M(`<h2>Crux candidates (${c.length})</h2>`+(c.length?c.map(x=>`<div class="card">${wl(x.witness_id)} <span class="tag">home ${esc(x.home)}</span> defeats ${x.defeats.map(r=>`<span class="tag bad">${esc(r)}</span>`).join('')}${(x.defeats_only_with_assumptions||[]).length?' <span class="tag">only if a transfer holds: '+esc(Object.values(x.assumptions||{}).flat().map(a=>a.assumption).join(' | '))+'</span>':''}<blockquote>${esc((W[x.witness_id]||{}).text)}</blockquote></div>`).join(''):'<p class="mut">None. See Coverage for uncovered required units.</p>')+
`<h2>Diagnostic witnesses — extended review (${g.length})</h2>`+g.slice(0,80).map(x=>`<div class="card">${wl(x.witness_id)} <span class="tag">supports ${esc(x.home)}</span><span class="tag bad">vs ${esc(x.rival)}</span><div class="mut">T1: ${(x.t1_certificate.conflicting_rule_bundle||[]).map(h=>esc(h.unit_id+' '+h.relation)).join('; ')}</div><blockquote>${esc((W[x.witness_id]||{}).text)}</blockquote></div>`).join(''))}
function showCov(){let h='';for(const ax of D.frame.axes){h+=`<h2>Axis ${esc(ax.axis_id)} <small class="mut">${esc(ax.approval)}</small></h2><p>${esc(ax.question)}</p>`;for(const hy of ax.hypotheses){const c=D.coverage[hy.id]||{};h+=`<div class="card"><b>${esc(hy.id)}</b> — <span class="${c.status=='COMPLETE'?'ok':'bad'}">${esc(c.status)}</span> · ${c.units_covered||0}/${(c.required_units||[]).length} required units covered · ${(c.sets||[]).length} sets <small>${esc(c.search_status||'')}</small><p class="mut">${esc(hy.statement)}</p><table><tr><th>unit</th><th>type</th><th>options</th></tr>`;for(const u of D.units.filter(u=>u.hypothesis_id==hy.id)){const slot=u.slot_id||u.unit_id;const o=((c.options||{})[slot]||[]).filter(x=>!x.licensed_by||!x.licensed_by.length||x.licensed_by.some(l=>l.leaf_unit_id===u.unit_id));h+=`<tr><td><span class="k">${esc(u.unit_id)}</span><br>${esc(u.text)}${u.active?'':' <span class="warn">(inactive: '+esc(u.inactive_reason)+')</span>'}</td><td class="k">${esc(u.type)}</td><td>${u.type=='REQUIRED_SUPPORT'?(o.length?o.map(x=>x.witnesses.map(wl).join(' + ')).join('<br>'):'<span class="bad">uncovered</span>'):''}</td></tr>`}h+=`</table>`+((c.sets||[]).slice(0,5).map(s=>`<div class="mut">set ${esc(s.set_id)}: ${s.witnesses.map(wl).join(', ')}</div>`).join(''))+`</div>`}}M(h)}
function showW(){M(`<input id="f" placeholder="filter witnesses…" oninput="fw()"><div id="wl"></div>`);fw()}
function fw(){const q=(document.getElementById('f').value||'').toLowerCase();document.getElementById('wl').innerHTML=Object.values(W).filter(w=>!q||JSON.stringify(w).toLowerCase().includes(q)).map(w=>`<div class="card">${wl(w.witness_id)} <span class="tag ${w.status=='RELEASED'?'ok':'warn'}">${esc(w.status)}</span>${w.ceiling_exception?'<span class="tag warn">ceiling exception</span>':''}<blockquote>${esc(w.text)}</blockquote><small class="mut">${esc(w.source_file)} · ${esc(w.qid)}</small></div>`).join('')}
function showF(){M(D.vfrds.map(v=>`<div class="card"><a onclick="openF('${v.vfrd_id}')" class="k">${esc(v.vfrd_id)}</a> <span class="tag">${esc(v.verdict)}</span> <span class="tag ${v.quote_check&&v.quote_check.found?'ok':'bad'}">quote ${v.quote_check&&v.quote_check.found?'verified':'unverified'}</span><p>${esc(v.claim)}</p></div>`).join(''))}
function showQ(){M(D.questions.map(q=>`<div class="card"><a onclick="openQ('${q.qid}')" class="k">${esc(q.qid)}</a> <small class="mut">round ${q.round} · ${esc((q.sources_as_sent||[]).join(', '))}</small><p>${esc(q.text)}</p></div>`).join(''))}
function showM(){const m=D.metrics;M(`<table><tr><th>metric</th><th>value</th><th>target</th><th>met</th></tr>`+m.targets.map(t=>`<tr><td>${esc(t.metric)}</td><td>${esc(t.value)}</td><td>${esc(t.target)}</td><td class="${t.met==null?'mut':(t.met?'ok':'bad')}">${t.met==null?'n/a':(t.met?'yes':'no')}</td></tr>`).join('')+`</table><pre>${esc(JSON.stringify(Object.fromEntries(Object.entries(m).filter(([k])=>k!='targets')),null,1))}</pre>`)}
function openW(id){const w=W[id]||{};const v=V[w.vfrd_id]||{};const rels=D.relations.filter(r=>r.witness_id==id);const tests=D.tests.filter(t=>t.witness_id==id);
detail(`<h3 class="k">${esc(id)}</h3><blockquote>${esc(w.text)}</blockquote><small class="mut">${w.words} words · ceiling ${w.ceiling} · audit ${esc(w.audit_verdict)}</small>
<h4>Parent FRD <a onclick="openF('${w.vfrd_id}')">${esc(w.vfrd_id)}</a></h4><p>${esc(v.claim)}</p><h4>Verbatim source text (${esc(w.source_file)})</h4><blockquote>${esc(v.source_text)}</blockquote>
<h4>Producing question <a onclick="openQ('${w.qid}')">${esc(w.qid)}</a></h4><p>${esc((Q[w.qid]||{}).text)}</p>
<h4>Match relations (${rels.length})</h4>${rels.map(r=>`<div><span class="k">${esc(r.unit_id)}</span> <b>${esc(r.final)}</b> <small class="mut">${esc(r.basis)}</small><br><small>${esc(r.trace)}</small></div>`).join('')}
<h4>Portability tests with a failure (${tests.length})</h4>${tests.map(t=>`<div>${esc(t.home)} vs ${esc(t.rival)}: T1 <b>${esc(t.t1)}</b>, T2 <b>${esc(t.t2)}</b>${t.crux?' <span class="bad">CRUX</span>':''}</div>`).join('')}`)}
function openF(id){const v=V[id]||{};detail(`<h3 class="k">${esc(id)}</h3><p><span class="tag">${esc(v.verdict)}</span> ${esc(v.evidence_label)}</p><h4>Claim</h4><p>${esc(v.claim)}</p><h4>Citation</h4><p>${esc(v.source_file)} — ${esc((v.citation||{}).locator)}</p><h4>Source text (mechanically checked: ${esc(JSON.stringify(v.quote_check))})</h4><blockquote>${esc(v.source_text)}</blockquote><h4>Validator explanation</h4><p>${esc(v.verdict_explanation)}</p><p>QID: <a onclick="openQ('${v.qid}')">${esc(v.qid)}</a></p>`)}
function openQ(id){const q=Q[id]||{};const r=R[id]||{};detail(`<h3 class="k">${esc(id)}</h3><h4>Question</h4><p>${esc(q.text)}</p><h4>Archivist answer ${r.usable?'':'(not usable)'}</h4><pre>${esc(r.text)}</pre><small class="mut">cited: ${esc((r.cited||[]).join(', '))}</small>`)}
</script></body></html>
"""
