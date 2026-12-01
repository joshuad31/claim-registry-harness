"""Shared attempt-level journal for NotebookLM transports.

The journal is the durable handoff record between Playwright and the Chrome-app backup.  It tracks
attempts, not only QIDs, so A01 and A02 cannot overwrite or forget one another.
"""
from __future__ import annotations

import json
import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path

ACTIVE_PHASES = {"PUSHED", "SUBMITTING", "GENERATING", "CAPTURING", "RECOVERING", "FOREIGN_RECOVERY_REQUIRED"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def attempt_key(job: dict) -> str:
    return f"{job['qid']}-{job.get('attempt') or 'A01'}"


def journal_path(answers_dir) -> Path:
    return Path(answers_dir) / "attempt-journal.json"


def load_journal(answers_dir) -> dict:
    path = journal_path(answers_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", 1)
    if not isinstance(data.get("attempts"), dict):
        data["attempts"] = {}
    legacy = Path(answers_dir) / "chrome-app-state.json"
    if legacy.exists():
        try:
            old = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        if isinstance(old, dict):
            for key, row in old.items():
                if isinstance(row, dict):
                    data["attempts"].setdefault(key, {**row, "transport": "chrome_app"})
    return data


def save_journal(answers_dir, data: dict) -> None:
    path = journal_path(answers_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def upsert(answers_dir, key: str, **fields) -> dict:
    data = load_journal(answers_dir)
    row = data["attempts"].get(key, {})
    row.update(fields)
    row["updated_at"] = _now()
    data["attempts"][key] = row
    save_journal(answers_dir, data)
    return row


def get_attempt(answers_dir, key: str) -> dict:
    return load_journal(answers_dir)["attempts"].get(key, {})


def saved_attempts(answers_dir) -> set[str]:
    return {p.stem for p in Path(answers_dir).glob("Q*-A*.json")}


def preserve_capture(answers_dir, name: str, body: str) -> tuple[Path, bool]:
    """Save a capture before acknowledging it; archive conflicts without replacing an answer.

    Late captures stay outside the relay/importer's answer glob. Their exact body and an immutable
    content-addressed filename allow explicit review without silently selecting a different result.
    """
    if not re.fullmatch(r"Q\d+-A\d+\.json", name):
        raise ValueError(f"invalid capture filename: {name!r}")
    rec = json.loads(body)
    if not isinstance(rec, dict):
        raise ValueError("capture must be a JSON object")
    target = Path(answers_dir) / name
    if target.exists():
        try:
            if json.loads(target.read_text(encoding="utf-8-sig")) == rec:
                return target, False
        except (OSError, ValueError):
            pass
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        target = target.parent / "late-captures" / "json" / f"{Path(name).stem}-{digest}.json"
        if target.exists():
            return target, True
        late = True
    else:
        late = False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".{os.getpid()}.tmp")
    tmp.write_bytes(body.encode("utf-8"))
    os.replace(tmp, target)
    return target, late


def queue_file_for(answers_dir, key: str) -> Path | None:
    m = re.fullmatch(r"(Q\d+)-(A\d+)", key)
    if not m:
        return None
    qid, attempt = m.groups()
    name = f"{qid}.json" if attempt == "A01" else f"{qid}-{attempt}.json"
    path = Path(answers_dir) / "queue" / name
    return path if path.exists() else None


def read_job(path: Path) -> dict:
    try:
        row = json.loads(path.read_text(encoding="utf-8-sig"))
        return row if isinstance(row, dict) else {}
    except (OSError, ValueError):
        return {}


def incomplete_record(job: dict, reason: str, transport: str, lane: str = "") -> dict:
    text = str(job.get("text") or "")
    wanted = re.findall(r"[\w.@()\-]+\.(?:pdf\.)?(?:md|txt)", text)
    return {
        "run_id": "", "qid": job["qid"], "attempt": job.get("attempt") or "A01", "lane": lane,
        "notebook_url": "", "query": text, "query_seen_in_user_message": False,
        "submitted_at": "", "captured_at": _now(), "outcome": "INCOMPLETE", "generation_seconds": 0,
        "capture_method": f"{transport} handoff", "answer_chars": 0, "answer": "",
        "contains_tool_output": False, "requested_sources": wanted,
        "answer_names_requested_source": False, "note": reason,
    }


def write_incomplete(answers_dir, job: dict, reason: str, transport: str, lane: str = "") -> Path:
    target = Path(answers_dir) / f"{job['qid']}-{job.get('attempt') or 'A01'}.json"
    if not target.exists():
        rec = incomplete_record(job, reason, transport, lane)
        tmp = target.with_name(target.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)
    upsert(answers_dir, attempt_key(job), phase="INCOMPLETE", transport=transport,
           qid=job["qid"], attempt=job.get("attempt") or "A01", query=job.get("text", ""),
           reason=reason)
    return target


def reconcile(answers_dir, entering_transport: str, log=None, recoverable: set[str] | None = None) -> dict:
    """Reconcile unresolved attempts before a transport starts consuming the queue.

    The entering transport never resubmits another transport's accepted attempt.  It records an
    explicit incomplete handoff so the relay can use the normal bounded A02 repair path.
    """
    log = log or (lambda message: None)
    data = load_journal(answers_dir)
    saved = saved_attempts(answers_dir)
    report = {"entering_transport": entering_transport, "completed": [], "handed_off": [], "retained": []}
    for key, row in list(data["attempts"].items()):
        if key in saved:
            if row.get("phase") != "DONE":
                row["phase"] = "DONE"
                row["transport"] = row.get("transport") or entering_transport
                report["completed"].append(key)
            continue
        if row.get("phase") not in ACTIVE_PHASES:
            continue
        owner = str(row.get("transport") or "")
        if owner == entering_transport and (recoverable is None or key in recoverable):
            report["retained"].append(key)
            continue
        path = queue_file_for(answers_dir, key)
        job = read_job(path) if path else {
            "qid": row.get("qid"), "attempt": row.get("attempt", "A01"), "text": row.get("query", "")}
        if not job.get("qid"):
            continue
        if owner == entering_transport:
            reason = "RECOVERY_MISSING_JOB: durable intent has no browser job or saved answer; attempt was not resubmitted"
        else:
            reason = (f"TRANSPORT_HANDOFF_UNCERTAIN: {owner or 'unknown transport'} may have accepted this attempt "
                      "but no answer was saved; it was not resubmitted")
        write_incomplete(answers_dir, job, reason, entering_transport, row.get("lane", ""))
        row["phase"] = "INCOMPLETE"
        row["transport"] = entering_transport
        row["reason"] = reason
        report["handed_off"].append(key)
        log(f"attempt journal: handed off {key} as INCOMPLETE without resubmission")
    save_journal(answers_dir, data)
    return report
