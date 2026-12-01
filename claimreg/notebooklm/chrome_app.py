"""Opt-in NotebookLM transport through an installed Chrome web app on Windows.

This adapter uses Windows UI Automation through a small PowerShell helper.  It does not use remote
debugging, copy cookies, clone the Chrome profile, or require Playwright.  It is single-lane by
design; the Playwright driver remains the default multi-lane transport.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import attempt_journal
from .ownership import OwnershipLost, TransportOwnership

HERE = Path(__file__).resolve().parent
UIA_SCRIPT = HERE / "chrome_app_uia.ps1"
DEFAULT_LAUNCHER = r"C:\Program Files\Google\Chrome\Application\chrome_proxy.exe"
DEFAULT_PROFILE = "Profile 11"
DEFAULT_APP_ID = "kjfmejlnnfibknebffpdmphoiomckhdb"


class ChromeAppError(RuntimeError):
    pass


class ChromeAppBusy(ChromeAppError):
    """An older NotebookLM generation currently owns the chat."""


class ChromeAppBindingError(ChromeAppError):
    """Unsafe window/profile binding; startup must not retry keyboard navigation."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _local_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def validate_config(cfg: dict) -> dict:
    if os.name != "nt":
        raise ChromeAppError("the chrome_app transport is Windows-only")
    app = dict(cfg.get("chrome_app") or {})
    notebooks = cfg.get("notebooks") or {}
    if len(notebooks) != 1:
        raise ChromeAppError("chrome_app is single-lane: configure exactly one notebook")
    lane, url = next(iter(notebooks.items()))
    title = str(app.get("window_title") or "").strip()
    notebook_title = str(app.get("notebook_title") or "").strip()
    if not title or not notebook_title:
        raise ChromeAppError("chrome_app.window_title and chrome_app.notebook_title are required")
    launcher = Path(app.get("launcher") or DEFAULT_LAUNCHER)
    if not launcher.exists():
        raise ChromeAppError(f"Chrome app launcher not found: {launcher}")
    if not UIA_SCRIPT.exists():
        raise ChromeAppError(f"UI Automation helper not found: {UIA_SCRIPT}")
    return {
        **app,
        "launcher": str(launcher),
        "profile_directory": str(app.get("profile_directory") or DEFAULT_PROFILE),
        "profile_path": str(app.get("profile_path") or
                            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) /
                            "Google" / "Chrome" / "User Data" / str(app.get("profile_directory") or DEFAULT_PROFILE)),
        "app_id": str(app.get("app_id") or DEFAULT_APP_ID),
        "window_title": title,
        "notebook_title": notebook_title,
        "notebook_url": str(app.get("notebook_url") or url),
        "lane": str(app.get("lane") or lane),
        "max_generation_seconds": float(app.get("max_generation_seconds", 720)),
        "submit_wait_seconds": float(app.get("submit_wait_seconds", 60)),
        "recovery_wait_seconds": float(app.get("recovery_wait_seconds", 60)),
        "busy_chat_timeout_seconds": float(app.get("busy_chat_timeout_seconds", 720)),
        "answer_stable_seconds": float(app.get("answer_stable_seconds", 3)),
        "ui_error_timeout_seconds": float(app.get("ui_error_timeout_seconds", 120)),
    }


class UIA:
    def __init__(self, cfg: dict, log):
        self.cfg = cfg
        self.log = log
        self.request_dir = Path(cfg["_answers"]) / ".uia"
        self.request_dir.mkdir(parents=True, exist_ok=True)
        self.window_handle = 0

    def call(self, action: str, **fields) -> dict:
        request = {
            "action": action,
            "window_title": self.cfg["window_title"],
            "notebook_title": self.cfg["notebook_title"],
            "notebook_url": self.cfg["notebook_url"],
            "profile_directory": self.cfg.get("profile_directory", ""),
            "profile_path": self.cfg.get("profile_path", ""),
            "window_handle": self.window_handle,
            **fields,
        }
        path = self.request_dir / f"request-{os.getpid()}-{time.time_ns()}.json"
        _write_json(path, request)
        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(UIA_SCRIPT),
                 "-RequestPath", str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ChromeAppError(f"UI Automation helper failed: {e}") from e
        finally:
            try:
                path.unlink()
            except OSError:
                pass
        lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
        try:
            result = json.loads(lines[-1]) if lines else {}
        except ValueError as e:
            raise ChromeAppError(f"UI Automation returned invalid JSON: {(proc.stdout or '')[-500:]}") from e
        if proc.returncode != 0 or not result.get("ok"):
            error_type = ChromeAppBindingError if result.get("fatal") else ChromeAppError
            raise error_type(str(result.get("error") or proc.stderr[-500:] or "UI Automation failed"))
        if action == "ensure_accessibility":
            self.window_handle = int(result.get("window_handle") or 0)
            if not self.window_handle:
                raise ChromeAppError("UI Automation did not return a bound window handle")
        return result


