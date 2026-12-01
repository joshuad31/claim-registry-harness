# Handoff — Claim Registry compiler-conformance review

Date: 2026-12-01  
Canonical repository: `C:\Users\joshu\Desktop\FINAL SPECIFICATION DOCUMENTS\claim-registry-harness`  
Current `main`: `b50443cbe344cd08d06dbc17e94ee0853ff7f98b` (`independent compiler-conformance review`)  
Parent: `8c74a242f44dd674d5e2050a5483635a7d878b38` (`Updates to claim registry`)

## Purpose of this handoff

Resume safely after a long session without relying on chat context. The evidence-distillation harness has substantive repairs and an independent requirement-compiler conformance review. The next scientific milestone is not more prompt tuning: it is repairing the 40 legacy quotation records and completing one properly budgeted pilot, followed by a direct NotebookLM comparison.

## Completed repairs

### Committed in `8c74a24`

- Disclaimer validation checks both generated unit text and its `source_quote`, preventing a quoted disclaimer from being inverted into a mandatory finding.
- Reading slots with zero eligible witness pairs are `NOT_JUDGED`, not `UNCOVERED`; fully quarantined evidence remains `QUOTATION_REVIEW_REQUIRED`.
- Current quotation audits use configured `frd.quote_min_ratio`; the threshold is part of the audit cache key.

### Committed in `b50443c`

- Added `unit_reviewer` role and `claimreg/prompts/compiler_review.md`.
- Added `claimreg/compiler_review.py` with fail-closed review parsing.
- Fresh API requirement compilations receive an independent conformance review before matching.
- Review covers Boolean logic, negation, modality, actor/action, scope, added obligations, omitted necessary clauses, and anchor applicability.
- A non-PASS, missing, malformed, or uncertain review allows one bounded compiler correction and one re-review.
- Persistent failure saves diagnostics, deactivates proposed units, raises the units stage, and prevents matching.
- Review verdict, reasoning, issues, model and call key are saved in `01_hypothesis-units/compilation.json`.
- `HYPOTHESIS-REQUIREMENTS.md/.json` and the report fallback display reviewer reasoning.
- `unit_reviewer` follows `unit_deriver` routing unless separately configured.
- Local deterministic compilation remains unchanged.

## Validation evidence

- Focused compiler/review/pipeline suite: **61 tests passed**.
- Full `python -B cr.py selftest`: **471 tests passed, 1 skipped** in 366.317 seconds.
- All **22 protected specification/personality hashes unchanged**.
- No paid model calls were made for these repairs.
- Logs:
  - `C:\Users\joshu\Desktop\FINAL SPECIFICATION DOCUMENTS\compiler-conformance-selftest.out.txt`
  - `C:\Users\joshu\Desktop\FINAL SPECIFICATION DOCUMENTS\compiler-conformance-selftest.err.txt`
- Integration record:
  - `C:\Users\joshu\Desktop\FINAL SPECIFICATION DOCUMENTS\claim-registry-harness\docs\INTEGRATION-2026-12-01.md`

## Main files for the compiler-conformance commit

- `claimreg/compiler_review.py`
- `claimreg/prompts/compiler_review.md`
- `claimreg/config.py`
- `claimreg/units.py`
- `claimreg/requirements.py`
- `claimreg/report.py`
- `tests/test_compiler_review.py`
- `tests/test_compiler_fidelity.py`
- `tests/test_premises.py`
- `tests/test_requirements.py`
- `docs/INTEGRATION-2026-12-01.md`

## Archived A2 pilot state

Pilot: `C:\Users\joshu\Documents\claim registry\LEVO-replay\02_RUNS\RUN-LEVO-A2-DEEPSEEK-PILOT-20261201`

- 45 units generated; 41 active.
- 331 PASS / 30 REVIEW transcoding items.
- Matcher qualification 24/24 for both passes.
- 1,091 matching pairs scheduled; 796 missing both judgments; 81 one-pass-only.
- No complete A2 coverage set; zero crux candidates.
- Final assessment explicitly skipped.
- Spend: **$9.078031 across 987 calls**, within the user's $10 approval.
- 344 retained FRDs rechecked: 304 passed; **40 legacy quotations failed** the stricter checker.
- Regenerated reading packets quarantine the 40 failures and label unresolved matching as `NOT_JUDGED`.
- Pilot validation summary:
  - `C:\Users\joshu\Documents\claim registry\PILOT-VALIDATION-2026-12-01.json`

The pilot demonstrates pipeline operation and failure handling. It does **not** demonstrate a successful full-scale evidence-distillation result.

## Next steps, in order

1. Check GitHub Desktop for a clean working tree before new edits. Do not assume chat-visible files are committed.
2. Repair or regenerate the 40 failed legacy FRD quotations on an explicit successor run. Preserve the originals and quarantine history.
3. Rebuild dependent witnesses/matches/coverage only after quotation repair.
4. Authorize a new budget or reduced matching scope before any paid rerun. Do not silently raise budgets.
5. Complete one representative pilot with enough matching judgments to produce a useful reading packet.
6. Only then perform the direct NotebookLM comparison, using the specified Chrome profile.

## Constraints and operating notes

- Do not edit ACH_Eval, gauge 64, protected prompts, research memories, or historical research results.
- Repository policy prohibits Claude/Anthropic agents from editing this repository or receiving delegated edits.
- No live NotebookLM session was used for these repairs.
- Existing long-running Python processes do not hot-reload source changes; stop/resume deliberately through the normal saved-state workflow.
- The compiler-conformance review is an independent model review, not proof of correct interpretation. The readable hypothesis-to-requirement mapping remains essential.
- The reviewer uses the same provider/model as `unit_deriver` by default; route `unit_reviewer` separately if independent model review is desired.

## Quick verification command

```powershell
cd "C:\Users\joshu\Desktop\FINAL SPECIFICATION DOCUMENTS\claim-registry-harness"
python -B cr.py selftest
```

Expected current result: `Ran 471 tests`, `OK (skipped=1)`.
