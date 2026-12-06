"""Bounded, best-effort persistence journal; never stores full config or credentials."""

from contextlib import contextmanager

import datetime
import functools
import time
import fcntl
import hashlib
import json
import os
import sys
import threading
import traceback
import uuid

MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 4
LOCK_TIMEOUT = 0.25
_PROCESS = uuid.uuid4().hex
_LOCK = threading.Lock()
_OBSERVED = {}
_WARNED = set()
_CONTEXT = threading.local()
_STARTED = datetime.datetime.now(datetime.timezone.utc).isoformat()


def _after_fork():
    # No child may reuse a parent's locked mutex, correlation, or process token.
    global _LOCK, _CONTEXT, _PROCESS, _STARTED, _OBSERVED, _WARNED
    _LOCK = threading.Lock()
    _CONTEXT = threading.local()
    _PROCESS = uuid.uuid4().hex
    _STARTED = datetime.datetime.now(datetime.timezone.utc).isoformat()
    _OBSERVED = {}
    _WARNED = set()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


@contextmanager
def _journal_lock(fd):
    deadline = time.monotonic() + LOCK_TIMEOUT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError("journal lock busy")
            time.sleep(0.005)
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


@functools.lru_cache(maxsize=16)
def _code_revision(path):
    try:
        with open(path, "rb") as stream:
            return hashlib.sha256(stream.read()).hexdigest()
    except (OSError, TypeError):
        return None


def provenance():
    return {"snapshot": uuid.uuid4().hex, "loaded_pid": os.getpid(),
            "loaded_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}



def state(cfg):
    """Only record fields needed to distinguish lost rules from hidden servers."""
    if not isinstance(cfg, dict):
        return {"type": type(cfg).__name__}
    rows = cfg.get("forward_configs", [])
    fields = ("server_id", "local_port", "remote_port", "always", "running", "resume_on_connect")
    return {
        "forwards": [{key: row[key] for key in fields if key in row}
                     if isinstance(row, dict) else {"invalid_type": type(row).__name__}
                     for row in rows] if isinstance(rows, list) else {"invalid_type": type(rows).__name__},
        "server_ids": [row.get("id") for row in cfg.get("servers", []) if isinstance(row, dict)]
                      if isinstance(cfg.get("servers", []), list) else [],
        "legacy_label_ports": sorted(str(key) for key in cfg.get("labels", {}))
                              if isinstance(cfg.get("labels", {}), dict) else [],
        "server_label_ports": {
            str(sid): sorted(str(port) for port in labels)
            for sid, labels in cfg.get("server_labels", {}).items() if isinstance(labels, dict)
        } if isinstance(cfg.get("server_labels", {}), dict) else {},
        "legacy_rule_ports": sorted(str(key) for key in cfg.get("rules", {}))
                             if isinstance(cfg.get("rules", {}), dict) else [],
        "connected_server_ids": cfg.get("connected_server_ids"),
        "active_server_id": cfg.get("active_server_id"),
    }


def fingerprint(cfg):
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()


def event(runtime, kind, **details):
    """Serialize processes and threads, rotate under lock, and never break the app."""
    try:
        path = os.path.abspath(runtime.CONFIG_FILE) + ".diagnostics.jsonl"
        record = {
            "time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "event": kind, "pid": os.getpid(), "ppid": os.getppid(),
            "process": _PROCESS, "process_started": _STARTED,
            "monotonic_ns": time.monotonic_ns(), "thread": threading.current_thread().name,
            "mode": sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in
                    {"serve", "sync-run", "add", "remove", "list", "servers", "sync"} else "other",
            "code_revision": _code_revision(getattr(runtime, "__file__", None)),
            "persistence_revision": _code_revision(__file__.replace("config_diagnostics.py", "configuration.py")),
            "executable": sys.executable, "code": getattr(runtime, "__file__", None),
            "config": os.path.abspath(runtime.CONFIG_FILE),
            "stack": [{"file": frame.filename, "line": frame.lineno, "function": frame.name}
                      for frame in traceback.extract_stack(limit=14)[:-1]],
            "context": getattr(_CONTEXT, "value", {}),
            **details,
        }
        payload = (json.dumps(record, default=str, separators=(",", ":")) + "\n").encode()
        with _LOCK:
            fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
            try:
                with _journal_lock(fd):
                    _append_record(path, payload)
            finally:
                os.close(fd)
        return True
    except Exception as exc:
        _warn(runtime, exc, locals().get("payload"))
        return False


def _append_record(path, payload):
    if os.path.exists(path) and os.path.getsize(path) + len(payload) > MAX_BYTES:
        for index in range(BACKUPS, 0, -1):
            source = path if index == 1 else path + "." + str(index - 1)
            if os.path.exists(source):
                os.replace(source, path + "." + str(index))
    with os.fdopen(os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600), "ab") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def _warn(runtime, exc, payload=None):
    # Fall back to the existing stderr log when the journal cannot accept data.
    warning_key = (os.getpid(), os.path.abspath(runtime.CONFIG_FILE))
    if warning_key not in _WARNED:
        _WARNED.add(warning_key)
        try:
            print("DevBoost diagnostics unavailable for " + warning_key[1] +
                  " (" + type(exc).__name__ + "); persistence continues", file=sys.stderr)
        except Exception:
            pass

    if payload is not None:
        try:
            print("DevBoostDiagnostic " + payload.decode().rstrip("\n"), file=sys.stderr)
        except Exception:
            pass


