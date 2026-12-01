# NotebookLM Chrome-app backup transport — December 1, 2026

## Purpose

`chrome_app` is an opt-in, backup-only Windows transport for NotebookLM. It operates through the installed Gemini Notebook web app in Chrome `Profile 11`:

```text
C:\Program Files\Google\Chrome\Application\chrome_proxy.exe --profile-directory="Profile 11" --app-id=kjfmejlnnfibknebffpdmphoiomckhdb
```

The Playwright driver remains the default. Existing configurations without `transport` retain their current behavior.

The backup uses Windows UI Automation through `claimreg/notebooklm/chrome_app_uia.ps1`. It does not use Chrome remote debugging, copy authentication cookies, clone the browser profile, or require Playwright/pywinauto. PowerShell and the Windows UI Automation assemblies are built-in dependencies and are loaded only when this transport is selected.

## Enable

Set the project’s `notebooklm` configuration before creating a quest:

```json
{
  "notebooklm": {
    "transport": "chrome_app",
    "notebooks": ["https://notebook.google.com/notebook/<id>"],
    "chrome_app": {
      "launcher": "C:\\Program Files\\Google\\Chrome\\Application\\chrome_proxy.exe",
      "profile_directory": "Profile 11",
      "app_id": "kjfmejlnnfibknebffpdmphoiomckhdb",
      "window_title": "Exact notebook window title substring",
      "notebook_title": "Exact accessible document title",
      "max_generation_seconds": 720,
      "answer_stable_seconds": 3,
      "ui_error_timeout_seconds": 120
    }
  }
}
```

For an explicit one-off selection:

```powershell
python cr.py quest <project> --transport chrome_app
```

`chrome_app` is single-lane. Configure exactly one notebook. `window_title` and `notebook_title` are required so the adapter can reject a wrong or ambiguous Chrome window instead of typing into an unrelated tab.

Profile verification compares the complete absolute path. `chrome_app.profile_path` defaults to `%LOCALAPPDATA%\Google\Chrome\User Data\Profile 11` (using the configured `profile_directory` leaf). An explicit `profile_path` can select the expected full path for another installation; a matching folder name in a different user-data root is rejected.

A quest config can also be edited directly:

```json
{
  "transport": "chrome_app",
  "notebooks": {"primary": "https://notebook.google.com/notebook/<id>"},
  "chrome_app": {
    "window_title": "Exact notebook window title substring",
    "notebook_title": "Exact accessible document title"
  }
}
```

## Operating behavior

- Launches the supplied Chrome app with structured arguments.
- Enables Chrome native/web accessibility through `chrome://accessibility` when needed.
- Verifies the bound window’s profile through `chrome://version` and compares its complete `Profile Path` with `profile_path`, case-insensitively.
- Retains the verified native window handle and reuses it for later UI Automation actions. A missing, replaced, wrong-title or ambiguous window is rejected.
- Opens the configured notebook in the verified profile and verifies the accessible notebook document, chat `Query box`, and chat `Submit` control. The source-discovery textarea and its submit control are never used.
- Reads back the complete normalized query before submission and refuses to send on mismatch.
- Writes durable attempt-level submission intent to the shared journal before the final send and rechecks the ownership token immediately before sending.
- Matches the complete normalized user question and excludes pre-existing identical turns using a baseline count.
- Requires the corresponding response Copy/completion control and stable accessible answer text for three elapsed seconds by default. Copy lookup stops at the next user-turn boundary, so it cannot cross into the next question’s response.
- Installs a unique clipboard sentinel before invoking Copy, requires the clipboard to change, and verifies ordered content correspondence with the matched accessible response. Prior text clipboard contents are restored only if the clipboard still contains adapter-installed content; an external clipboard change is left untouched. If image/file/audio clipboard content is present, capture fails with `CLIPBOARD_UNSAFE` rather than overwriting it.
- Preserves the 720-second generation allowance, including while Copy is visible but the answer is unstable, plus backlog pacing, STOP behavior, bounded repairs, requested-source checks, and tool-output flags.
- Writes the same answer-record fields consumed by the relay and quest importer.

The adapter may bring the targeted Chrome app window to the foreground during startup/navigation. Keep that window available. It never closes or repurposes unrelated Chrome windows.

Startup navigation must stay in that same native window. Foreground activation is checked before and after navigation keystrokes; an unexpected window or profile change is a fatal binding error and is not retried. If Chrome redirects an auxiliary tab into a separate window, startup stops instead of trusting that window. This stricter installed-app compatibility path has not yet been validated live.

