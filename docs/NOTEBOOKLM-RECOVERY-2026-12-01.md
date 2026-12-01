# NotebookLM recovery repair — December 1, 2026

The reported failures involved the Playwright driver, not a preserved browser extension. Source evidence established that some automated requests completed, while other notebooks stalled. It did not establish a single Google-side cause or a general account concurrency restriction.

## Repaired behavior

- Restart recovery processes every outstanding claim for the lane. A missing chat turn receives a hydration grace period and then an explicit `INCOMPLETE` record instead of remaining claimed without an active job. That attempt is not silently submitted again.
- Actual submit timing and the number of pre-existing identical turns are saved in the claim. Legacy claims remain recoverable. Old completed answers receive time for completion checks even when their original submit time predates the generation limit.
- Question matching uses the complete normalized question, preserving Markdown normalization. New sends exclude pre-existing identical turns; a shared first 90 characters cannot select an unrelated old answer.
- Completion requires the rendered copy/completion control and unchanged text for three elapsed seconds. Equal-length text changes reset stability. A timeout cannot become a successful empty or unsettled answer.
- Pending capture retains its job until its result reaches browser storage or disk. A restart acknowledges existing disk captures, and Python harvesting preserves an already saved attempt.
- Lanes blocked by an older unfinished chat publish `WAITING_CHAT`, wait for the configured limit, request one reload, and then become `BLOCKED` if the problem persists. When every lane is blocked the driver exits with an explanation; queued work remains available. Chat history, notebooks and selected sources are retained.
- Python directly ticks every lane, supplementing browser timers. Tabs resolving to different origins are rejected rather than silently using separate shared queues.
- New-run job/claim reset is transactional rather than relying on potentially blocked IndexedDB deletion. Database handles are closed; old pending browser captures are retained under `crl_archive:` keys.
- Status exposes notes, errors, elapsed waits, generation duration and answer size. Progress logs flush and append to `driver-events.log`. The relay distinguishes blocked/waiting old chats from active questions when releasing grading backlog.
- Chrome's sandbox is enabled on Windows through Playwright's supported `chromium_sandbox` option. This addresses the default unsupported-flag banner; it is not evidence that the banner caused the stalls.

## Preservation

The source-question firewall, minimum answer-length instructions, Investigator/Manager separation, ACH_Eval and its gauge are unchanged. This repair does not shorten research questions, clear chats on a schedule, change source selection, or infer retrieval completeness from a finished answer.

## Validation

- Existing local-browser end-to-end test: passed, including backlog pacing, reload recovery, tool-output flags, repeated-run isolation and STOP.
- Nine new local Chrome regressions: passed. They cover four-lane capture, multiple missing-turn claims, old completed-answer recovery, persistent stale-chat blocking, STOP with an unowned busy chat, a 193-second unfinished generation, conservative timeout status, elapsed text stability, question identity, and storage-failure retention.
- Seven driver-state/integration tests: passed, including relay backlog accounting, capture immutability and flushed logging.
- All 22 protected specification/personality hashes match the established integration manifest.
- Final `python -B cr.py selftest`: **493 cases, OK, 10 browser cases skipped** in 370.609 seconds. This executes 483 passing offline cases. All 10 browser cases (the existing end-to-end test and nine new regressions) passed when run explicitly in Chrome.
- JavaScript syntax (`node --check`) and `git diff --check` passed. Final selftest logs are `.tmp/notebooklm-repair-live-20261201/selftest-final.out.log` and `.err.log`.

Live validation artifacts are in `.tmp/notebooklm-repair-live-20261201/`. The live batch uses the four notebooks supplied in the troubleshooting report, one valid source-specific question per notebook, and the unchanged 720-second generation limit. It measures transport and capture, not scientific adequacy, retrieval recall, or sustained graded throughput. No paid model API calls are used.

## Live results

The visible-Chrome batch ran from 12:13:28 to 12:18:34 America/Chicago. All four questions were submitted between 12:13:36 and 12:13:37 and produced saved `COMPLETE` records:

- confounds-1: 295 seconds, 16,086 UTF-16 code units, 2,232 whitespace-delimited words.
- confounds-2: 110 seconds, 18,176 UTF-16 code units, 2,460 words.
- confounds-3: 110 seconds, 14,842 UTF-16 code units, 1,918 words.
- confounds-4: 102 seconds, 12,949 UTF-16 code units, 1,686 words.

All records preserve the queued question exactly, identify its rendered user turn, and name the requested source. No known tool-output pattern was detected. Answer-size metadata matches JavaScript's UTF-16 length; Python code-point length differs where answers contain supplementary Unicode characters. Scientific quotation fidelity was not assessed in this transport check.

A passive restart of the same run then passed: all four answer hashes remained unchanged, all four lanes were free, and zero `GenerateFreeFormStreamed` requests were observed. No question was added for that check. The diagnostic browser closed after its completed checks.

The fourth notebook's 295-second completion demonstrates why a 180-second diagnostic cutoff would have interrupted a working answer. These results do not establish that every earlier stall had the same cause, or isolate the effect of each repair from service-side variability.

Evidence: `json/live-summary.json`, `json/resume-summary.json`, `json/capture-audit.json`, and `answers/json/driver-events.log` inside the live-validation artifact directory.
