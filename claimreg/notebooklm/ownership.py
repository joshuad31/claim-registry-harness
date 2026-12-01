"""Durable single-writer ownership for NotebookLM transports.

The Playwright driver and the optional Chrome-app adapter must never submit the same quest at the
same time. An OS lock is held for the owner's lifetime. The JSON record is informational and its
token is verified before heartbeat/submission; only a dead owner record can be replaced after the
OS lock is acquired, with the handoff recorded in the event log.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class OwnershipLost(RuntimeError):
    pass


class TransportOwnership:
    def __init__(self, cfg: dict, transport: str, log=None, stale_seconds: float = 180,
                 lock_timeout_seconds: float = 10):
        self.cfg = cfg
        self.transport = transport
        self.log = log or (lambda message: None)
        self.stale_seconds = float(stale_seconds)  # retained for config compatibility; not a takeover rule
        self.lock_timeout_seconds = float(lock_timeout_seconds)
        self.path = Path(cfg["_answers"]) / "transport-owner.json"
        self.events = Path(cfg["_answers"]) / "transport-events.log"
        self.token = uuid.uuid4().hex
        self.record = {}
        self._lock_file = None
        self._locked = False

    def event(self, message: str) -> None:
        line = f"{_now()} {message}\n"
        try:
            with self.events.open("a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
        except OSError:
            pass
        try:
            self.log(message)
        except (OSError, ValueError):
            pass

    def _read(self) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, record: dict) -> None:
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def _acquire_lock(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        guard = self.path.with_name(self.path.name + ".lock")
        deadline = time.time() + self.lock_timeout_seconds
        lock_file = open(guard, "a+b")
        while True:
            try:
                if lock_file.tell() == 0:
                    lock_file.write(b"\0")
                    lock_file.flush()
                lock_file.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._lock_file = lock_file
                self._locked = True
                return
            except OSError:
                if time.time() >= deadline:
                    lock_file.close()
                    raise RuntimeError("could not acquire NotebookLM transport ownership lock")
                time.sleep(0.05)

    def _release_lock(self) -> None:
        if not self._locked or self._lock_file is None:
            return
        try:
            self._lock_file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            self._lock_file.close()
            self._lock_file = None
            self._locked = False

    def acquire(self) -> None:
        self._acquire_lock()
        try:
            existing = self._read()
            if existing:
                pid = int(existing.get("pid") or 0)
                if _pid_alive(pid):
                    raise RuntimeError(
                        f"NotebookLM transport {existing.get('transport')!r} is already running for this quest "
                        f"(PID {pid}). Stop it cleanly before switching transports."
                    )
                self.event(
                    f"transport handoff: replacing dead owner {existing.get('transport')!r} PID {pid} "
                    f"with {self.transport!r}"
                )
            self.record = {
                "token": self.token,
                "transport": self.transport,
                "pid": os.getpid(),
                "run_id": self.cfg.get("run_id", ""),
                "started_at": _now(),
                "heartbeat": _now(),
            }
            self._write(self.record)
            self.event(f"transport owner acquired: {self.transport} PID {os.getpid()}")
        except Exception:
            self._release_lock()
            raise

    def assert_owned(self) -> None:
        if not self._locked:
            raise OwnershipLost("NotebookLM transport ownership lock is not held")
        current = self._read()
        if current.get("token") != self.token:
            raise OwnershipLost("NotebookLM transport ownership record changed; stopping before submission")

    def heartbeat(self) -> None:
        self.assert_owned()
        self.record["heartbeat"] = _now()
        self._write(self.record)

    def release(self) -> None:
        if not self._locked:
            return
        try:
            current = self._read()
            if current.get("token") == self.token:
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                self.event(f"transport owner released: {self.transport} PID {os.getpid()}")
        finally:
            self._release_lock()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False