def observe(runtime, cfg, source):
    """Log first observation and changes, avoiding a journal entry on every poll."""
    try:
        current = state(cfg)
        key = (os.getpid(), os.path.abspath(runtime.CONFIG_FILE))
        signature = fingerprint({"state": current, "source": source})
        with _LOCK:
            previous = _OBSERVED.get(key)
            if previous and previous[0] == signature:
                return
        recorded = event(runtime, "config_observed", source=source, state=current,
              previous_state=previous[1] if previous else None, revision=fingerprint(cfg))
        if recorded:
            with _LOCK:
                _OBSERVED[key] = (signature, current)
        if previous and isinstance(previous[1].get("forwards"), list) and isinstance(current.get("forwards"), list):
            before = {(str(row.get("server_id")), str(row.get("local_port"))) for row in previous[1]["forwards"]}
            after = {(str(row.get("server_id")), str(row.get("local_port"))) for row in current["forwards"]}
            if before - after:
                inventory(runtime, "forward_records_disappeared")
    except Exception:
        pass


def changed(runtime, category, identity, details):
    """Record runtime evidence only when it changes, per server and process."""
    try:
        key = (os.getpid(), os.path.abspath(runtime.CONFIG_FILE), category, identity)
        signature = fingerprint(details)
        with _LOCK:
            if _OBSERVED.get(key) == signature:
                return
        if event(runtime, category, **details):
            with _LOCK:
                _OBSERVED[key] = signature
    except Exception:
        pass


class ForwardCommands:
    """Observe command outcomes, including failures callers otherwise ignore."""

    def __init__(self, runtime, delegate):
        self.runtime = runtime
        self.delegate = delegate

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    def run(self, command, *args, **kwargs):
        executable = os.path.basename(command[0]) if isinstance(command, (list, tuple)) and command else ""
        if executable in {"ps", "lsof"}:
            try:
                result = self.delegate.run(command, *args, **kwargs)
                changed(self.runtime, "forward_discovery_outcome", executable,
                        {"executable": executable, "returncode": result.returncode})
                return result
            except Exception as exc:
                event(self.runtime, "forward_discovery_failed", executable=executable,
                      error_type=type(exc).__name__, errno=getattr(exc, "errno", None))
                raise
        if executable not in {"ssh", "launchctl", "DevBoost", "DevBoost-tunnel", "DevBoost-dashboard"}:
            return self.delegate.run(command, *args, **kwargs)
        operation = uuid.uuid4().hex
        verb = command[1] if executable == "launchctl" and len(command) > 1 else None
        if verb not in {"load", "unload", "bootstrap", "bootout", "kickstart"}:
            verb = None
        event(self.runtime, "forward_command_begin", operation=operation, executable=executable, action=verb)
        try:
            result = self.delegate.run(command, *args, **kwargs)
            event(self.runtime, "forward_command_end", operation=operation,
                  returncode=result.returncode)
            return result
        except Exception as exc:
            event(self.runtime, "forward_command_failed", operation=operation,
                  error_type=type(exc).__name__, errno=getattr(exc, "errno", None))
            raise


@contextmanager
def span(runtime, kind, **details):
    previous = getattr(_CONTEXT, "value", {})
    operation = uuid.uuid4().hex
    _CONTEXT.value = {**previous, kind: operation, **details}
    event(runtime, kind + "_begin", operation=operation)
    try:
        yield
    except BaseException as exc:
        event(runtime, kind + "_failed", operation=operation, error_type=type(exc).__name__)
        raise
    finally:
        event(runtime, kind + "_end", operation=operation)
        _CONTEXT.value = previous


def inventory(runtime, reason):
    """Read-only process census; executable names only, never command arguments."""
    import subprocess
    try:
        result = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,comm="],
                                capture_output=True, text=True, timeout=2)
        processes = []
        for line in result.stdout.splitlines():
            parts = line.strip().split(None, 2)
            if len(parts) != 3:
                continue
            pid, ppid, executable = parts
            name = os.path.basename(executable).lower()
            if name == "devboost" or name in {"ssh", "rsync"} or name.startswith("python"):
                processes.append({"pid": int(pid), "ppid": int(ppid), "executable": executable})
        event(runtime, "process_inventory", reason=reason, returncode=result.returncode,
              processes=processes)
    except Exception as exc:
        event(runtime, "process_inventory_failed", reason=reason, error_type=type(exc).__name__)


def signal_process(runtime, pid, sig):
    event(runtime, "forward_process_kill_begin", target_pid=pid, signal=int(sig))
    try:
        os.kill(pid, sig)
    except OSError as exc:
        event(runtime, "forward_process_kill_failed", target_pid=pid, errno=exc.errno)
        raise
    event(runtime, "forward_process_kill_sent", target_pid=pid, signal=int(sig))