class ChromeAppDriver:
    def __init__(self, cfg: dict, log=None, uia=None):
        self.cfg = cfg
        self.app = validate_config(cfg)
        self.answers = Path(cfg["_answers"])
        self.queue = Path(cfg["_queue"])
        self.lane = self.app["lane"]
        self._log_sink = log or (lambda message: None)
        self.log = self.log_event
        self.uia = uia or UIA({**self.app, "_answers": cfg["_answers"]}, self.log)
        self.state_path = self.answers / "chrome-app-state.json"
        self.driver_state_path = self.answers / "driver-state.json"
        self.status_path = self.answers / "driver-status.json"
        self.state = {k: v for k, v in attempt_journal.load_journal(self.answers)["attempts"].items()
                      if v.get("transport") == "chrome_app"}
        self.ownership = None
        self.pushed = set((_read_json(self.driver_state_path, {}) or {}).get("pushed", []))
        self.current = None
        self.last_proxy_hash = ""
        self.stable_since = 0.0
        self.blocked_reason = ""
        self.busy_since = 0.0
        self.error_since = 0.0
        self.started = time.time()

    def log_event(self, message: str) -> None:
        line = f"{_local_now()} {message}\n"
        try:
            with (self.answers / "driver-events.log").open("a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
        except OSError:
            pass
        try:
            self._log_sink(message)
        except (OSError, ValueError):
            pass

    def save_state(self) -> None:
        _write_json(self.state_path, self.state)
        data = attempt_journal.load_journal(self.answers)
        for key, row in self.state.items():
            data["attempts"][key] = {**row, "transport": "chrome_app"}
        attempt_journal.save_journal(self.answers, data)

    def save_pushed(self) -> None:
        _write_json(self.driver_state_path, {"pushed": sorted(self.pushed)})

    def attempt_key(self, job: dict) -> str:
        return f"{job['qid']}-{job.get('attempt') or 'A01'}"

    def saved_attempts(self) -> set[str]:
        return {p.stem for p in self.answers.glob("Q*-A*.json")}

    def saved_qids(self) -> set[str]:
        return {p.name.split("-")[0] for p in self.answers.glob("Q*-A*.json")}

    def assessed_qids(self):
        path = self.cfg.get("_assessed")
        if not path or not Path(path).exists():
            return None
        data = _read_json(Path(path), {}) or {}
        return set(data if isinstance(data, list) else data.get("assessed", []))

    def launch(self) -> None:
        args = [self.app["launcher"], f"--profile-directory={self.app['profile_directory']}",
                f"--app-id={self.app['app_id']}"]
        self.log(f"chrome_app: launching {self.app['launcher']} profile={self.app['profile_directory']} app={self.app['app_id']}")
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 60
        last = ""
        while time.time() < deadline:
            try:
                self.uia.call("ensure_accessibility")
                return
            except ChromeAppBindingError:
                raise
            except ChromeAppError as e:
                last = str(e)
                time.sleep(1)
        raise ChromeAppError(f"could not open the configured Chrome app/notebook: {last}")

    def handoff(self) -> dict:
        self.journal_report = attempt_journal.reconcile(self.answers, "chrome_app", self.log)
        saved = self.saved_attempts()
        uncertain = []
        eligible = []
        for path in sorted(self.queue.glob("Q*.json")):
            job = _read_json(path)
            if not isinstance(job, dict) or not job.get("qid") or not job.get("text"):
                continue
            key = self.attempt_key(job)
            if key in saved or key in self.state:
                continue
            if path.name in self.pushed:
                uncertain.append({"file": path.name, "qid": job["qid"], "attempt": job.get("attempt", "A01"),
                                  "reason": "primary driver had pushed this attempt but no answer is saved"})
            else:
                eligible.append(path.name)
        report = {"at": _now(), "transport": "chrome_app", "eligible": eligible, "uncertain": uncertain,
                  "policy": "uncertain attempts are recorded INCOMPLETE and are never auto-resubmitted"}
        _write_json(self.answers / "transport-handoff.json", report)
        for row in uncertain:
            job = _read_json(self.queue / row["file"]) or {}
            self.write_incomplete(job, "TRANSPORT_HANDOFF_UNCERTAIN: " + row["reason"])
        return report

    def write_incomplete(self, job: dict, reason: str, outcome: str = "INCOMPLETE") -> Path:
        key = self.attempt_key(job)
        rec = self.base_record(job, outcome=outcome, answer="", note=reason)
        target = self.write_record(rec)
        self.state[key] = {**self.state.get(key, {}), "qid": job["qid"], "attempt": job.get("attempt") or "A01",
                           "query": job.get("text", ""), "phase": "INCOMPLETE", "transport": "chrome_app",
                           "reason": reason}
        self.save_state()
        return target

    def base_record(self, job: dict, outcome: str, answer: str, note: str = "") -> dict:
        wanted = re.findall(r"[\w.@()\-]+\.(?:pdf\.)?(?:md|txt)", job.get("text", ""))
        return {
            "run_id": self.cfg.get("run_id", ""), "qid": job["qid"], "attempt": job.get("attempt") or "A01",
            "lane": self.lane, "notebook_url": self.app["notebook_url"], "query": job.get("text", ""),
            "query_seen_in_user_message": False, "submitted_at": "", "captured_at": _now(),
            "outcome": outcome, "generation_seconds": 0,
            "capture_method": "chrome-app UI Automation",
            "answer_chars": len(answer.encode("utf-16-le")) // 2, "answer": answer,
            "contains_tool_output": bool(re.search(r"Tool response for|exit_code:|Tool call:default_api", answer)),
            "requested_sources": wanted,
            "answer_names_requested_source": not wanted or any(
                f in answer or f.replace(".pdf.md", "").replace(".md", "")[:30] in answer for f in wanted),
            "note": note,
        }

    def write_record(self, rec: dict) -> Path:
        name = f"{rec['qid']}-{rec['attempt']}.json"
        target, late = attempt_journal.preserve_capture(self.answers, name, json.dumps(rec, ensure_ascii=False, indent=1))
        if late:
            self.log(f"chrome_app: late capture preserved for review: {target}")
            row = self.state.setdefault(f"{rec['qid']}-{rec['attempt']}", {})
            row["late_captures"] = sorted(set(row.get("late_captures", [])) | {str(target.relative_to(self.answers))})
        self.log(f"chrome_app: saved {target.name} ({rec['outcome']}, {rec['answer_chars']} chars)")
        return target

    def recover(self) -> None:
        saved = self.saved_attempts()
        for key, row in list(self.state.items()):
            if key in saved or row.get("phase") not in ("SUBMITTING", "GENERATING", "CAPTURING", "RECOVERING"):
                continue
            job = {"qid": row["qid"], "attempt": row.get("attempt", "A01"), "text": row.get("query", "")}
            if not job["text"]:
                continue
            self.log(f"chrome_app: recovering {key} without resubmitting")
            if not row.get("submit_wall"):
                try:
                    row["submit_wall"] = datetime.fromisoformat(str(row.get("submitted_at") or "").replace("Z", "+00:00")).timestamp()
                except (ValueError, TypeError):
                    row["submit_wall"] = time.time()
            row["phase"] = "RECOVERING"
            self.state[key] = row
            self.save_state()
            self.current = job
            missing_wait = min(float(self.app["submit_wait_seconds"]), float(self.app["recovery_wait_seconds"]))
            if missing_wait <= 0:
                missing_wait = float(self.app["submit_wait_seconds"])
            missing_deadline = time.time() + missing_wait
            last = ""
            while True:
                try:
                    snap = self.uia.call("snapshot", query=job["text"])
                except ChromeAppError as e:
                    last = str(e)
                    if time.time() >= missing_deadline:
                        self.write_incomplete(job, "RECOVERY_MISSING_TURN: " + last + "; attempt was not resubmitted")
                        self.current = None
                        break
                    time.sleep(1)
                    continue
                if int(snap.get("matching_turns") or 0) <= int(row.get("baseline_matches") or 0):
                    last = "submitted turn is not visible"
                    if time.time() >= missing_deadline:
                        self.write_incomplete(job, "RECOVERY_MISSING_TURN: " + last + "; attempt was not resubmitted")
                        self.current = None
                        break
                    time.sleep(1)
                    continue
                # The turn exists. Resume the ordinary generation/stability state machine with its
                # original submit time and full generation allowance.
                note = self.poll_current()
                if note in ("READY", "BLOCKED"):
                    self.current = None
                    break
                time.sleep(1)

    def capture(self, job: dict, row: dict, snap: dict) -> None:
        self.current = job
        result = self.uia.call("capture", query=job["text"], baseline_matches=int(row.get("baseline_matches") or 0),
                               expected_proxy_hash=str(snap.get("proxy_sha256") or ""))
        answer = str(result.get("answer") or "")
        if not answer.strip():
            raise ChromeAppError("capture returned empty answer text")
        rec = self.base_record(job, outcome="COMPLETE", answer=answer)
        rec["query_seen_in_user_message"] = bool(result.get("query_seen_in_user_message"))
        rec["submitted_at"] = row.get("submitted_at") or _now()
        rec["generation_seconds"] = row.get("generation_seconds") or 0
        if result.get("clipboard_restore_skipped"):
            rec["note"] = "clipboard changed or restoration was unavailable; prior clipboard text was not restored"
        if re.match(r"^\s*Tool call:", answer) and len(answer) < 3000:
            rec["outcome"] = "FAILED"
            rec["note"] = "tool-call-only response"
        self.write_record(rec)
        row["phase"] = "DONE"
        row["captured_at"] = rec["captured_at"]
        self.save_state()
        self.current = None
        self.last_proxy_hash = ""
        self.stable_since = 0.0

    def next_job(self) -> dict | None:
        saved = self.saved_attempts()
        for path in sorted(self.queue.glob("Q*.json")):
            job = _read_json(path)
            if not isinstance(job, dict) or not job.get("qid") or not job.get("text"):
                continue
            key = self.attempt_key(job)
            if key not in saved and self.state.get(key, {}).get("phase") not in attempt_journal.ACTIVE_PHASES:
                job["_queue_file"] = path.name
                return job
        return None

    def backlog(self) -> int:
        assessed = self.assessed_qids()
        if assessed is None:
            return 0
        return len(self.saved_qids() - assessed) + (1 if self.current else 0)

    def submit(self, job: dict) -> None:
        key = self.attempt_key(job)
        if self.ownership:
            self.ownership.assert_owned()
        before = self.uia.call("inspect", query=job["text"])
        if str(before.get("query_value") or "").strip():
            raise ChromeAppError("chat Query box is not empty; refusing to overwrite an existing draft")
        if before.get("thinking") or before.get("reading"):
            raise ChromeAppBusy("an older NotebookLM generation is still active")
        baseline = int(before.get("matching_turns") or 0)
        readback = self.uia.call("set_query", query=job["text"])
        if not readback.get("query_matches"):
            raise ChromeAppError("full query readback did not match; nothing was submitted")
        row = {"qid": job["qid"], "attempt": job.get("attempt") or "A01", "query": job["text"],
               "baseline_matches": baseline, "phase": "SUBMITTING", "intent_at": _now(),
               "submitted_at": "", "generation_seconds": 0}
        self.state[key] = row
        self.save_state()  # durable intent exists before the final send action
        self.pushed.add(job.get("_queue_file") or key + ".json")
        self.save_pushed()
        if self.ownership:
            self.ownership.assert_owned()
        self.uia.call("submit", query=job["text"])
        row["submitted_at"] = _now()
        row["submit_wall"] = time.time()
        row["phase"] = "GENERATING"
        self.save_state()
        self.current = job
        self.last_proxy_hash = ""
        self.stable_since = 0.0
        self.busy_since = 0.0
        self.log(f"chrome_app: submitted {key}")

    def poll_current(self) -> str:
        if not self.current:
            return "READY"
        job = self.current
        key = self.attempt_key(job)
        row = self.state[key]
        snap = self.uia.call("snapshot", query=job["text"])
        elapsed = time.time() - float(row.get("submit_wall") or time.time())
        row["generation_seconds"] = round(elapsed, 1)
        self.save_state()
        if elapsed >= float(self.app["max_generation_seconds"]):
            self.write_incomplete(job, "GENERATION_TIMEOUT: completion and stable text were not confirmed")
            self.current = None
            return "BLOCKED"
        if int(snap.get("matching_turns") or 0) <= int(row.get("baseline_matches") or 0):
            if elapsed > float(self.app["submit_wait_seconds"]):
                self.write_incomplete(job, "SUBMIT_MISSING_TURN: query not visible after submit; not resent")
                row["phase"] = "INCOMPLETE"
                self.save_state()
                self.current = None
                return "BLOCKED"
            return "SUBMITTING"
        if snap.get("copy_available"):
            proxy_hash = str(snap.get("proxy_sha256") or "")
            if proxy_hash and proxy_hash == self.last_proxy_hash:
                if not self.stable_since:
                    self.stable_since = time.time()
            else:
                self.last_proxy_hash = proxy_hash
                self.stable_since = time.time()
            if self.stable_since and time.time() - self.stable_since >= float(self.app["answer_stable_seconds"]):
                try:
                    self.capture(job, row, snap)
                    return "READY"
                except ChromeAppError as e:
                    self.write_incomplete(job, "CAPTURE_FAILED: " + str(e))
                    row["phase"] = "INCOMPLETE"
                    self.save_state()
                    self.current = None
                    return "BLOCKED"
            return "CAPTURING"
        return "GENERATING"

    def status(self, note: str) -> dict:
        lane = {"state": note, "qid": self.current.get("qid") if self.current else None,
                "err": self.blocked_reason or None, "note": note, "ts": _local_now()}
        if self.current:
            row = self.state.get(self.attempt_key(self.current), {})
            lane.update({"submitted_at": row.get("submitted_at"), "generation_seconds": row.get("generation_seconds"),
                         "chars": row.get("answer_chars")})
        st = {"at": _local_now(), "transport": "chrome_app", "feed": note,
              "saved_qids": len(self.saved_qids()), "lanes": {self.lane: lane}}
        _write_json(self.status_path, st)
        return st

    def loop(self, max_seconds: float | None = None, poll: float = 2.0, ownership=None) -> None:
        last_log = 0.0
        while max_seconds is None or time.time() - self.started < max_seconds:
            if ownership:
                ownership.heartbeat()
            stop = (self.queue / "STOP").exists()
            try:
                if self.current:
                    note = self.poll_current()
                elif stop:
                    note = "STOP"
                elif self.backlog() >= int(self.cfg.get("max_backlog", 12)):
                    note = f"HOLD (backlog {self.backlog()}, limit {self.cfg.get('max_backlog', 12)})"
                else:
                    job = self.next_job()
                    if job:
                        self.submit(job)
                        note = "SUBMITTING"
                    else:
                        note = "READY"
                self.error_since = 0.0
            except ChromeAppBusy as e:
                if not self.busy_since:
                    self.busy_since = time.time()
                self.log("chrome_app: waiting on older chat: " + str(e))
                note = ("BLOCKED" if time.time() - self.busy_since >= float(self.app["busy_chat_timeout_seconds"])
                        else "WAITING_CHAT")
                if note == "BLOCKED":
                    self.blocked_reason = str(e)
            except ChromeAppError as e:
                self.blocked_reason = str(e)
                if not self.error_since:
                    self.error_since = time.time()
                expired = time.time() - self.error_since >= float(self.app["ui_error_timeout_seconds"])
                if self.current and (stop or expired):
                    reason = ("STOP_DURING_UI_ERROR: " if stop else "UI_ERROR_TIMEOUT: ") + str(e)
                    self.write_incomplete(self.current, reason)
                    self.current = None
                    self.error_since = 0.0
                    note = "STOP" if stop else "BLOCKED"
                elif self.current:
                    self.log("chrome_app: recoverable UI error: " + str(e))
                    note = "RECOVERING"
                else:
                    self.log("chrome_app: blocked: " + str(e))
                    note = "BLOCKED"
            self.status(note)
            if time.time() - last_log > 30:
                self.log(f"chrome_app: saved {len(self.saved_qids())} | {note}")
                last_log = time.time()
            if note == "STOP":
                self.log("chrome_app: STOP present and no active question; exiting")
                return
            if note == "BLOCKED" and not self.current:
                raise ChromeAppError(self.blocked_reason or "Chrome app transport blocked")
            time.sleep(poll)


def run(cfg: dict, max_seconds: float | None = None) -> None:
    with TransportOwnership(cfg, "chrome_app", log=lambda message: print(message, flush=True)) as owner:
        driver = ChromeAppDriver(cfg)
        driver.ownership = owner
        clock = Path(cfg["_answers"]) / "quest-clock.json"
        if not clock.exists():
            _write_json(clock, {"run_id": cfg.get("run_id", ""), "driver_started": _local_now()})
        driver.launch()
        driver.log(f"lane {driver.lane} ready (chrome_app UI Automation)")
        driver.handoff()
        driver.recover()
        driver.loop(max_seconds=max_seconds, poll=float(cfg.get("poll_seconds", 2)), ownership=owner)
