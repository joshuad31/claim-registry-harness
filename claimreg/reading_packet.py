"""U9 reader-facing quotation packets from saved records, without model calls."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy

from .util import atomic_write_text, truncate_words, utcnow, word_count

_BASIS_RANK = {"HUMAN": 0, "AGREED": 1, "MODEL_ADJUDICATED": 2, "ONE_PASS_ONLY": 3}


def stale_input_stages(ctx) -> list[str]:
    """A report-only replay is inspection, not evidence that old inputs became current."""
    from .pipeline import stale_prerequisites
    return [((str(r["axis"]) + "/") if r.get("axis") else "") + r["stage"]
            for r in stale_prerequisites(ctx, stage="report")]


def quarantine_reader_data(data: dict) -> dict:
    """A report-only replay may inspect old evidence, but cannot certify failed quotes."""
    out = dict(data)
    witnesses, parents = data.get("witnesses") or {}, data.get("vfrds") or {}
    quarantine = dict(data.get("quote_quarantine") or {})
    for wid, witness in witnesses.items():
        parent = parents.get(witness.get("vfrd_id"))
        if parent is None or parent.get("current_quote_verified") is False or (parent.get("quote_check") or {}).get("found") is False:
            quarantine[wid] = {"vfrd_id": witness.get("vfrd_id"), "source_file": witness.get("source_file"),
                               "reason": "parent FRD missing" if parent is None else
                               (parent.get("quote_check") or {}).get("why", "quotation failed current verification")}
    out["quote_quarantine"] = quarantine
    out["matching_relations_for_progress"] = data.get("matching_relations_for_progress", data.get("relations", []))
    stale = data.get("stale_prerequisites") or []
    if not quarantine and not stale:
        return out
    out["witnesses"] = {w: row for w, row in witnesses.items() if w not in quarantine}
    out["held"] = list(data.get("held") or []) + [
        {**witnesses[w], "status": "QUARANTINED", "hold_reason": reason["reason"]}
        for w, reason in quarantine.items() if w in witnesses]
    out["relations"] = [r for r in data.get("relations", []) if r.get("witness_id") not in quarantine]
    out["coverage"] = deepcopy(data.get("coverage") or {})
    for cov in out["coverage"].values():
        cov["historical_status"] = cov.get("status")
        cov["status"] = "QUOTATION_REVIEW_REQUIRED" if quarantine else "STALE_UPSTREAM"
        cov["sets"] = []
        cov["options"] = {s: [o for o in options if not set(o.get("witnesses", [])) & set(quarantine)]
                          for s, options in (cov.get("options") or {}).items()}
        cov["units_covered"] = cov["units_covered_strict"] = 0
    out["crux"] = {**(data.get("crux") or {}), "candidates": [], "diagnostic_witnesses": [],
                   "quarantined": True}
    out["assessment"] = {"skipped": True, "reason": "Historical assessment is not current: " +
                         ("quotation review required" if quarantine else "stale upstream stages: " + ", ".join(stale))}
    return out


def _wref(wid, witnesses, vfrds, studies):
    w = witnesses.get(wid, {})
    v = vfrds.get(w.get("vfrd_id"), {})
    return {"witness_id": wid, "text": w.get("text", ""), "source_file": w.get("source_file", ""),
            "locator": w.get("locator", ""), "vfrd_id": w.get("vfrd_id", ""),
            "source_quote": v.get("source_text", ""), "claim": v.get("claim", ""),
            "quote_method": (v.get("quote_check") or {}).get("method", "none"),
            "study": studies.get(wid, "")}


def _orefs(option, witnesses, vfrds, studies):
    return [_wref(w, witnesses, vfrds, studies) for w in option.get("witnesses", [])]


def build_packets(data: dict, studies: dict | None = None) -> list[dict]:
    data = quarantine_reader_data(data)
    frame, units = data["frame"], data["units"]
    coverage, relations = data.get("coverage") or {}, data.get("relations") or []
    witnesses, vfrds = data.get("witnesses") or {}, data.get("vfrds") or {}
    studies = studies or {}
    packets = []
    for axis in frame.get("axes", []):
        for hypothesis in axis.get("hypotheses", []):
            hid = hypothesis["id"]
            cov = coverage.get(hid, {})
            leaves = {u["unit_id"]: u for u in units.values()
                      if u["hypothesis_id"] == hid and u.get("active")}
            rels = [r for r in relations if r.get("hypothesis_id") == hid]
            progress_rels = [r for r in data.get("matching_relations_for_progress", relations)
                             if r.get("hypothesis_id") == hid]

            def cost(s):
                refs = [_wref(w, witnesses, vfrds, studies) for w in s["witnesses"]]
                leaf_ids = {leaf for leaves in (cov.get("slots") or {}).values() for leaf in leaves}
                leaf_ids.update(cov.get("required_units", []))
                non_agreed = sum(1 for r in relations if r["witness_id"] in s["witnesses"]
                                 and r["unit_id"] in leaf_ids and r.get("basis") != "AGREED")
                nonexact = sum(r["quote_method"] != "exact" for r in refs)
                works = {r["study"] or r["source_file"] for r in refs}
                words = sum(word_count(r["source_quote"] or r["text"]) for r in refs)
                return non_agreed, nonexact, -len(works), words, tuple(s["witnesses"])

            valid_sets = sorted(cov.get("sets") or [], key=cost)
            recommended = valid_sets[0] if valid_sets else None
            slots = []
            for slot in cov.get("required_units", []):
                options = sorted((cov.get("options") or {}).get(slot, []),
                                 key=lambda o: (bool(o.get("assumption")), len(o.get("witnesses", [])),
                                                tuple(o.get("witnesses", []))))
                slot_leaves = (cov.get("slots") or {}).get(slot) or [slot]
                best = options[0] if options else None
                partial = [] if best else sorted(
                    [r for r in rels if r["unit_id"] in slot_leaves
                     and r["final"] in ("PARTIALLY_COVERS", "UNIT_ENTAILS_WITNESS")],
                    key=lambda r: (_BASIS_RANK.get(r.get("basis"), 4), r["witness_id"]))[:2]
                selected = [r for r in progress_rels if r["unit_id"] in slot_leaves]
                from .matching import matching_progress
                progress = matching_progress(selected)
                eligible_ids = set(data.get("eligible_witness_ids", witnesses)) - set(data.get("quote_quarantine", {}))
                eligible = len(eligible_ids) * len(slot_leaves)
                current_selected = [r for r in selected if r["witness_id"] in eligible_ids]
                progress["pairs_eligible"] = eligible
                progress["pairs_selected_eligible"] = len({(r['witness_id'], r['unit_id']) for r in current_selected})
                progress["pairs_decided_eligible"] = matching_progress(current_selected)["pairs_decided"]
                progress["pairs_not_selected"] = max(0, eligible - progress["pairs_selected_eligible"])
                progress["pairs_excluded_quotation"] = sum(r.get("witness_id") in data.get("quote_quarantine", {})
                                                            for r in selected)
                incomplete = ((progress["pairs_eligible"] == 0 and not progress["pairs_excluded_quotation"])
                              or progress["pairs_decided_eligible"] < progress["pairs_eligible"])
                judged = [r for r in rels if r["unit_id"] in slot_leaves and r.get("basis") not in ("MISSING", "ONE_PASS_ONLY")
                          and r.get("final") not in ("ABSTAIN", "MISSING")]
                complete_n = sum(r["final"] in ("EQUIVALENT", "WITNESS_ENTAILS_UNIT") for r in judged)
                element_n = sum(r["final"] == "PARTIALLY_COVERS" and r.get("gap_type") == "ELEMENT" for r in judged)
                notes = Counter(str(r.get("gap") or r.get("trace") or "") for r in judged
                                if r["final"] == "PARTIALLY_COVERS" and r.get("gap_type") == "ELEMENT")
                slots.append({"slot_id": slot, "leaf_unit_ids": slot_leaves,
                              "leaf_texts": {u: leaves.get(u, {}).get("text", "") for u in slot_leaves},
                              "status": ("COVERED_WITH_ASSUMPTION" if best and best.get("assumption")
                                           else "COVERED" if best else
                                           "PARTIAL_SUPPORT_MATCHING_INCOMPLETE" if partial and incomplete else
                                           "PARTIAL_ONLY" if partial else "NOT_JUDGED" if incomplete else
                                           "QUOTATION_REVIEW_REQUIRED" if progress["pairs_excluded_quotation"] else "UNCOVERED"),
                              "matching_progress": progress,
                              "best": _orefs(best, witnesses, vfrds, studies) if best else [],
                              "assumption": (best or {}).get("assumption", ""),
                              "licensed_by": (best or {}).get("licensed_by", []),
                              "missing_element_diagnostic": {
                                  "judged": len(judged), "complete": complete_n, "element_partial": element_n,
                                  "bundled": len(judged) >= 10 and element_n / len(judged) >= .8 and complete_n / len(judged) <= .1,
                                  "top_missing_notes": [note for note, _ in notes.most_common(3)]},
                              "partial": [_wref(r["witness_id"], witnesses, vfrds, studies) for r in partial],
                              "alternates": [_orefs(o, witnesses, vfrds, studies) for o in options[1:4]]})
            objections = []
            for r in rels:
                adverse = leaves.get(r["unit_id"], {}).get("type") == "ADVERSE_TEST"
                if r["final"] == "CONTRADICTS" or (adverse and r["final"] in ("EQUIVALENT", "WITNESS_ENTAILS_UNIT")):
                    objections.append({**_wref(r["witness_id"], witnesses, vfrds, studies),
                                       "unit_id": r["unit_id"], "relation": r["final"],
                                       "conditional": r.get("gap_type") == "SCOPE", "transfer": r.get("gap", "")})
            packets.append({"hypothesis_id": hid, "axis_id": axis["axis_id"],
                            "title": hypothesis.get("title", ""), "statement": hypothesis.get("statement", ""),
                            "coverage_status": cov.get("status", "NOT_RUN"), "complete": bool(recommended),
                            "recommended_set_id": (recommended or {}).get("set_id"),
                            "recommended": _orefs({"witnesses": recommended["witnesses"]}, witnesses, vfrds, studies)
                                           if recommended else [],
                            "recommendation_reason": (
                                "Recommended under agreement, exact quotation, work diversity, then reader burden. "
                                "It is a valid deletion-minimal set, not a claim of global optimality." if recommended else
                                "No confirmed complete set is available from the evaluated records; this packet shows "
                                "best available verified support per part. Unjudged pairs are not evidence of absence."),
                            "quote_quarantine": data.get("quote_quarantine", {}),
                            "stale_prerequisites": data.get("stale_prerequisites", []),
                            "assumptions": (recommended or {}).get("assumptions", []),
                            "contrary_assumed_not_to_transfer":
                                (recommended or {}).get("contrary_assumed_not_to_transfer", []),
                            "slots": slots, "objections": objections[:8],
                            "alternate_sets": [{"set_id": s["set_id"],
                                                "witnesses": _orefs({"witnesses": s["witnesses"]}, witnesses,
                                                                     vfrds, studies)}
                                               for s in valid_sets[1:4]]})
    return packets


def render_packets(packets: list[dict], title: str) -> str:
    out = [f"# Recommended reading — {title}", "",
           "> This packet presents quotations supporting each hypothesis. Complete coverage means its listed "
           "parts have supporting quotations, not that it defeated the alternatives. Partial packets are never "
           "presented as complete sets.", ""]
    for p in packets:
        out += [f"## {p['hypothesis_id']} — {p['title']}", "",
                f"**Coverage:** {p['coverage_status'].replace('_', ' ')}" + (
                    " — complete reading set with named assumptions" if p["coverage_status"] == "COMPLETE_WITH_ASSUMPTIONS"
                    else " — complete reading set" if p["complete"] else " — partial reading"),
                "", truncate_words(p["statement"], 80), "", p["recommendation_reason"], ""]
        if p.get("stale_prerequisites"):
            out += ["**STALE INPUTS — INSPECTION ONLY:** " + ", ".join(p["stale_prerequisites"]) +
                    ". No complete set, current crux result or current assessment is claimed until dependent work is rerun.", ""]
        if p.get("quote_quarantine"):
            out += ["**Quotation review required.** The following witnesses are excluded from support and contrary "
                    "evidence. Historical coverage/crux and assessment labels are not current until repaired evidence "
                    "has been reprocessed:", ""]
            for wid, reason in p["quote_quarantine"].items():
                out.append(f"- `{wid}` / `{reason.get('vfrd_id', '')}`: {reason['reason']}")
            out.append("")
        if p["recommended"]:
            out += ["### Recommended set", ""]
            for w in p["recommended"]:
                out += [f"**{w['witness_id']}** — `{w['source_file']}` {w['locator']}", "",
                        f"> {w['source_quote'] or w['text']}", ""]
            if p["assumptions"] or p["contrary_assumed_not_to_transfer"]:
                out += ["**This set is complete only with the following assumptions:**", ""]
                for a in p["assumptions"]:
                    out.append(f"- support for `{a.get('unit_id', '')}` from `{a.get('witness_id', '')}` requires: {a.get('assumption', '')}")
                for a in p["contrary_assumed_not_to_transfer"]:
                    out.append(f"- contrary finding `{a.get('witness_id', '')}` against `{a.get('constraint_id', '')}` is assumed not to transfer: {a.get('transfer', '')}")
                out.append("")
        out += ["### Support by required part", ""]
        for s in p["slots"]:
            out.append(f"- **{s['slot_id']} — {s['status'].replace('_', ' ')}:** " +
                       "; ".join(f"`{u}` {truncate_words(t, 60)}" for u, t in s["leaf_texts"].items()))
            progress = s.get("matching_progress", {})
            out.append(f"  - Matching: {progress.get('pairs_decided', 0)} decided of "
                       f"{progress.get('pairs_planned', 0)} selected pairs; "
                       f"{progress.get('pairs_missing_both', 0)} not judged by either pass, "
                       f"{progress.get('pairs_one_pass', 0)} one-pass only, {progress.get('pairs_review', 0)} awaiting review. "
                       f"{progress.get('pairs_excluded_quotation', 0)} selected pairs are quarantined by quotation checks "
                       "(overlapping the preceding counts, not additional pairs). "
                       f"{progress.get('pairs_not_selected', 0)} additional eligible pairs were not selected. "
                       "Selected-pair counts are not an exhaustive corpus search.")
            for w in s["best"]:
                out.append(f"  - `{w['witness_id']}`: {truncate_words(w['source_quote'] or w['text'], 90)}")
            if s["assumption"]:
                out.append(f"  - only if: {s['assumption']}")
            for w in s["partial"]:
                out.append(f"  - partial `{w['witness_id']}`: {truncate_words(w['text'], 80)}")
        if p["objections"]:
            out += ["", "### Contrary evidence", ""]
            for w in p["objections"]:
                out.append(f"- `{w['witness_id']}` against `{w['unit_id']}`: {truncate_words(w['text'], 90)}"
                           + (f" (only if {w['transfer']})" if w["conditional"] else ""))
        out.append("")
    return "\n".join(out) + "\n"


def write_reading_packet(ctx) -> dict:
    from .matching import relations_index
    data = {"frame": ctx.frame,
            "units": {u["unit_id"]: u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or [])},
            "coverage": (ctx.load("coverage", "coverage.json", default={}) or {}).get("hypotheses", {}),
            "relations": list(relations_index(ctx).values()),
            "witnesses": {w["witness_id"]: w for w in (ctx.load("witnesses", "05_released/witnesses.json", default=[]) or [])}}
    retained = ctx.load("frds", "05_validated/retained-frds.json", default=None)
    if retained is None:
        retained = ctx.load("frds", "05_validated/validated-frds.json", default=[]) or []
    from .frd import current_quote_audit, witness_quote_quarantine
    audit = current_quote_audit(ctx, persist=True)
    data["vfrds"] = {v["vfrd_id"]: v for v in audit["records"]}
    data["quote_quarantine"] = witness_quote_quarantine(ctx, list(data["witnesses"].values()))
    raw = {(r["witness_id"], r["unit_id"]): r for r in
           (ctx.load("matching", "03_match-records/relations.json", default=[]) or [])}
    raw.update({(r["witness_id"], r["unit_id"]): r for r in data["relations"]})
    data["matching_relations_for_progress"] = list(raw.values())
    from .matching import eligible_witnesses
    data["eligible_witness_ids"] = [w["witness_id"] for w in eligible_witnesses(ctx)]
    data["stale_prerequisites"] = stale_input_stages(ctx)
    studies = {}
    try:
        from .studies import attribute, load_map, _citation_index
        smap = load_map(ctx)
        index = _citation_index(smap)
        for wid, w in data["witnesses"].items():
            v = data["vfrds"].get(w.get("vfrd_id")) or w
            studies[wid] = attribute(v, smap, ctx.corpus, index).get("study", "")
    except Exception:
        pass
    packets = build_packets(data, studies)
    record = {"run": ctx.run_id, "time": utcnow(), "packets": packets,
              "ranking": ["agreement", "exact_quote", "work_diversity", "reader_burden"],
              "caveat": "Recommended under this ranking; deletion-minimal is not globally shortest or strongest."}
    ctx.save("reports", "reading-packets.json", record, "reading-packets")
    atomic_write_text(ctx.p("reports", "READING-PACKET.md"),
                      render_packets(packets, ctx.frame.get("title", "investigation")))
    ctx.register(ctx.p("reports", "READING-PACKET.md"), "reading-packet-md")
    return {"hypotheses": len(packets), "complete": sum(bool(p["complete"]) for p in packets)}
