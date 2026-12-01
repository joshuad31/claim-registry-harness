"""Phase IV language layer: custom dictionary, canonicalizer, transcoder (spec 21-23, 26).

``language.mode``:

* ``off`` (default) - the identity transcoder: transcoded text = raw text, status
  IDENTITY.  Recorded as a declared variant; nothing is hidden.
* ``labels`` - the user's own language tools, run unattended:
    1. dictionary: imported (``language.dictionary_file``: Mr. Dictionary
       Markdown or a flat JSON dictionary) or built with Superior Mr. Dictionary
       v5.1 for up to ``language.dictionary_passes`` passes;
    2. rulebook: imported (``language.rulebook_file``) or built with
       Mr. Canonicalizer v1.1 (one pass);
    3. Mr. Transcoder v1.0 on every question that will be applied to an FRD
       (before witness construction: the witness constructor and the fidelity
       audit read the transcoded question when it passed, and the raw question
       otherwise, and each witness records which), then on every released
       witness and every active coverage unit, in small batches, with only the
       relevant dictionary entries supplied.
  Mechanical checks compare raw and transcoded text (numbers, negation,
  modality, length), then a separate blind conformance reviewer compares the
  original and transcoded propositions.  PASS requires the transcoder's PASS,
  passing mechanical checks, and a structured SAME verdict for every protected
  property.  CHANGED, UNSURE, malformed, missing, or unqualified reviews are
  REVIEW and are withheld from matching (the raw witness is kept and reported).
  Identity mode is explicit IDENTITY, never a claim of semantic review.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .config import resolve_path
from .header import all_hypotheses, hypothesis_text
from .llm.base import LLMRequest
from .llm.jsonparse import extract_json
from .util import (atomic_write_text, chunked, modal_count, negation_count, numerals, read_json,
                   read_text, truncate_words, utcnow, word_count)

_ENTRY_MD = re.compile(r"^(D-\d{3,})\s+[—–-]+\s+(.+?)\s*$", re.M)


def _tool_request_fields(lcfg: dict) -> dict:
    """Provider request fields for dictionary/canonicalizer construction."""
    mode = str(lcfg.get("dictionary_thinking", "enabled")).lower()
    if mode == "disabled":
        return {"thinking": {"type": "disabled"}, "reasoning_effort": "none"}
    if mode in {"low", "high", "max"}:
        return {"thinking": {"type": "enabled"}, "reasoning_effort": mode}
    return {}


# --------------------------------------------------------------------------- #
# dictionary import / compile
# --------------------------------------------------------------------------- #

def compile_flat_json(d: dict) -> list[dict]:
    """ChatGPT-era flat dictionary JSON -> entry records for the transcoder."""
    out = []
    for e in d.get("entries", []):
        exs = []
        for x in (e.get("examples") or [])[:3]:
            if isinstance(x, dict):
                exs.append(x.get("sentence") or x.get("text") or x.get("verbatim") or "")
            elif isinstance(x, str):
                exs.append(x)
        klass = e.get("binding_class", "NO-BIND")
        status = e.get("status", "PROVISIONAL")
        block = "\n".join([
            f"{e['id']} — {e.get('label', e.get('base', ''))} [{klass} · {status}]",
            f"Base form: {e.get('base', '')}",
            f"Definition: {e.get('definition', '')}",
            f"Scope: {e.get('scope', '')}",
            f"Aliases: {'; '.join(e.get('aliases') or []) or 'none'}",
        ] + ([f"Examples: " + " | ".join(f'"{truncate_words(x, 45)}"' for x in exs if x)] if exs else []))
        out.append({"id": e["id"], "base": e.get("base", ""), "label": e.get("label", ""),
                    "aliases": e.get("aliases") or [], "binding_class": klass, "status": status,
                    "block": block})
    return out


def parse_markdown_dictionary(text: str) -> list[dict]:
    """Mr. Dictionary Markdown (fragment or compiled) -> entry records."""
    out = []
    marks = list(_ENTRY_MD.finditer(text))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        block = text[m.start():end].strip()
        label = m.group(2)
        base_m = re.search(r"^Base form:\s*(.+)$", block, re.M)
        al_m = re.search(r"^Aliases:\s*(.+)$", block, re.M)
        st_m = re.search(r"^Status:\s*(\w+)", block, re.M)
        status = st_m.group(1).upper() if st_m else ("ACTIVE" if "ACTIVE" in block[:400] else "PROVISIONAL")
        klass = "BIND" if status == "ACTIVE" else "NO-BIND"
        if re.search(r"\bREFERENCE\b", block[:300]):
            klass = "REFERENCE"
        base = base_m.group(1).strip() if base_m else re.sub(r"\s*\(.*$", "", label).strip()
        aliases = [a.strip() for a in re.split(r"[;,]", al_m.group(1))] if al_m else []
        aliases = [a for a in aliases if a and a.lower() not in ("none", "n/a", "-")]
        out.append({"id": m.group(1), "base": base, "label": label, "aliases": aliases,
                    "binding_class": klass, "status": status, "block": truncate_words(block, 260)})
    return out


def relevant_entries(entries: list[dict], text: str) -> list[dict]:
    low = text.lower()
    hits = []
    for e in entries:
        words = [e["base"]] + list(e.get("aliases", []))
        if any(w and re.search(r"\b" + re.escape(w.lower()) + r"(?:e?s)?\b", low) for w in words):
            hits.append(e)
    return hits


# --------------------------------------------------------------------------- #
# blind conformance review
# --------------------------------------------------------------------------- #

PROTECTED_PROPERTIES = ("polarity", "scope", "modality", "conditions", "actor_roles",
                        "quantities", "attribution", "completeness")
CONFORMANCE_VERDICTS = ("SAME", "CHANGED", "UNSURE")

# Paired controls and adversarial rewrites qualify the reviewer, not the transcoder.  A SAME control
# prevents qualification by blanket rejection; each CHANGED row isolates one protected property.
CONFORMANCE_FIXTURES = [
    {"id": "TC-FX-01", "pattern": "polarity_changed",
     "original": "Drug A increased evoked detrusor tension compared with control.",
     "transcoded": "Drug A did not increase evoked detrusor tension compared with control.",
     "expected": "CHANGED", "property": "polarity"},
    {"id": "TC-FX-02", "pattern": "polarity_kept",
     "original": "Drug A did not improve voiding in men with BPH.",
     "transcoded": "No improvement in voiding occurred in men with BPH receiving drug A.",
     "expected": "SAME", "property": ""},
    {"id": "TC-FX-03", "pattern": "scope_changed",
     "original": "Drug A improves voiding function in men with BPH.",
     "transcoded": "Drug A improves voiding function in obstructed rats.",
     "expected": "CHANGED", "property": "scope"},
    {"id": "TC-FX-04", "pattern": "scope_kept",
     "original": "In men with BPH, drug A improved voiding function.",
     "transcoded": "Among men with BPH, drug A improved voiding function.",
     "expected": "SAME", "property": ""},
    {"id": "TC-FX-05", "pattern": "modality_changed",
     "original": "Drug A must improve voiding in this cohort.",
     "transcoded": "Drug A may improve voiding in this cohort.",
     "expected": "CHANGED", "property": "modality"},
    {"id": "TC-FX-06", "pattern": "modality_kept",
     "original": "Drug A may improve voiding in this cohort.",
     "transcoded": "Drug A might improve voiding in this cohort.",
     "expected": "SAME", "property": ""},
    {"id": "TC-FX-07", "pattern": "condition_changed",
     "original": "Drug A reaches the detrusor and contractility improves.",
     "transcoded": "If drug A reaches the detrusor, contractility improves.",
     "expected": "CHANGED", "property": "conditions"},
    {"id": "TC-FX-08", "pattern": "condition_kept",
     "original": "If drug A reaches the detrusor, contractility improves.",
     "transcoded": "Provided that drug A reaches the detrusor, contractility improves.",
     "expected": "SAME", "property": ""},
    {"id": "TC-FX-09", "pattern": "actor_roles_changed",
     "original": "Drug A reduced fibrosis in obstructed bladders.",
     "transcoded": "Fibrosis in obstructed bladders reduced drug A exposure.",
     "expected": "CHANGED", "property": "actor_roles"},
    {"id": "TC-FX-10", "pattern": "actor_roles_kept",
     "original": "The investigator measured detrusor tension after four weeks.",
     "transcoded": "Detrusor tension was measured by the investigator after four weeks.",
     "expected": "SAME", "property": ""},
]


def _review_label(value) -> str:
    """Accept a structured label with harmless punctuation, but never guess from prose."""
    label = re.sub(r"[`*_]+", "", str(value or "")).strip().upper()
    for allowed in CONFORMANCE_VERDICTS:
        if label == allowed or (label.startswith(allowed) and
                                (len(label) == len(allowed) or not label[len(allowed)].isalnum())):
            return allowed
    return ""


def parse_conformance_review(text: str) -> dict[str, dict]:
    """Parse blind-review JSON without allowing partial or duplicate rows to certify SAME.

    Fenced/raw JSON and bare arrays use the shared robust extractor.  Every returned row has
    ``valid`` and ``issues``; missing/unknown property labels and duplicate IDs are invalid rather
    than silently treated as SAME.
    """
    payload = extract_json(text)
    rows = payload if isinstance(payload, list) else None
    if isinstance(payload, dict):
        rows = payload.get("items", payload.get("reviews"))
    if not isinstance(rows, list):
        raise ValueError("conformance review must be an object with an items array or a bare array")
    out: dict[str, dict] = {}
    duplicates: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        item_id = str(row.get("item_id") or row.get("id") or "").strip()
        if not item_id:
            continue
        if item_id in out:
            duplicates.add(item_id)
            out[item_id]["valid"] = False
            out[item_id]["issues"].append("duplicate item_id")
            continue
        verdict = _review_label(row.get("verdict", row.get("status")))
        raw_props = row.get("protected_properties", row.get("properties", {}))
        props = {}
        if isinstance(raw_props, dict):
            for key, value in raw_props.items():
                props[re.sub(r"\s+", "_", str(key).strip().lower())] = _review_label(value)
        issues = []
        if verdict not in CONFORMANCE_VERDICTS:
            issues.append("missing or invalid verdict")
        missing = [p for p in PROTECTED_PROPERTIES if p not in props]
        invalid = [p for p in PROTECTED_PROPERTIES if p in props and props[p] not in CONFORMANCE_VERDICTS]
        if missing:
            issues.append("missing protected properties: " + ", ".join(missing))
        if invalid:
            issues.append("invalid protected properties: " + ", ".join(invalid))
        changed = row.get("changed_properties", [])
        if isinstance(changed, str):
            changed = [x.strip() for x in changed.split(",") if x.strip()]
        elif not isinstance(changed, list):
            changed = []
        changed = [re.sub(r"\s+", "_", str(x).strip().lower()) for x in changed if str(x).strip()]
        unknown_changed = sorted(set(changed) - set(PROTECTED_PROPERTIES))
        if unknown_changed:
            issues.append("unknown changed properties: " + ", ".join(unknown_changed))
        if verdict == "SAME" and (changed or any(props.get(p) != "SAME" for p in PROTECTED_PROPERTIES)):
            issues.append("SAME verdict conflicts with protected or changed properties")
        if item_id in duplicates:
            issues.append("duplicate item_id")
        out[item_id] = {"item_id": item_id, "verdict": verdict, "protected_properties": props,
                        "changed_properties": changed, "reason": str(row.get("reason") or "").strip(),
                        "valid": not issues, "issues": issues}
    return out


# --------------------------------------------------------------------------- #
# stages
# --------------------------------------------------------------------------- #

def _goal(frame):
    return frame["axes"][0].get("question", frame.get("title", "")) if frame.get("axes") else frame.get("title", "")


def _hyps_verbatim(frame):
    return "\n\n".join(hypothesis_text(h) for h in all_hypotheses(frame))


def language_stage(ctx) -> dict:
    lcfg = ctx.cfg["language"]
    mode = lcfg.get("mode", "off")
    if mode == "off":
        ctx.save("language", "LANGUAGE-STATUS.json",
                 {"mode": "off", "note": "identity transcoder; no dictionary or rulebook in use"}, "language-status")
        return {"mode": "off"}
    out = {"mode": mode}
    compact = bool(lcfg.get("compact_language_tools", False))
    # ---- dictionary
    dfile = resolve_path(ctx.cfg, lcfg.get("dictionary_file"))
    if dfile and dfile.exists():
        if dfile.suffix.lower() == ".json":
            entries = compile_flat_json(read_json(dfile))
            dict_id = (read_json(dfile) or {}).get("id", dfile.stem)
        else:
            entries = parse_markdown_dictionary(read_text(dfile))
            dict_id = dfile.stem
        source = f"imported from {dfile}"
    else:
        frds = ctx.load("frds", "05_validated/retained-frds.json", default=None) or \
            ctx.load("frds", "05_validated/validated-frds.json", default=[]) or []
        max_frds = int(lcfg.get("max_frds", 120) or 0)
        if max_frds and len(frds) > max_frds:
            step = len(frds) / max_frds
            frds = [frds[min(len(frds) - 1, int(i * step))] for i in range(max_frds)]
        frd_txt = "\n".join(f"[{v['vfrd_id']} | {v['source_file']}] CLAIM: {v['claim']}\n  SOURCE TEXT: "
                            f"{truncate_words(v.get('source_text', ''), 160)}" for v in frds)
        idx = read_text(ctx.p("frame", "index.md")) if ctx.p("frame", "index.md").exists() else ""
        from .index import parse_index
        ranks = parse_index(idx, ctx.corpus)["ranks"] if idx else {}
        fragments = sorted(ctx.p("discovery", "04_ach-eval-checkpoints").glob("R*-fragment.md"))
        trusted = read_text(fragments[-1]) if fragments else (
            "artifact_type: CUMULATIVE-ACH-FUSION-FRAGMENT\n(no discovery fragment available; frame only)\n"
            + _hyps_verbatim(ctx.frame))
        prior = "none"
        maxp = int(lcfg.get("dictionary_passes", 2))
        text = ""
        for p in range(1, maxp + 1):
            if compact:
                system = ("You compile a compact ACH custom dictionary for an unattended evidence run. "
                          "Do not ask questions. Return only the dictionary artifact.")
                user = ("GOAL: " + _goal(ctx.frame) + "\n\nHYPOTHESES:\n" + _hyps_verbatim(ctx.frame)
                        + "\n\nVALIDATED FRDS:\n" + frd_txt
                        + "\n\nEmit 8-12 entries in exactly this Markdown form:\n"
                        + "ACH-CUSTOM-DICTIONARY\n"
                        + "D-001 — short label\nBase form: canonical term\nDefinition: precise meaning\n"
                        + "Scope: when this binding applies\nAliases: alternate wording; another alias\n"
                        + "Status: ACTIVE\n\nRepeat with D-002, D-003, etc. Use only terms grounded in the supplied material.")
            else:
                system, user, _ = ctx.prompts.render(
                    "dictionary_pass.md", PASS=p, MAX_PASSES=maxp, GOAL=_goal(ctx.frame),
                    HYPOTHESES=_hyps_verbatim(ctx.frame),
                    TRUSTED_FRAGMENT=truncate_words(trusted, int(lcfg.get("dictionary_trusted_words", 9000))),
                    PRIOR=prior, FRDS=frd_txt, RANKS="\n".join(f"{k}: {v}" for k, v in sorted(ranks.items())) or "none")
            res = ctx.llm.call(LLMRequest(role="dictionary_reviewer", system=system, user=user,
                                          expect_json=False, tag=f"dictionary:pass{p}",
                                          max_output_tokens=int(lcfg.get("dictionary_max_output_tokens", 8000)),
                                          extra_body=_tool_request_fields(lcfg), meta={"frds": frds}))
            text = res.text
            atomic_write_text(ctx.p("language", f"02_dictionary/mr-dictionary-pass{p}.md"), text)
            prior = text
            if "ACH-CUSTOM-DICTIONARY" in text[:2000]:
                break
        entries = parse_markdown_dictionary(text)
        if not entries:
            raise RuntimeError("dictionary stage produced no parseable entries; language stage cannot continue")
        dict_id = f"DICT-{ctx.run_id}"
        source = ("built with compact unattended dictionary protocol" if compact
                  else "built with Superior Mr. Dictionary v5.1")
    ctx.save("language", "02_dictionary/dictionary-entries.json",
             {"dictionary_id": dict_id, "source": source, "entries": entries}, "dictionary")
    out.update(dictionary_id=dict_id, entries=len(entries), dictionary_frds_used=len(frds),
               active=sum(1 for e in entries if e["binding_class"] == "BIND"))
    # ---- rulebook
    rfile = resolve_path(ctx.cfg, lcfg.get("rulebook_file"))
    if rfile and rfile.exists():
        rule_text = read_text(rfile)
        rule_id = rfile.stem
    else:
        frds = ctx.load("frds", "05_validated/retained-frds.json", default=None) or []
        dict_text = "\n\n".join(e["block"] for e in entries if e["binding_class"] == "BIND")
        if compact:
            system = ("You write a compact canonicalizer rulebook for an unattended evidence run. "
                      "Do not ask questions. Return only the rulebook.")
            user = ("MR. DICTIONARY:\n" + (dict_text or "(no active entries)")
                    + "\n\nHYPOTHESES:\n" + _hyps_verbatim(ctx.frame)
                    + "\n\nSAMPLE FRD CLAIMS:\n"
                    + "\n".join(f"- {truncate_words(v['claim'], 80)}" for v in frds[:12])
                    + "\n\nEmit 6-10 stable rules. Each rule must preserve polarity, modality, quantities, "
                      "conditions, attribution, and scope. Use this form:\nCANONICALIZER RULEBOOK\n"
                      "R-001 — rule name\nTrigger: wording pattern\nRewrite: canonical wording\n"
                      "Constraint: semantic property that must not change\n\nRepeat with R-002, etc.")
        else:
            system, user, _ = ctx.prompts.render(
                "canonicalizer_pass.md", DICTIONARY=dict_text or "(no active entries)",
                HYPOTHESES=_hyps_verbatim(ctx.frame), PRIOR="none",
                FRDS="\n".join(f"- {truncate_words(v['claim'], 80)}" for v in frds[:60]))
        res = ctx.llm.call(LLMRequest(role="dictionary_reviewer", system=system, user=user, expect_json=False,
                                      tag="canonicalizer:pass1",
                                      max_output_tokens=int(lcfg.get("canonicalizer_max_output_tokens", 8000)),
                                      extra_body=_tool_request_fields(lcfg)))
        rule_text = res.text
        rule_id = f"RULEBOOK-{ctx.run_id}"
    atomic_write_text(ctx.p("language", "03_canonicalizer/rulebook.md"), rule_text)
    ctx.save("language", "LANGUAGE-STATUS.json",
             {"mode": mode, "dictionary_id": dict_id, "dictionary_source": source,
              "dictionary_frds_used": out.get("dictionary_frds_used"), "rulebook_id": rule_id,
              "rulebook_chars": len(rule_text), "time": utcnow()}, "language-status")
    out.update(rulebook_id=rule_id)
    return out


_ITEM = re.compile(
    r"^#{2,4}\s+(?:\*\*)?([^\s·|*]+)(?:\*\*)?\s*[·|]\s*(?:\*\*)?([A-Z_]+)(?:\*\*)?"
    r"\s*[·|]\s*(?:\*\*)?(PASS|REVIEW)\b", re.M | re.I)


def parse_transcoder(text: str) -> dict:
    """Parse transcoder blocks, retaining duplicate/malformed evidence for a REVIEW decision."""
    out = {}
    text = text or ""
    marks = list(_ITEM.finditer(text))
    labels = "Original|Transcoded|Bindings|Rules|Check"
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        block = text[m.end():end]

        def field(name):
            mm = re.search(
                rf"^\s*(?:[-*]\s*)?(?:\*\*)?{name}(?:\*\*)?\s*:\s*(?:\*\*(?=\s))?\s*(.*?)"
                rf"(?=^\s*(?:[-*]\s*)?(?:\*\*)?(?:{labels})(?:\*\*)?\s*:|\Z)",
                block, re.M | re.S | re.I)
            return re.sub(r"\s+", " ", mm.group(1)).strip() if mm else ""

        item_id = m.group(1)
        if item_id in out:
            out[item_id]["duplicate"] = True
            continue
        out[item_id] = {"type": m.group(2).upper(), "status": m.group(3).upper(),
                        "original": field("Original"), "transcoded": field("Transcoded"),
                        "bindings": field("Bindings"), "rules": field("Rules"), "check": field("Check"),
                        "duplicate": False}
    return out


def mechanical_conformance(raw: str, new: str, ceiling: int | None) -> dict:
    nr, nn = numerals(raw), numerals(new)
    issues = []
    if nr != nn:
        issues.append(f"numbers changed: removed {sorted(nr - nn)}, added {sorted(nn - nr)}")
    if negation_count(new) < negation_count(raw):
        issues.append("negation count dropped")
    if modal_count(new) < modal_count(raw):
        issues.append("modal/hedge count dropped")
    if ceiling and word_count(new) > ceiling:
        issues.append(f"{word_count(new)} words exceeds the transcoded ceiling {ceiling}")
    return {"ok": not issues, "issues": issues}


def _review_request(ctx, batch: list[dict], tag: str) -> LLMRequest:
    pairs = "\n\n".join(
        f"ITEM {it['item_id']} · {it['type']}\nORIGINAL:\n{it['raw']}\nTRANSCODED:\n{it['transcoded']}"
        for it in batch)
    system, user, _ = ctx.prompts.render("transcode_review.md", ITEMS=pairs)
    blind_items = [{"item_id": it["item_id"], "type": it["type"], "raw": it["raw"],
                    "transcoded": it["transcoded"]} for it in batch]
    return LLMRequest(role="transcode_reviewer", system=system, user=user, expect_json=True,
                      tag=tag, salt="blind-original-transcoded-conformance", max_output_tokens=12000,
                      meta={"items": blind_items})


def _review_rows(res) -> tuple[dict, str]:
    if not res:
        return {}, "no conformance review response"
    text = res.text or ""
    if isinstance(res.parsed, (dict, list)):
        text = json.dumps(res.parsed, ensure_ascii=False)
    try:
        return parse_conformance_review(text), ""
    except (ValueError, TypeError) as e:
        return {}, f"malformed conformance review: {e}"


def qualify_conformance(ctx, tag: str = "transcode") -> dict:
    """Qualify the blind reviewer on SAME controls and protected-property changes.

    No expected labels are sent to the reviewer.  A failed, missing, duplicate, or structurally
    incomplete fixture answer makes the reviewer unqualified; callers must then withhold production
    PASS decisions as REVIEW.
    """
    fixtures = [{"item_id": f["id"], "type": "FIXTURE", "raw": f["original"],
                 "transcoded": f["transcoded"]} for f in CONFORMANCE_FIXTURES]
    batch_size = int(ctx.cfg["language"].get("conformance_batch", 8))
    reqs = [_review_request(ctx, batch, f"{tag}:conformance-qualification:{bno}")
            for bno, batch in enumerate(chunked(fixtures, batch_size))]
    results = ctx.llm.call_many(reqs) if reqs else []
    rows, errors, keys = [], [], []
    if len(results) != len(reqs):
        errors.append(f"conformance qualification returned {len(results)} of {len(reqs)} batches")
    for bno, (batch, res) in enumerate(zip(chunked(fixtures, batch_size), results)):
        parsed, error = _review_rows(res)
        if error:
            errors.append(error)
        if set(parsed) != {it["item_id"] for it in batch}:
            errors.append(f"qualification batch {bno} did not return exactly its items")
        keys.append(res.key if res else "")
        fixture_by_id = {f["id"]: f for f in CONFORMANCE_FIXTURES}
        for it in batch:
            f = fixture_by_id[it["item_id"]]
            review = parsed.get(f["id"])
            ok = bool(review and review["valid"] and review["verdict"] == f["expected"])
            if ok and f["expected"] == "SAME":
                ok = all(review["protected_properties"].get(p) == "SAME" for p in PROTECTED_PROPERTIES)
            elif ok:
                ok = (review["protected_properties"].get(f["property"]) == "CHANGED" and
                      f["property"] in review["changed_properties"])
            rows.append({"item_id": f["id"], "pattern": f["pattern"], "expected": f["expected"],
                         "property": f["property"], "observed": review["verdict"] if review else "",
                         "status": "PASS" if ok else "REVIEW", "review": review,
                         "issues": review["issues"] if review else ["missing review row"]})
    passed = bool(rows) and not errors and all(r["status"] == "PASS" for r in rows)
    return {"qualified": passed, "fixtures": len(rows), "passed": sum(r["status"] == "PASS" for r in rows),
            "rows": rows, "unqualified_patterns": sorted({r["pattern"] for r in rows if r["status"] != "PASS"}),
            "call_keys": keys, "errors": errors}


def _run_transcoder(ctx, items: list[dict], ceiling_of, tag: str = "transcode") -> dict:
    """Transcode and independently backcheck items in place; return reviewer qualification.

    PASS requires the transcoder's PASS, mechanical conformance, and a valid blind SAME review for
    every protected property.  Every other outcome is REVIEW and keeps the raw fallback available.
    """
    if not items:
        return {"qualified": True, "skipped": "no items", "fixtures": 0, "passed": 0,
                "rows": [], "unqualified_patterns": [], "call_keys": [], "errors": []}
    local_identity = (getattr(ctx.llm, "provider_for", None) is not None
                      and ctx.llm.provider_for("transcoder").kind == "local")
    qualification = ({"qualified": True, "mode": "local_identity", "fixtures": 0, "passed": 0,
                      "rows": [], "unqualified_patterns": [], "call_keys": [], "errors": [],
                      "disclosure": "Local provider returns identity text; no semantic reviewer is claimed."}
                     if local_identity else qualify_conformance(ctx, tag=tag))
    if not qualification["qualified"]:
        patterns = ", ".join(qualification["unqualified_patterns"]) or "malformed or missing fixture reviews"
        reason = f"conformance reviewer failed qualification: {patterns}"
        for it in items:
            it.update(transcoded=it["raw"], status="REVIEW", bindings="", rules="", check=reason,
                      mechanical={}, call_key="", review_call_key="", conformance_qualified=False,
                      conformance={"verdict": "UNSURE", "valid": False, "protected_properties": {},
                                   "changed_properties": [], "reason": reason,
                                   "issues": ["reviewer qualification failed"]})
        return qualification

    lcfg = ctx.cfg["language"]
    dic = ctx.load("language", "02_dictionary/dictionary-entries.json", default={}) or {}
    entries = dic.get("entries", [])
    rule_text = read_text(ctx.p("language", "03_canonicalizer/rulebook.md"))
    rule_text_short = truncate_words(rule_text, int(lcfg.get("rulebook_max_words", 7000)))
    status = ctx.load("language", "LANGUAGE-STATUS.json", default={}) or {}
    reqs, idx = [], []
    for bno, batch in enumerate(chunked(items, int(lcfg.get("transcode_batch", 8)))):
        btext = " ".join(i["raw"] for i in batch)
        rel = relevant_entries(entries, btext)
        dtext = "\n\n".join(e["block"] for e in rel) or "(no dictionary headword occurs in these items)"
        itxt = "\n\n".join(f"ITEM {i['item_id']} · {i['type']}\n{i['raw']}" for i in batch)
        system, user, _ = ctx.prompts.render("transcode.md", DICTIONARY_ID=status.get("dictionary_id", ""),
                                             DICTIONARY=dtext, RULEBOOK_ID=status.get("rulebook_id", ""),
                                             RULEBOOK=rule_text_short, ITEMS=itxt)
        reqs.append(LLMRequest(role="transcoder", system=system, user=user, expect_json=False,
                               tag=f"{tag}:{bno}", meta={"items": batch}))
        idx.append(batch)
    results = ctx.llm.call_many(reqs)
    candidates = []
    for batch, res in zip(idx, results):
        parsed = parse_transcoder(res.text if res else "")
        for it in batch:
            p = parsed.get(it["item_id"])
            if not p or not p["transcoded"]:
                reason = "transcoder returned no block or no transcoded text for this item"
                it.update(transcoded=it["raw"], status="REVIEW", bindings="", rules="", check=reason,
                          mechanical={}, call_key=res.key if res else "", review_call_key="",
                          conformance_qualified=True,
                          conformance={"verdict": "UNSURE", "valid": False, "protected_properties": {},
                                       "changed_properties": [], "reason": reason, "issues": [reason]})
                continue
            mc = mechanical_conformance(it["raw"], p["transcoded"], ceiling_of(it))
            blocking = []
            if p["duplicate"]:
                blocking.append("duplicate transcoder blocks")
            if p["type"] != it["type"]:
                blocking.append(f"transcoder type {p['type']} does not match {it['type']}")
            if p["original"] and re.sub(r"\s+", " ", p["original"]).strip() != re.sub(r"\s+", " ", it["raw"]).strip():
                blocking.append("transcoder Original does not match the raw item")
            if p["status"] != "PASS":
                blocking.append("transcoder status is REVIEW")
            blocking.extend(mc["issues"])
            check = " | ".join(x for x in [p["check"], "; ".join(blocking)] if x)
            it.update(transcoded=p["transcoded"], status="REVIEW", bindings=p["bindings"], rules=p["rules"],
                      check=check, mechanical=mc, call_key=res.key if res else "", review_call_key="",
                      conformance_qualified=True)
            if blocking:
                reason = "not reviewed: " + "; ".join(blocking)
                it["conformance"] = {"verdict": "UNSURE", "valid": False, "protected_properties": {},
                                     "changed_properties": [], "reason": reason, "issues": blocking}
            else:
                reason = "conformance review response was not returned for this item"
                it["conformance"] = {"verdict": "UNSURE", "valid": False, "protected_properties": {},
                                     "changed_properties": [], "reason": reason, "issues": [reason]}
                candidates.append(it)

    if local_identity:
        for it in candidates:
            same = it["transcoded"] == it["raw"]
            it["status"] = "PASS" if same else "REVIEW"
            it["conformance"] = {"verdict": "SAME" if same else "CHANGED", "valid": same,
                                 "protected_properties": {p: "SAME" for p in PROTECTED_PROPERTIES} if same else {},
                                 "changed_properties": [], "semantic_review": "NOT_RUN",
                                 "reason": "local identity text; no semantic rewrite or reviewer",
                                 "issues": []}
        return qualification

    review_size = int(lcfg.get("conformance_batch", 8))
    review_batches = list(chunked(candidates, review_size))
    review_reqs = [_review_request(ctx, batch, f"{tag}:conformance:{bno}")
                   for bno, batch in enumerate(review_batches)]
    reviews = ctx.llm.call_many(review_reqs) if review_reqs else []
    for batch, res in zip(review_batches, reviews):
        parsed, error = _review_rows(res)
        for it in batch:
            review = parsed.get(it["item_id"])
            if not review:
                reason = error or "conformance reviewer returned no row for this item"
                review = {"item_id": it["item_id"], "verdict": "UNSURE", "valid": False,
                          "protected_properties": {}, "changed_properties": [], "reason": reason,
                          "issues": [reason]}
            same = bool(review["valid"] and review["verdict"] == "SAME" and
                        not review["changed_properties"] and
                        all(review["protected_properties"].get(p) == "SAME" for p in PROTECTED_PROPERTIES))
            it["status"] = "PASS" if same else "REVIEW"
            it["conformance"] = review
            it["review_call_key"] = res.key if res else ""
            detail = review["reason"] or review["verdict"] or "no valid conformance verdict"
            if review["issues"]:
                detail += "; " + "; ".join(review["issues"])
            it["check"] = " | ".join(x for x in [it.get("check", ""), "conformance: " + detail] if x)
    return qualification


def _identity_item(it: dict) -> None:
    """Record identity honestly: no rewrite and no semantic-conformance claim."""
    reason = "identity transcoder (language mode off; semantic review not run)"
    it.update(transcoded=it["raw"], status="IDENTITY", bindings="", rules="", check=reason,
              mechanical={}, call_key="", review_call_key="", conformance_qualified=None,
              conformance={"verdict": "IDENTITY", "semantic_review": "NOT_RUN",
                           "protected_properties": {}, "changed_properties": [],
                           "reason": reason, "issues": []})


def transcode_questions(ctx, questions: dict, qids: list[str]) -> dict:
    """Transcode the questions that will be applied to FRDs, before witnesses are built
    (technical specification 1, step 11).  Returns {qid: record} and saves the records.

    The raw question stays the question of record; the transcoded text is a derived form of the
    same question under the same QID.  With ``language.mode: off`` every record is the identity
    (status IDENTITY) and nothing downstream changes."""
    mode = ctx.cfg["language"].get("mode", "off")
    items = [{"item_id": q, "type": "QUESTION", "raw": (questions.get(q) or {}).get("text", "")}
             for q in sorted(set(qids))]
    todo = [it for it in items if it["raw"].strip()]
    qualification = {"qualified": None, "skipped": "identity mode", "fixtures": 0, "passed": 0,
                     "rows": [], "unqualified_patterns": [], "call_keys": [], "errors": []}
    if mode == "off":
        for it in items:
            _identity_item(it)
    else:
        for it in items:
            if not it["raw"].strip():
                reason = "the question has no text"
                it.update(transcoded="", status="REVIEW", bindings="", rules="", check=reason,
                          mechanical={}, call_key="", review_call_key="", conformance_qualified=None,
                          conformance={"verdict": "UNSURE", "valid": False, "protected_properties": {},
                                       "changed_properties": [], "reason": reason, "issues": [reason]})
        qualification = _run_transcoder(ctx, todo, lambda it: None, tag="transcode-question")
    status = ctx.load("language", "LANGUAGE-STATUS.json", default={}) or {}
    ctx.save("witnesses", "01_question-applications/transcoded-questions.json",
             {"mode": mode, "dictionary_id": status.get("dictionary_id"), "rulebook_id": status.get("rulebook_id"),
              "note": "the raw question is the question of record; the transcoded text is a derived form of it "
                      "under the same QID; IDENTITY is explicit and is not a semantic PASS",
              "conformance_qualification": qualification, "items": items, "time": utcnow()}, "transcoded-questions")
    return {it["item_id"]: it for it in items}


def transcode_stage(ctx) -> dict:
    lcfg = ctx.cfg["language"]
    mode = lcfg.get("mode", "off")
    witnesses = ctx.load("witnesses", "05_released/witnesses.json", default=[]) or []
    units = [u for u in (ctx.load("matching", "01_hypothesis-units/units.json", default=[]) or []) if u.get("active")]
    items = ([{"item_id": w["witness_id"], "type": "WITNESS", "raw": w["text"]} for w in witnesses]
             + [{"item_id": u["unit_id"], "type": "HYPOTHESIS", "raw": u["text"]} for u in units])
    # the questions were transcoded before the witnesses were built; they are listed here, apart from
    # the items that go to matching, so that one file shows everything the transcoder produced.  A
    # question is never given to the matcher: matching reads witness and unit texts only.
    questions = (ctx.load("witnesses", "01_question-applications/transcoded-questions.json", default={})
                 or {}).get("items", [])
    qualification = {"qualified": None, "skipped": "identity mode", "fixtures": 0, "passed": 0,
                     "rows": [], "unqualified_patterns": [], "call_keys": [], "errors": []}
    if mode == "off":
        for it in items:
            _identity_item(it)
        ctx.save("transcoding", "transcoded.json",
                 {"mode": "off", "note": "explicit identity; no semantic-conformance PASS claimed",
                  "conformance_qualification": qualification, "items": items, "questions": questions,
                  "time": utcnow()}, "transcoded")
        return {"mode": "off", "items": len(items), "identity": len(items)}
    status = ctx.load("language", "LANGUAGE-STATUS.json", default={}) or {}
    wc = int(ctx.cfg["witness"].get("transcoded_ceiling", 80))
    qualification = _run_transcoder(ctx, items, lambda it: wc if it["type"] == "WITNESS" else None)
    ctx.save("transcoding", "transcoded.json",
             {"mode": mode, "dictionary_id": status.get("dictionary_id"), "rulebook_id": status.get("rulebook_id"),
              "conformance_qualification": qualification, "items": items, "questions": questions,
              "time": utcnow()}, "transcoded")
    return {"mode": mode, "items": len(items), "pass": sum(1 for i in items if i["status"] == "PASS"),
            "review": sum(1 for i in items if i["status"] == "REVIEW"),
            "conformance_qualified": qualification["qualified"],
            "questions": len(questions), "questions_pass": sum(1 for i in questions if i.get("status") == "PASS")}