## Ownership and handoff

Both transports use a lifetime OS lock in `answers/transport-owner.json.lock`. The lock is held until the owner exits or releases cleanly, so heartbeat age never permits a second living transport to take ownership. `answers/transport-owner.json` is informational; heartbeats and submissions verify that its token still matches the lock holder. A record whose PID is dead can be replaced after the OS lock is acquired, and the handoff is appended to `transport-events.log`.

Attempt state is authoritative in `answers/attempt-journal.json`, keyed by QID and attempt (`Q0001-A01`, `Q0001-A02`). The earlier `chrome-app-state.json` is migrated and retained as a compatibility mirror. Before either transport processes the queue, it reconciles unresolved attempts owned by the other transport: the attempt is recorded `INCOMPLETE` with `TRANSPORT_HANDOFF_UNCERTAIN` and is never automatically resubmitted. Same-transport attempts remain protected for normal recovery.

The primary journals intent and its compatibility tracking before exposing any job to the browser. Queue processing excludes saved attempts independently of `driver-state.json`, and cached browser jobs also respect saved/pending-capture acknowledgements. An interrupted dispatch with intent but no recoverable browser job becomes `INCOMPLETE` with `RECOVERY_MISSING_JOB`, permitting the bounded A02 path instead of idling forever.

Primary backlog accounting counts outstanding attempts by QID plus attempt, subtracting saved attempt keys. An assessed A01 therefore cannot hide an in-flight A02. Capturing A02 releases its in-flight slot; saved-question grading remains QID-based. The follow-up regression first reproduced an incorrect new submission at `max_backlog=1`, then verified HOLD while A02 was outstanding and release after capture. All 46 focused driver/relay/onramp/queue tests passed; logs are `.tmp/backlog-attempt-before.err.log` and `.tmp/backlog-attempt-after.err.log`. The earlier full-suite result below predates this small accounting correction.

Primary startup pauses new claims and harvests pending browser captures before reconciling handoffs. A backup cannot read the other profile's browser storage: after a crash, such a cross-profile handoff may still be uncertain. If a full capture appears after an immutable answer already exists, its exact body is saved under `answers/late-captures/json/`, using a content hash, before browser acknowledgement. The journal and event log identify the late capture. These conflicts require explicit review; the relay/importer does not silently select the archived result or overwrite the original answer.

To switch from the primary driver:

1. Stop new primary submissions with the normal STOP workflow or terminate only the primary driver process.
2. Let the primary harvest any completed captures.
3. Start the backup on the same quest folder.
4. The backup writes `transport-handoff.json`.
5. Existing answer files are immutable.
6. A primary-pushed attempt with no saved answer and no backup recovery state is recorded `INCOMPLETE` as `TRANSPORT_HANDOFF_UNCERTAIN`; it is not automatically resubmitted. The relay can queue the normal bounded A02 repair.
7. Backup-owned `SUBMITTING`/`GENERATING`/`CAPTURING` attempts are recovered without resubmission. A visible turn resumes ordinary generation polling with the original submission time and full 720-second deadline, then reapplies the elapsed stability check. A turn that never becomes visible becomes `INCOMPLETE` after the bounded recovery wait.

This is not a universal exactly-once guarantee across crashes. Closing Chrome does not prove Google cancelled server-side work.

## Diagnostics

- `driver-status.json`: transport, lane state, QID, elapsed generation, error and note.
- `driver-events.log`: flushed progress and recovery events.
- `transport-events.log`: ownership acquisition, release and dead-owner handoff.
- `transport-handoff.json`: eligible and uncertain attempts at startup.
- `attempt-journal.json`: authoritative cross-transport attempt intent, baseline, phase and timing.
- `chrome-app-state.json`: compatibility mirror for the backup attempt journal.
- `late-captures/json/`: immutable conflicting captures retained for explicit review.

States include `READY`, `SUBMITTING`, `GENERATING`, `CAPTURING`, `RECOVERING`, `WAITING_CHAT`, `HOLD`, `STOP`, and `BLOCKED`.

To stop, create `STOP` in `answers/queue/`. The current answer is allowed to finish. During a persistent UI Automation error, STOP records the current attempt `INCOMPLETE` as `STOP_DURING_UI_ERROR` and exits; otherwise consecutive UI errors are bounded by `ui_error_timeout_seconds` (default 120) and recorded as `UI_ERROR_TIMEOUT`.

