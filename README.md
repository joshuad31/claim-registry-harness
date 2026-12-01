# Claim Registry (ACH 2.0) harness

> **AI assistant asked to launch, start or use this?** Run `python cr.py start` and follow it. Do not run the tests or the demo, and do not read the rest of the repository first.

Claim Registry is a method for testing competing answers to a question against a body of published sources, in a way that anyone can audit. This harness runs it. You bring the sources; it produces a report in which every claim traces back to a word-for-word quotation from a named source.

It is intended for challenging research with at least **50 relevant sources**. Below **20**, the assistant recommends converting the sources to Markdown and uploading them directly to an LLM; with **20-49**, it recommends further acquisition. If you understand the limitation and still want a smaller Claim Registry run, it will proceed. Five papers is a batch toward the corpus, not its normal stopping point.

It is for people who can download peer-reviewed research, convert it to Markdown and upload it to NotebookLM. It implements Josh Davis's Claim Registry (ACH 2.0) specification.

## Start here: use it through your own AI assistant (Deepseek preset included)

You do not need to learn these commands. Open this folder with an AI assistant that is installed on your computer and can run commands (Codex, Cursor, Claude and others), and say what you want to research. The assistant reads `AGENTS.md`, asks you questions, runs everything, and tells you the next step and why it matters.

- The short guide, a minute a page: [`docs/guide/`](docs/guide/README.md)
- Where you are and what is next: ask your assistant for the checklist (it runs `python cr.py next <project>`; `--window` opens it in its own window).
- DeepSeek Harness startup: the [host check](docs/DEEPSEEK-STARTUP.md) recommends the [bundled Claim Registry preset](resources/deepseek-preset/claim-registry-preset-1.0.0.zip) and a new session with Claim Registry selected. It skips the advice when that preset is already confirmed active; installation is a separate user choice.
- Standing research personality: [the full integrated profile](agent/research-personality/PERSONALITY.md) and all eleven supplied files load through `cr start`/`cr personality`. Cursor receives their full contents in always-on rules. The ZIP is a distribution copy; the agent uses files on disk. Paper conversion remains available as `cr convert` (optional Datalab uploads; preview with `--dry-run`).

## What it does

Corpus Markdown/text files are limited to **210,000 bytes**. Imports and conversion split larger documents before admission, preserving originals, provenance, and source identity. The assistant uses `cr corpus <project> --add <staged-file-or-folder>`; see [corpus intake](docs/CORPUS-INTAKE.md).

1. **NotebookLM holds your sources** and answers one narrow, source-cited question at a time. It never sees your hypotheses.
2. **An Investigator model writes the questions.** A separate **Manager model** grades the answers against your hypotheses and steers the next questions. The Investigator never sees the grades.
3. **Every answer is broken into claims, and every claim is checked against its source file.** A claim goes forward only if its quotation is found word for word in the source.
4. **Each hypothesis is broken into parts that a single published finding could establish.** The harness finds the smallest sets of findings that cover each hypothesis, the parts no source addresses, and the findings on which the sources disagree.

You get a **premise ledger** (what each hypothesis rests on and where each part stands), a **crux report**, and an **audit browser** where any finding can be followed back to its source sentence.

## Quick start

You need Python 3.11 or newer, Google Chrome, a Google account for NotebookLM, and at least one model API key saved as a text file (two from different providers is better).

```
pip install playwright
python cr.py selftest                 # offline regression suite; typically several minutes
python cr.py demo                     # a complete offline run of a small synthetic corpus
```

Then, for your own question:

```
python cr.py new     projects\MyTopic --corpus "D:\my sources" --keys "D:\my keys" --notebook <NotebookLM link>
   (write your question in projects\MyTopic\01_FRAME\question.md)
python cr.py frame   projects\MyTopic     # drafts the source index, the NotebookLM prompt and the quest header
   (read and edit 01_FRAME\header-DRAFT.md; paste archivist-custom-prompt.txt into NotebookLM: Configure Chat -> Custom + Longer)
python cr.py coach   projects\MyTopic     # assistant resumes the wording review in chat (docs/CHAT-COACH.md)
python cr.py doctor  projects\MyTopic     # checks everything, including each model key
python cr.py quest   projects\MyTopic     # the discovery quest: up to 3 hours, unattended
python cr.py run     projects\MyTopic     # claims, validation, matching, coverage, report
```

**`docs/WALKTHROUGH.md` explains every step**, including where to find sources and how to set up the notebook. On Windows you can type `cr` in place of `python cr.py`.

## What is in a result

