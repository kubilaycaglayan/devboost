"""Configuration persistence and migration with explicit runtime dependencies."""

import copy
import fcntl
import json
import os
import shutil
import tempfile
from contextlib import contextmanager


class _ConfigSnapshot(dict):
    """Loaded config with baselines for concurrently edited forwarding state."""

    def __init__(self, data):
        super().__init__(data)
        self.forward_baseline = copy.deepcopy(self.get("forward_configs", []))
        self.label_baseline = {key: copy.deepcopy(self.get(key, {}))
                               for key in ("labels", "server_labels")}


@contextmanager
def _config_file_lock(runtime):
    lock_path = runtime.CONFIG_FILE + ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _forward_key(row):
    if not isinstance(row, dict):
        return None
    try:
        port = int(row.get("local_port"))
    except (TypeError, ValueError):
        return None
    return row.get("server_id"), port


def _merge_forward_configs(baseline, proposed, latest):
    """Apply this save's forward edits to the latest disk version.

    Background usage refreshes and folder sync runs can hold a config snapshot
    while doing slow work. Merge their eventual saves by forward identity so
    they cannot overwrite a port rule added or removed in the meantime.
    """
    baseline = baseline if isinstance(baseline, list) else []
    proposed = proposed if isinstance(proposed, list) else []
    latest = latest if isinstance(latest, list) else []
    before = {_forward_key(row): row for row in baseline if _forward_key(row) is not None}
    wanted = {_forward_key(row): row for row in proposed if _forward_key(row) is not None}
    after = {_forward_key(row): row for row in latest if _forward_key(row) is not None}
    changed = {key for key in before.keys() | wanted.keys() if before.get(key) != wanted.get(key)}
    if not changed:
        return copy.deepcopy(latest)

    merged = []
    emitted = set()
    for row in latest:
        key = _forward_key(row)
        if key not in changed:
            merged.append(copy.deepcopy(row))
            if key is not None:
                emitted.add(key)
            continue
        if key in wanted:
            merged.append(copy.deepcopy(wanted[key]))
            emitted.add(key)
        # A changed key missing from wanted was deliberately removed.

    for key, row in wanted.items():
        if key in changed and key not in before and key not in after and key not in emitted:
            merged.append(copy.deepcopy(row))
    return merged


def _merge_labels(baseline, proposed, latest):
    """Apply explicit label edits, preserving unrelated concurrent edits.

    Dictionaries recurse so two ports on the same server can be edited
    independently. An explicit deletion wins; an unchanged stale entry never
    resurrects a deleted label or server namespace.
    """
    merged = copy.deepcopy(latest)
    for key in baseline.keys() | proposed.keys():
        if key not in proposed:
            merged.pop(key, None)
        elif key not in baseline:
            if isinstance(proposed[key], dict):
                merged[key] = _merge_labels({}, proposed[key], merged.get(key, {}))
            else:
                merged[key] = copy.deepcopy(proposed[key])
        elif baseline[key] != proposed[key]:
            if isinstance(baseline[key], dict) and isinstance(proposed[key], dict):
                merged[key] = _merge_labels(baseline[key], proposed[key], merged.get(key, {}))
            else:
                merged[key] = copy.deepcopy(proposed[key])
    return merged


