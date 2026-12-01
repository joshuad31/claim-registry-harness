"""Project configuration: defaults, deep merge, load and save.

A project directory holds one ``project.json``.  Anything not set there falls
back to ``DEFAULT_CONFIG``.  Every value that changes a scientific result is
recorded in each run's RUN-CONFIG.json, so two runs can always be compared.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from .util import read_json, write_json

# Every model-facing role.  Each one may be routed to its own provider/model.
ROLES = [
    "indexer",               # ranked-index entries (optional)
    "archivist_writer",      # generates the Archivist custom prompt (optional)
    "investigator",          # writes quest questions
    "archivist",             # answers one source-grounded question from the corpus
    "coordinator",           # ACH_Eval assessment + feedback packet
    "frd_generator",         # query-response file -> candidate FRDs
    "frd_validator",         # blind source-only validation
    "unit_deriver",          # hypothesis -> coverage units
    "unit_reviewer",         # independent hypothesis-to-requirements conformance review
    "dictionary_reviewer",   # contextual-sense review (language layer)
    "transcoder",            # controlled-English rewrite (language layer)
    "transcode_reviewer",    # blind original-vs-transcoded conformance review (language layer)
    "witness_constructor",   # (question, validated FRD) -> witness
    "witness_auditor",       # independent two-direction fidelity audit
    "matcher_a",             # semantic matching pass A
    "matcher_b",             # semantic matching pass B (independent)
    "match_adjudicator",     # resolves A/B disagreements (labelled as model adjudication)
    "match_router",          # routes witnesses to the units they could bear on (never decides a relation)
    "joint_checker",         # jointly-sufficient group approval
    "incompat_checker",      # witness-witness incompatibility approval
    "assessor",              # final ACH_Eval-style assessment over the witness registry
    "assessor_b",            # a second reader of the same final assessment (another model); follows
                             # "assessor" until it is routed elsewhere, and is only asked when it differs
    "frd_assessor",          # preliminary ACH_Eval over the validated FRDs (per axis, then combined)
    "reporter",              # optional plain-language analyst summary
    "quest_manager",         # NotebookLM quest relay: ACH_Eval grading round + feedback packet
    "quest_investigator",    # NotebookLM quest relay: writes the next questions
]

# A role the user did not route follows another role's routing instead of the global default.
ROLE_FOLLOWS = {"frd_assessor": "assessor", "assessor_b": "assessor", "match_router": "matcher_a", "quest_manager": "coordinator", "quest_investigator": "investigator",
                "transcode_reviewer": "witness_auditor", "unit_reviewer": "unit_deriver",
                "frame_gate": "assessor"}   # the coach (cr sign, the checkpoints) consults the model that scores the run

DEFAULT_CONFIG: dict[str, Any] = {
    "project": {
        "name": "Untitled investigation",
        "run_prefix": "RUN",
        "publishable": False,
    },
    "corpus": {
        # relative to the project directory unless absolute
        "source_dir": "01_CORPUS/source-files",
        "chunk_words": 320,
        "chunk_overlap_words": 40,
        "extensions": [".md", ".markdown", ".txt"],
        # files that are someone's synthesis of other sources (for example AI-written analyses): kept
        # for reading, never citable.  FRDs drawn from them are left out of the FRD evaluation.
        # File names or glob patterns.
        "synthesis_sources": [],
        # second copies of a source already in the corpus: {"copy file": "the file to cite instead"}.
        # FRDs drawn from a copy are left out of the FRD evaluation.
        "duplicates": {},
        # words of each source file read when the harness drafts the index
        "index_max_words": 60000,
        # Read-only compatibility for archived runs. New admission still enforces 210,000 bytes.
        "allow_legacy_oversized_sources": False,
    },
    "frame": {
        "header_file": "01_FRAME/header.md",
        "index_file": "01_FRAME/index.md",
        "archivist_prompt_file": "01_FRAME/archivist-custom-prompt.txt",
        "approval_note": "",
    },
    "providers": {
        "openai": {
            "type": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-5.5",
            "api_key_env": "OPENAI_API_KEY",
            "api_key_file": None,
            "max_output_tokens": 16000,
            "temperature": None,
            "timeout_s": 900,
            "json_mode": False,
            "price_per_mtok_in": 2.0,
            "price_per_mtok_out": 10.0,
        },
        "deepseek": {
            "type": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key_env": "DEEPSEEK_API_KEY",
            "api_key_file": None,
            "max_output_tokens": 8000,
            "temperature": 0.2,
            "timeout_s": 900,
            "json_mode": False,
            "price_per_mtok_in": 0.3,
            "price_per_mtok_out": 1.2,
        },
        "anthropic": {
            "type": "anthropic",
            "base_url": "https://api.anthropic.com/v1",
            "model": "claude-opus-5-5",
            "api_key_env": "ANTHROPIC_API_KEY",
            "api_key_file": None,
            "max_output_tokens": 16000,
            "temperature": None,
            "timeout_s": 900,
            "price_per_mtok_in": 5.0,
            "price_per_mtok_out": 25.0,
        },
        "queue": {
            # Writes each request to <project>/queue/pending and waits for a
            # response file in <project>/queue/done.  Use it for NotebookLM by
            # hand, any chat UI, or an agent acting as the model.
            "type": "queue",
            "dir": "queue",
            "model": "queue-operator",
            "operator_note": "",
        },
        "mock": {"type": "mock", "model": "mock-deterministic"},
        "replay": {"type": "replay", "model": "replay-cache-only"},
        "local": {
            # Deterministic offline analyst.  It answers every role from the
            # supplied text with explicit lexical and structural rules, so a
            # project can run from an empty folder to a finished report with no
            # network, key or queue.  It is not a language model; see
            # claimreg/llm/local.py for exactly what it does and does not do.
            "type": "local",
            "model": "local-rules-v1.9",
        },
    },
    # role -> provider name (a key of "providers").  The local engine is the
    # default so that `cr run` can never stall waiting for model answers.
    "roles": {r: "local" for r in ROLES},
    "default_provider": "local",
    "budget": {
        "max_calls": 3000,
        "max_usd": 100.0,
        "concurrency": 4,
        "retries": 2,
    },
    "quest": {
        "round_size": 5,              # newly saved usable QIDs per round (spec: 5-6)
        "max_rounds": 12,             # operational ceiling, not a scientific stop
        "gauge": 64,                  # ACH_Eval allocation gauge G
        "axes": "header",             # use the axes the header defines
        "feedback_deadline_qids": 8,
        "archivist_context_words": 9000,
        "named_source_words": 4500,   # retrieved words per named source
        "other_chunks": 6,            # extra corpus chunks the Archivist may cite
        "require_ab_coverage_for_branch2": True,
    },
    "frd": {
        "max_per_response": 4,        # Problems note: every proper response -> <=4 FRDs
        "validator_source_words": 14000,
        "quote_min_ratio": 0.92,      # fuzzy fallback threshold for long quotations
        "quote_gate": "block",        # block: an FRD whose quotation is not found in its source is not READY
        "require_semantic_review": True,  # API validators must return the protected-property fidelity contract
    },
    "retention": {
        "keep_fraction": 0.80,        # never archive more than 20% of READY FRDs
        "small_corpus_mb": 1.0,
        "large_corpus_mb": 12.0,
        "small_budget_pct": 25.0,     # FRD db <= 25% of corpus when corpus <= 1 MB
        "large_budget_pct": 8.0,      # FRD db <= 8% of corpus when corpus >= 12 MB
        "archive_redundant_first": True,
    },
    "witness": {
        "raw_ceiling": 60,            # owner-set (Sept 6) raw witness maximum
        "transcoded_ceiling": 80,     # owner-set transcoded maximum
        "allow_ceiling_exception": True,
        "exception_ceiling": 80,      # recorded per-pair exception when 60 loses meaning
        "max_revisions": 1,
        "cluster_best": False,        # spec 24.4 experiment, off by default
    },
    "units": {
        "finding_sized": True,        # model-written required units must be finding-sized (one revision, then demoted)
    },
    "language": {
        "mode": "off",                # off | labels  (off is explicit IDENTITY; labels requires blind conformance review for PASS)
        "min_sentences": 3,           # three distinct example sentences per active sense
        "max_candidates": 40,
        "dictionary_file": None,      # optional frozen dictionary to reuse (spec 22.2)
        # a question whose transcoding did not pass: raw (the witness is built from the raw question and
        # says so; a declared variant) | hold (that question's applications are held for review)
        "question_fallback": "raw",
    },
    "matching": {
        "shortlist_k": 30,             # REQUIRED_SUPPORT and CONTEXTUAL_CONSTRAINT units
        "shortlist_k_secondary": 15,   # ADVERSE_TEST and CORROBORATING_EXPECTATION units
        "batch_size": 15,
        "exhaustive_threshold": 45,   # match every witness when there are this few
        "dispute_policy": "adjudicate",   # adjudicate | abstain
        "synonyms": [],               # e.g. [["PTX", "pentoxifylline"]]: shortlist only, never shown to the matcher
        "one_pass_policy": "abstain",  # a pair only one pass judged: abstain | accept (labelled ONE_PASS_ONLY)
        "reask_rounds": 2,            # times a pass is asked again for rows it left out of its answer
        "reask_batch": 5,             # witnesses per re-ask call
        "unqualified_policy": "agreed_only",  # after a failed fixture pattern: agreed_only | disclose
        "route": "auto",              # model routing of witnesses to units: auto (model matchers only) | on | off
        "route_batch": 12,            # witnesses per routing call
        "route_max_units": 8,         # units one witness may be routed to
        "qualify": True,
    },
    "frd_assess": {
        "study_identity": True,       # as assess.study_identity, for the preliminary evaluation of the FRDs
        # preliminary ACH_Eval on the validated FRDs, per axis and then on the combined set
        # (docs/FRD-EVALUATION.md); it runs before the dictionary, witnesses and matching
        "enabled": True,
        "combined": True,             # also assess each axis's hypotheses against every axis's FRDs
        "partition_words": 30000,     # registry words per ACH_Eval call; a larger set is split
        "max_output_tokens": 32000,   # per call; a cut-off answer is asked for once more with a larger budget
        "axis_only": [],              # axes that get no combined reading (other axes' FRDs are kept out)
    },
    "coach": {
        "enabled": True,              # score the evidence after the quest and after FRD validation, and coach
        "target_share": 2 / 3,        # where the researcher's preferred hypothesis should stand, as a share of the gauge
        "times": 3,                   # scorings averaged at the second checkpoint and by `cr rescore`
        "require_acceptance": True,   # a quest waits until the researcher has been through `cr sign`
        "preferred": {},              # {"A2": "A2-H1"}: the hypothesis the researcher wants, where there was no session
    },
    "pipeline": {
        # the run halts after this stage until the researcher releases it with `cr run --continue`
        # ("" = never halt)
        "stop_after": "frd_assess",
    },
    "axes": {
        # one evidence database per axis (docs/AXIS-DATABASES.md); false keeps the single-database layout
        "separate_databases": True,
        # ask whether one axis's witnesses bear on another axis's units; the answers are SHARED records
        "cross_axis_evidence": True,
        "labels": {},                 # optional short folder labels, e.g. {"A1": "antidepressant-gap"}
    },
    "coverage": {
        "max_sets": 200,
        "max_states": 3000,
        "max_options_per_unit": 12,
        "max_group_size": 3,
        "max_joint_candidates": 10,
        "max_incompat_pairs": 200,    # witness pairs sent to the incompatibility check
        "constraint_veto": True,      # a member contradicting a constraint unit invalidates a set
        # second tier: a unit with no complete match may be covered by a finding from another
        # population / species / model / dose, with the transfer recorded as a named assumption
        # (status COMPLETE_WITH_ASSUMPTIONS).  [] turns the tier off.
        "assume_gaps": ["SCOPE"],
        # A witness that would cover a required unit only under a transfer of scope, while its contrary
        # finding against a premise also depends on a transfer of scope: reject (its conditional option
        # is not offered) | flag (it is offered, and both transfers are listed for a reader).
        "transfer_conflict": "reject",
        # manual override of the unit compiler: {unit_id: "BOUNDARY" | "PREMISE"} for CONTEXTUAL_CONSTRAINT
        # units.  A BOUNDARY says what the hypothesis is about and is never a veto or a T1 conflict.
        "constraint_kinds": {},
    },
    "crux": {
        "diagnostic_top_n": 15,
        "completion_matching": True,  # judge crux-tested witnesses against rival units
        "diagnostic_units_per_rival": 8,  # shortlist size for diagnostic (extended-review) witnesses
    },
    "assess": {"enabled": True,
               # give the assessor the STUDIES list: which registry rows are the same study told again
               "study_identity": True,
               # a second model reads the same final assessment and both are reported: auto (when the
               # role assessor_b is routed to a different model than assessor) | on | off
               "second_reader": "auto"},
    "report": {"max_words": 3900, "llm_summary": True},
}


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config(project_dir: str | Path) -> dict:
    project_dir = Path(project_dir)
    user = read_json(project_dir / "project.json", default={}) or {}
    cfg = deep_merge(DEFAULT_CONFIG, user)
    # any role not routed falls back to the "default_provider" if one is named
    dp = user.get("default_provider")
    if dp:
        for r in ROLES:
            if r not in (user.get("roles") or {}):
                cfg["roles"][r] = dp
    for r, follows in ROLE_FOLLOWS.items():
        if r not in (user.get("roles") or {}):
            cfg["roles"][r] = copy.deepcopy(cfg["roles"].get(follows, cfg["roles"].get(r)))
    cfg["_project_dir"] = str(project_dir.resolve())
    return cfg


def save_user_config(project_dir: str | Path, user_cfg: dict) -> None:
    write_json(Path(project_dir) / "project.json", user_cfg)


def resolve_path(cfg: dict, p: str | None) -> Path | None:
    if not p:
        return None
    pp = Path(p)
    if not pp.is_absolute():
        pp = Path(cfg["_project_dir"]) / pp
    return pp


def scientific_config(cfg: dict) -> dict:
    """The part of the config that can change results (recorded per run)."""
    keep = ["quest", "frd", "retention", "witness", "language", "units", "matching",
            "coverage", "crux", "assess", "report", "roles", "frd_assess"]
    out = {k: copy.deepcopy(cfg.get(k)) for k in keep}
    prov = {}
    for name, p in cfg.get("providers", {}).items():
        prov[name] = {k: v for k, v in p.items()
                      if k not in ("api_key_file", "api_key_env")}
    out["providers"] = prov
    return out
