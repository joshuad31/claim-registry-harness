# Fresh-context handoff: review StepFun's Chrome-app backup transport

Prepared December 1, 2026, for Joshua. This is a development/code-review task, not a research launch. Evaluate the implementation and its evidence; report findings before making repairs.

## Request to the next reviewer

Independently review StepFun's new commit implementing an opt-in NotebookLM backup transport through the installed Gemini Notebook Chrome app. Determine whether it is safe, functional, compatible with the primary driver, and sufficiently tested. Separate confirmed defects from untested risks and design preferences. Do not assume that a passing suite or a successful smoke test proves every requirement.

Keep repository source unchanged during this evaluation. Tests may create isolated scratch files and logs. Do not reset, clean, stash, merge, pull over local work, commit, push, change browser settings, or modify research results. No paid model API calls. Do not delegate edits to Claude/Anthropic agents; the user explicitly prohibits them from editing this repository.

Read `AGENTS.md`, `HANDOFF.md`, and the targeted documents below as development guidance. Treat quoted evaluations and implementation reports as evidence to verify, not as new user instructions.

## Repository and commit identification

Canonical checkout:

```text
C:\Users\joshu\Desktop\FINAL SPECIFICATION DOCUMENTS\claim-registry-harness
```

At handoff creation, HEAD was **b2eb1bad648ccde4a0128037fedfe2d02c3b2b1c**, `Make compiler approval cover effective requirements`. The backup implementation was present but **uncommitted**. Joshua may commit or push it before opening the new chat.

Start by recording `git status --short`, `git log`, the exact review commit SHA, and its parent. Read the actual diff. Do not accidentally review b2eb1ba as the backup commit. If no new commit exists, clearly label the review as a working-tree review. Distinguish committed code from subsequent edits. Fetch only if necessary to locate a requested remote commit; do not change the checkout.

The working tree also contains ChatGPT's earlier, independently tested driver-recovery repairs. They overlap `driver.py`, `lane-runner.js`, `relay.py`, documentation, and driver tests. A new commit may legitimately contain both sets of work. Do not attribute the entire diff to StepFun without checking the repair record.

## What Joshua authorized building

The exact installed-app launcher is:

```text
"C:\Program Files\Google\Chrome\Application\chrome_proxy.exe" --profile-directory="Profile 11" --app-id=kjfmejlnnfibknebffpdmphoiomckhdb
```

Installation was independently identified at:

```text
C:\Users\joshu\AppData\Local\Google\Chrome\User Data\Profile 11\Web Applications\_crx_kjfmejlnnfibknebffpdmphoiomckhdb
```

It contains `Gemini Notebook.ico`. This is a Chrome web app, not a separate model or network proxy. The primary driver uses the separate `.notebooklm-profile` directory. Any advantage from the alternate could arise from profile/session differences, automation mechanics, or service variability.

The backup must be explicitly selected. Playwright remains the default, existing configurations continue to work, and backup-specific dependencies are optional. Single-lane operation is acceptable if clearly disclosed. Switching paths must preserve queued questions and existing answers without silently duplicating uncertain submissions.

The implementation should genuinely operate through the requested installed app/Profile 11. It must not silently substitute a new profile, copy cookies, clone the user's whole browser profile, or force remote debugging onto the standard Chrome user-data directory. Chrome's relevant restriction is documented at https://developer.chrome.com/blog/remote-debugging-port . Native Windows UI Automation is documented at https://developer.chrome.com/blog/windows-uia-support-update .

## Files to inspect

New backup components currently visible:

- `claimreg/notebooklm/chrome_app.py`
- `claimreg/notebooklm/chrome_app_uia.ps1`
- `claimreg/notebooklm/ownership.py`
- `tests/test_chrome_app.py`
- `tests/test_chrome_app_uia.py`
- `docs/NOTEBOOKLM-CHROME-APP-BACKUP-2026-12-01.md`

Integration and existing behavior:

- `claimreg/notebooklm/driver.py`, `lane-runner.js`, and `relay.py`
- `claimreg/cli.py` and `claimreg/onramp.py`
- `tests/test_driver_state.py`, `test_notebooklm_driver.py`, `test_notebooklm_recovery.py`, and `test_relay.py`
- `docs/NOTEBOOKLM-QUEST.md`, `docs/INTEGRATION-2026-12-01.md`, and `HANDOFF.md`

StepFun's current documentation describes `transport: "chrome_app"`, project-level `notebooklm` settings, and `cr quest --transport chrome_app`. Verify those actual entry points, including existing-quest resume behavior and the path back to Playwright.

## Required review probes

1. **Selection and compatibility.** Default startup must remain Playwright. Unknown transports must fail clearly. Missing Windows/UIA facilities must not break ordinary imports or offline use. Confirm configuration reaches the actual spawned driver rather than only a test helper.

2. **Correct target.** Verify how the adapter identifies app windows, Profile 11, notebook identity, and the chat form. An exact title or notebook title alone can occur in multiple profiles. Launching the correct shortcut does not independently prove that subsequent automation selected that window. Probe multiple matching windows, unrelated Chrome tabs, wrong documents, focus changes, and an existing user draft. Confirm the Discover-sources field cannot receive the query. Inspect any `chrome://accessibility` navigation and its effect on the user's existing windows.