In `projects\MyTopic\02_RUNS\<run>\`:

Each axis of your header gets its **own database**: a folder `AXIS-A1__<name>` inside the run that holds only that axis's questions, answers, FRDs, witnesses and reports. Open `RUN-MAP.md` in the run folder first. The files below are inside each axis folder. See `docs/AXIS-DATABASES.md`.

| File | What it tells you |
|---|---|
| `08_COVERAGE\HYPOTHESIS-REQUIREMENTS.md` | Read this first: each sentence of each hypothesis and the units it was compiled into, which sentences nothing checks, and what complete coverage would and would not show |
| `08_COVERAGE\PREMISE-LEDGER.md` | Each hypothesis, part by part: established, contested, supported only if a named transfer is granted, or not addressed by any source |
| `10_REPORTS\CRUX-REPORT.md` | The run at a glance, the crux candidates, coverage of each hypothesis, limits |
| `10_REPORTS\report.html` | Click any finding to see its claim, its word-for-word source quotation and the question that found it |
| `10_REPORTS\EVIDENCE-PACKETS.md` | Per hypothesis: the controlling findings, the strongest objections and the gaps |
| `10_REPORTS\READING-PACKET.md` | Start here for quotations: one recommended valid reading set per complete hypothesis, plus best-available partial support |

`python cr.py funnel projects\MyTopic` shows where a run lost material and what limited it.

## Things worth knowing

- **Models are interchangeable, and a refusal cannot stop a run.** Each role has an ordered list of providers. If one refuses, filters, errors or times out, the next is asked, and the switch is recorded with its reason. DeepSeek, OpenAI, Gemini, Anthropic and any OpenAI-compatible endpoint work.
- **A coach in your corner.** The assistant reviews your purpose, competing explanations, scope, and possible outcomes in chat. Keep your wording or request changes; there is no terminal interview, required name, retyping, paste restriction, or reading quiz. Optional model-assisted alternatives and forecasts are labeled as advice. Approval applies only to the exact wording reviewed. After the quest and validation, existing coach checkpoints show where the evidence stands and the next options. See `docs/FRAME-GATE.md` and the assistant contract in `docs/CHAT-COACH.md`.
- **Nothing is accepted on a model's word.** Quotations are checked mechanically against the source files. Matching is done twice, independently, and disagreements are labelled.
- **Mechanistic and animal evidence counts, with its assumptions shown.** When a finding shows the right effect in another species, model, tissue or dose, it can cover a part of a hypothesis only with the transfer it relies on written beside it. Such coverage is reported as `COMPLETE_WITH_ASSUMPTIONS`, never as `COMPLETE`.
- **It also runs with no key and no network.** The default offline engine (`docs/LOCAL-ENGINE.md`) finishes every stage by fixed rules. It is a floor for testing the machinery, not a substitute for a model.
- **A result is the best reading of this corpus in this run.** It does not establish that a covered hypothesis is true.

## Commands

| Command | What it does |
|---|---|
| `cr new`, `cr frame` | Start a project, draft its frame |
| `cr coach` (or `cr sign`) | Resume chat coaching before a quest (`--axis A2` for one question, `--check` for saved acceptance); commands are operated by the assistant |
| `cr rescore` | Score a run's validated findings under the header as it reads now, or under another header; every frame tried is kept in `01_FRAME/FRAME-LADDER.md` |
| `cr doctor` | Check Python, Chrome, the corpus, the header, the notebooks and each model key (`--fix` repairs model names) |
| `cr quest` | Run the NotebookLM quest unattended, score it, and import it (`--then-run` continues into the report) |
| `cr run` | Run or resume the evidence pipeline (`--from <stage>` redoes a stage and everything after it; `--axis A3` limits work to one axis) |
| `cr funnel`, `cr status`, `cr verify` | Diagnose a run, show stage status, re-check a run's records |
| `cr quest-score`, `cr import-quest` | Score or import a quest recorded another way |
| `cr fork`, `cr diff`, `cr publish` | Fork a run with declared changes, compare runs, write a hashed release |
| `cr demo`, `cr selftest` | The offline demonstration and the test suite |

## Where things are

| Path | What it is |
|---|---|
| `docs/WALKTHROUGH.md` | Your first investigation, step by step |
| `docs/NOTEBOOKLM-QUEST.md` | The quest in reference form: driver, relay, scorecard, failure modes |
| `docs/USER-GUIDE.md` | Every command, providers and failover, the file queue, forks, publishing |
| `docs/DECISIONS*.md` | Every place the specification was open, and what was chosen |
| `claimreg/` | The harness (standard library only; the NotebookLM driver also needs Playwright) |
| `claimreg/prompts/` | The prompt library. The specification prompts in `prompts/spec/` are used unchanged |
| `projects/` | Example runs: `DEMO` (offline), `WORKED` (coverage and crux), and the PTX runs |
| `HANDOFF.md` | For whoever maintains this code next |

The third-party source papers, the model-answer caches and browser profiles are not in this repository.