def _write_config_atomic_unlocked(runtime, cfg):
    directory = os.path.dirname(os.path.abspath(runtime.CONFIG_FILE))
    backup = runtime.CONFIG_FILE + ".bak"
    fd, temporary = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(cfg, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        # Keep the last known-good config recoverable before replacing it.
        if os.path.exists(runtime.CONFIG_FILE):
            backup_fd, backup_temporary = tempfile.mkstemp(prefix=".config-backup-", suffix=".json", dir=directory)
            try:
                with os.fdopen(backup_fd, "wb") as backup_handle:
                    with open(runtime.CONFIG_FILE, "rb") as current_handle:
                        shutil.copyfileobj(current_handle, backup_handle)
                    backup_handle.flush()
                    os.fsync(backup_handle.fileno())
                os.replace(backup_temporary, backup)
            except Exception:
                try:
                    os.close(backup_fd)
                except OSError:
                    pass
                try:
                    os.unlink(backup_temporary)
                except OSError:
                    pass
        os.replace(temporary, runtime.CONFIG_FILE)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _write_config_atomic(runtime, cfg):
    with _config_file_lock(runtime):
        _write_config_atomic_unlocked(runtime, cfg)


def _snapshot(cfg):
    return _ConfigSnapshot(cfg)


def _migrate_legacy_config(runtime):
    if os.path.exists(runtime.CONFIG_FILE):
        return None
    try:
        if os.path.abspath(os.path.dirname(os.path.abspath(runtime.CONFIG_FILE))) != os.path.abspath(runtime.APP_DIR):
            return None
    except OSError:
        return None
    for legacy_path in runtime.LEGACY_CONFIG_FILES:
        try:
            if not legacy_path or os.path.abspath(legacy_path) == os.path.abspath(runtime.CONFIG_FILE):
                continue
        except OSError:
            continue
        if os.path.exists(legacy_path):
            try:
                with open(legacy_path, "r", encoding="utf-8") as handle:
                    legacy_cfg = json.load(handle)
                runtime.ensure_dirs()
                _write_config_atomic(runtime, legacy_cfg)
                return legacy_path
            except Exception:
                continue
    return None


def _default_docker_labels():
    return [
        {"id": "dev", "name": "Dev", "match": "dev", "color": "#58a6ff", "enabled": True},
        {"id": "production", "name": "production", "match": "production", "color": "#f85149", "enabled": True},
    ]


def load_config(runtime):
    runtime.ensure_dirs()
    _migrate_legacy_config(runtime)
    if os.path.exists(runtime.CONFIG_FILE):
        try:
            with open(runtime.CONFIG_FILE, "r", encoding="utf-8") as handle:
                cfg = json.load(handle)
            cfg.setdefault("labels", {})
            cfg.setdefault("rules", {})
            cfg.setdefault("docker_labels", _default_docker_labels())
            cfg.setdefault("history", [])
            cfg.setdefault("usage_accounts", [])
            cfg.setdefault("usage_snapshots", {})
            cfg.setdefault("forward_configs", [])
            cfg.setdefault("menubar_enabled", True)
            cfg, changed = runtime.ensure_servers_migrated(cfg)
            cfg, sync_changed = runtime.ensure_syncs_migrated(cfg)
            if changed or sync_changed:
                try:
                    _write_config_atomic(runtime, cfg)
                except Exception:
                    pass
            return _snapshot(cfg)
        except Exception:
            # A failed read should not turn the next save into a replacement
            # of the user's state with defaults. Recover the previous atomic
            # snapshot when one is available.
            backup = runtime.CONFIG_FILE + ".bak"
            try:
                with open(backup, "r", encoding="utf-8") as handle:
                    cfg = json.load(handle)
                cfg.setdefault("labels", {})
                cfg.setdefault("rules", {})
                cfg.setdefault("docker_labels", _default_docker_labels())
                cfg.setdefault("history", [])
                cfg.setdefault("usage_accounts", [])
                cfg.setdefault("usage_snapshots", {})
                cfg.setdefault("forward_configs", [])
                cfg.setdefault("menubar_enabled", True)
                return _snapshot(cfg)
            except Exception:
                pass
    default_server = runtime.default_server_from_env(order=0)
    return _snapshot({
        "labels": {}, "rules": {}, "docker_labels": _default_docker_labels(),
        "history": [], "server_labels": {}, "usage_accounts": [],
        "usage_snapshots": {}, "servers": [default_server],
        "forward_configs": [],
        "syncs": [], "folder_history": [], "menubar_enabled": True,
        "connected_server_ids": [default_server.get("id")],
        "active_server_id": default_server.get("id"),
        "last_connected_server_id": default_server.get("id"),
    })


def save_config(runtime, cfg):
    runtime.ensure_dirs()
    cfg, _ = runtime.ensure_servers_migrated(cfg)
    cfg, _ = runtime.ensure_syncs_migrated(cfg)
    with _config_file_lock(runtime):
        if isinstance(cfg, _ConfigSnapshot):
            try:
                with open(runtime.CONFIG_FILE, "r", encoding="utf-8") as handle:
                    latest = json.load(handle)
                for key, baseline in cfg.label_baseline.items():
                    cfg[key] = _merge_labels(baseline, cfg.get(key, {}), latest.get(key, {}))
                cfg["forward_configs"] = _merge_forward_configs(
                    cfg.forward_baseline,
                    cfg.get("forward_configs", []),
                    latest.get("forward_configs", []),
                )
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        _write_config_atomic_unlocked(runtime, cfg)
        if isinstance(cfg, _ConfigSnapshot):
            cfg.forward_baseline = copy.deepcopy(cfg.get("forward_configs", []))
            cfg.label_baseline = {key: copy.deepcopy(cfg.get(key, {}))
                                  for key in ("labels", "server_labels")}
    return cfg