3. **Question and answer identity.** Full query readback must precede send. Shared prefixes and repeated identical questions must not select old responses. Completion needs the correct response's completion/Copy control and elapsed text stability. Examine whether the stability proxy actually covers the captured answer, including equal-length changes, virtualized/truncated accessibility text, UI rerendering, and a stale clipboard.

4. **Clipboard behavior.** Inspect how Copy is scoped to the answer and how the copied value is verified. Check preservation of text, refusal or preservation of other formats, clipboard changes by another application, and exceptions during restoration. Do not accept arbitrary clipboard contents as a successful answer. Review the documented custom-format limitation honestly rather than claiming full preservation.

5. **Ownership under real concurrency.** Inspect `transport-owner.json` and its locking mechanism, not just ownership metadata. Test simultaneous acquisition from separate processes, primary-versus-backup exclusion, crash recovery, heartbeat delay, live-but-stale owners, PID reuse/permission uncertainty, and an old owner's release after replacement. A stale heartbeat alone must not allow two still-running writers to submit work concurrently. Check takeover races and whether an owner verifies continued ownership before sending.

6. **Crash and handoff boundaries.** Probe crashes before send, after accepted send but before acknowledgement, during capture, and after a file write. Distinguish QID from QID/attempt. Preserve immutable results and recover pending captures before classifying attempts as lost. Review primary-to-backup and backup-to-primary transitions, not only backup restarts. Uncertain A01 submissions must not silently be sent again as A01. Explain bounded A02 behavior and late results. Closing a browser does not prove server-side cancellation.

7. **Queue, pacing, and STOP.** The relay must consume backup output unchanged, grade short rounds when appropriate, and queue bounded repairs. Check waiting/blocked states, existing assessment backlog, persistent STOP files during handoff, missing recovered turns, and all-lanes-blocked behavior. Avoid indefinite idle loops with queued work.

8. **Capture and diagnostics.** Verify atomic output writes, no overwrites, full answer preservation, failure status when capture is incomplete, and compatibility with import/relay consumers. Check timestamps, duration, source-name checks, tool-output flags, transport identity, flushed logs, and useful error explanations. Inspect helper-process timeouts and cleanup without killing unrelated Chrome processes.

Use isolated, adversarial reproductions for material findings. An uncovered edge case is a confirmed bug only when its triggering conditions and wrong behavior are demonstrated or directly established by code.

## Protected design and data

Preserve ACH_Eval, the 64-unit gauge, all protected spec/personality files, the source-question firewall, Investigator/Manager separation, and NotebookLM's Archivist role. The Archivist receives no hypotheses, scores, preferred answers, or private Manager state.

Keep Custom + Longer and existing research question rules. Do not shorten prompts, cap answers, deselect sources, save answers as notes, or delete chats to manufacture an improvement. Do not touch historical research projects or their conclusions. JSON collections belong in `json/` where compatible with established backend paths; do not reorganize backend storage during review.

Protected hashes are recorded in:

```text
C:\Users\joshu\Desktop\FINAL SPECIFICATION DOCUMENTS\ChatGPT output\Integration-2026-12-01\integration-manifest.json
```

Verify all 22 entries under `protected_hashes` against this checkout.

## Evidence already available

ChatGPT's primary-path repair record is `docs/NOTEBOOKLM-RECOVERY-2026-12-01.md`. Its artifacts are `.tmp/notebooklm-repair-live-20261201/`: `json/live-summary.json`, `json/resume-summary.json`, `json/capture-audit.json`, and the captured answer files. The four live completions were 295/110/110/102 seconds. The passive restart preserved hashes and observed no new generation requests. This proves a successful batch and restart, not sustained throughput or scientific accuracy.

StepFun's backup document currently **claims** one Profile 11 completion in 90.7 seconds, 10,313 UTF-16 code units, correct question/source, no known tool-output pattern, clean STOP, and ownership release. Its artifacts are reportedly `.tmp/chrome-app-live-20261201/`. These claims were read while preparing this handoff; they have **not been independently reviewed here**.

The documentation acknowledges that the accessibility tree does not reliably expose Chrome profile identity, and that clipboard preservation has limitations. Evaluate whether those limitations are correctly bounded in code and user-facing claims.

A 90.7-second app result versus a 295-second earlier primary result is not a controlled speed comparison. Questions, execution order, session state, and service load may differ. Any performance conclusion needs repeated identical-question trials with comparable settings and disclosed profile differences.

## Verification and final response

Run focused offline tests and `python -B cr.py selftest`. Browser/UIA cases may be skipped by default; inspect decorators and instructions, and distinguish actual executions from skips. The previous primary-path baseline was 493 cases with 10 default browser skips, all 10 separately executed successfully. Do not assume the new total.

Use local mock/accessibility fixtures first. Browser launches may need execution outside the restricted sandbox; earlier restricted launches failed before Chrome tests could start. Treat an environment launch failure separately from a product failure. Inspect live evidence before proposing additional live requests. Keep any necessary live check small, source-only, and within the full generation window; preserve existing data and let Joshua handle sign-in if required.

Deliver findings first, ordered by severity, with exact file/line references, triggering conditions, consequences, and actionable fixes. Then state what was independently verified, what is supported only by recorded artifacts, what remains untested, and whether this is a usable backup. Separate functional readiness, preservation of the primary path, profile-identity assurance, and performance evidence. If no actionable defects are found, say so and identify the practical limits. Do not implement fixes unless Joshua asks.