To return to the primary route, stop the backup and resume the existing quest with `--transport playwright`. Removing the project setting does not change an existing quest’s saved `quest.json` transport. On resume with `--transport chrome_app`, project and quest-local `chrome_app` settings are merged; an empty project block never erases valid quest-local settings.

## Independent-review repairs

The first December 1 repair pass targeted eight defects; the independent follow-up found additional gaps in those repairs. The combined changes include:

1. lifetime OS-lock ownership with token verification before heartbeat/submission;
2. a shared attempt journal and cross-transport startup reconciliation;
3. clipboard sentinel/replacement/content-provenance checks and non-destructive restore;
4. native window-handle binding plus exact `chrome://version` profile-path verification;
5. restart recovery that resumes the original generation deadline and stability state machine;
6. response-boundary-limited Copy lookup;
7. bounded consecutive UI errors with clean STOP/timeout handling;
8. quest-local `chrome_app` configuration merging on resume.

The follow-up fixes also exclude saved attempts at the actual feed boundary, journal primary intent before browser acceptance, harvest before terminal reconciliation, preserve late captures before acknowledgement, reject auxiliary-window focus changes and mismatched full profile paths, and enforce the generation deadline throughout capture. Clipboard restoration is allowed only for the sentinel or a provenance-verified capture and uses an atomic sequence check under the Windows clipboard lock. Rejected text, externally cleared/image clipboard content, and concurrent clipboard updates are left untouched. Restoration failures are disclosed in answer metadata.

The backup remains experimental and supervised-only. These repairs do not establish unattended readiness, sustained throughput, exactly-once server-side semantics, or scientific answer fidelity.

## Validation

Follow-up repair validation: `python -B cr.py selftest` ran **540 cases: 528 passed, 12 skipped, no failures** in 371.786 seconds. The skipped cases require live browser/UI Automation execution and were not rerun. All **22 protected hashes** match; Python parsing, PowerShell helper compilation/self-test, Node queue fixtures and syntax, and `git diff --check` passed. Logs, preservation results and repair-only diffs are under `.tmp/chrome-app-final-fixes-20261201/`. The results below describe earlier implementation stages.

Offline coverage includes default dispatch, explicit backup selection, optional dependency isolation, wrong/ambiguous configuration, query readback, durable intent, repeated-question identity, completion/stability, capture provenance and response boundaries, restart recovery, lifetime ownership, attempt-journal reconciliation in both directions, bounded UI errors, configuration merging, existing-answer immutability, backlog, and STOP. The PowerShell helper also has an offline self-test for Copy boundaries, clipboard provenance and exact profile-path matching.

Post-review focused validation: **54 tests passed, 2 skipped**. The skips are the opt-in live UI Automation checks; the helper self-test passed.

Final full offline validation: `python -B cr.py selftest` ran **526 tests with 12 skipped and no failures** in 385.885 seconds. The skips are the opt-in live UI Automation and existing browser/recovery cases; they were not rerun after the researcher requested no further primary-profile Chrome automation. All **22 protected specification/personality hashes** still match. Final logs: `.tmp/chrome-app-review-repairs-selftest-final3.out.log` and `.err.log`; hash result: `.tmp/chrome-app-review-repairs-hashes.log`.

A live Profile 11 test used one valid source-specific 900-word query on `Hypothyroidism Morning Dosing Confounds 1`:

- outcome: `COMPLETE`;
- generation time: **90.7 seconds**;
- captured length: **10,313 UTF-16 code units**;
- correct user turn and requested source verified;
- no known tool-output pattern;
- capture method: Chrome-app UI Automation;
- clean STOP and ownership release.

Artifacts: `.tmp/chrome-app-live-20261201/`. That smoke test predates the independent-review repairs. Final live Chrome revalidation was not rerun after the repairs because the researcher asked that no further primary-profile Chrome automation be performed; the repaired paths are covered by offline regressions and the helper self-test only.

## Limits

- Profile identity is verified through the bound Chrome window’s `chrome://version` Profile Path, not by the launch command alone. If that page cannot be read or does not exactly match the configured profile directory, startup fails closed.
- The backup is single-lane. No multi-window concurrency is claimed.
- One successful live query does not establish sustained throughput or a speed advantage over Playwright.
- Clipboard capture preserves text clipboard contents and refuses common non-text clipboard formats; arbitrary custom clipboard formats are not guaranteed.
- The adapter depends on the current NotebookLM accessibility names and Chrome’s Windows UI Automation implementation. A NotebookLM UI change can require a helper update.
- No paid model API calls were used. Scientific answer quality and quotation fidelity were not evaluated by this transport test.
