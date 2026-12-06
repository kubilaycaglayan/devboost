"""Coordinate DevBoost's remote subprocesses across dashboard and worker processes."""

import fcntl
import hashlib
import os
import signal
import subprocess
import time
from contextlib import contextmanager
from contextvars import ContextVar


class ServerDisconnected(OSError):
    pass


_operation = ContextVar("server_operation", default=None)
_transitions = ContextVar("server_transitions", default=())


@contextmanager
def _lock(directory, server_id, kind, mode=fcntl.LOCK_EX, timeout=None):
    folder = os.path.join(directory, "server-locks")
    os.makedirs(folder, exist_ok=True)
    key = hashlib.sha256(server_id.encode()).hexdigest()
    with open(os.path.join(folder, f"{key}.{kind}"), "a") as lock:
        if timeout is None:
            fcntl.flock(lock, mode)
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(lock, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Active work for '{server_id}' did not stop") from exc
                    time.sleep(0.05)
        yield


@contextmanager
def transition(directory, server_id):
    current = _transitions.get()
    key = (directory, server_id)
    if key in current:
        yield
        return
    with _lock(directory, server_id, "transition"):
        token = _transitions.set((*current, key))
        try:
            yield
        finally:
            _transitions.reset(token)


def start_gate(directory, server_id):
    return _lock(directory, server_id, "start")


def drain(directory, server_id):
    with _lock(directory, server_id, "active", timeout=5):
        pass


def _require_connected(server_id, is_connected):
    if not is_connected():
        raise ServerDisconnected(f"Server '{server_id}' is disconnected")


def connected(directory, server_id, load_config):
    def is_connected():
        cfg = load_config()
        ids = cfg.get("connected_server_ids")
        return server_id in ids if isinstance(ids, list) else cfg.get("active_server_id") == server_id

    return operation(directory, server_id, is_connected)


def check_current():
    current = _operation.get()
    if current is not None:
        _require_connected(current[1], current[2])


@contextmanager
def operation(directory, server_id, is_connected):
    current = _operation.get()
    if current and current[:2] == (directory, server_id):
        _require_connected(server_id, is_connected)
        yield
        return
    # Acquire the shared lock first. Disconnect releases the start gate
    # after persisting its decision, before waiting on the active lock.
    with _lock(directory, server_id, "active", fcntl.LOCK_SH):
        _require_connected(server_id, is_connected)
        token = _operation.set((directory, server_id, is_connected))
        try:
            yield
        finally:
            _operation.reset(token)


def run(args, *, timeout, interactive=False, **kwargs):
    current = _operation.get()
    if current is None:
        return subprocess.run(args, timeout=timeout, **kwargs)

    directory, server_id, is_connected = current
    if kwargs.pop("capture_output", False):
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    check = kwargs.pop("check", False)
    with start_gate(directory, server_id):
        _require_connected(server_id, is_connected)
        process = subprocess.Popen(args, start_new_session=not interactive, **kwargs)
    deadline = None if timeout is None else time.monotonic() + timeout
    with process:
        try:
            while True:
                _require_connected(server_id, is_connected)
                remaining = 0.1 if deadline is None else deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            try:
                if interactive:
                    process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise
        result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        if check:
            result.check_returncode()
        return result
