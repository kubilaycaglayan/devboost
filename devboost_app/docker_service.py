"""Docker discovery and labeling service."""

import re
from docker_monitor import collect_docker_logs, docker_container_action
from . import server_work


def get_labels(runtime):
    cfg = runtime.load_config()
    return [dict(label) for label in cfg.get("docker_labels", []) if isinstance(label, dict)]


def apply_labels(containers, labels):
    """Attach all matching case-insensitive name rules, preserving rule order."""
    for container in containers:
        name = str(container.get("name") or "").lower()
        matched = []
        for label in labels:
            needle = str(label.get("match") or "").strip().lower()
            if label.get("enabled", True) and needle and needle in name:
                matched.append({
                    "id": str(label.get("id") or label.get("name") or needle),
                    "name": str(label.get("name") or needle),
                    "color": str(label.get("color") or "#8b949e"),
                })
        container["labels"] = matched
    return containers


def get_status(runtime, server_ref=None):
    cfg = runtime.load_config()
    server = runtime.resolve_server(cfg, server_ref)
    sid = server["id"]
    snapshot = runtime.DOCKER_MONITOR.get(sid, server["ssh_host"],
                                          cached_only=not runtime.is_server_connected(cfg, sid))
    apply_labels(snapshot.get("containers", []), get_labels(runtime))
    snapshot.update({
        "server_id": server.get("id"),
        "server_name": server.get("name") or server.get("ssh_host"),
        "server_host": server.get("ssh_host"),
    })
    return snapshot


def get_logs(runtime, server_ref, container, tail=200):
    cfg = runtime.load_config()
    server = runtime.resolve_server(cfg, server_ref)
    try:
        with server_work.connected(runtime.CONFIG_DIR, server["id"], runtime.load_config):
            result = collect_docker_logs(server["ssh_host"], container, tail=tail)
    except server_work.ServerDisconnected as exc:
        result = {"ok": False, "logs": "", "message": str(exc)}
    result.update({"server_id": server.get("id"), "container": container})
    return result


def action(runtime, server_ref, container, operation):
    cfg = runtime.load_config()
    server = runtime.resolve_server(cfg, server_ref)
    try:
        with server_work.connected(runtime.CONFIG_DIR, server["id"], runtime.load_config):
            result = docker_container_action(server["ssh_host"], operation, container)
    except server_work.ServerDisconnected as exc:
        result = {"ok": False, "message": str(exc)}
    result.update({"server_id": server.get("id"), "container": container})
    return result


def scan_services(runtime, server_ref=None):
    cfg = runtime.load_config()
    ref = server_ref.get("id") if isinstance(server_ref, dict) else server_ref
    server = runtime.resolve_server(cfg, ref)
    services = []
    try:
        with server_work.connected(runtime.CONFIG_DIR, server["id"], runtime.load_config):
            res = server_work.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                 server["ssh_host"], "ss -tlnp 2>/dev/null"],
                capture_output=True, text=True, timeout=15,
            )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if "LISTEN" not in line:
                    continue
                parts = line.split()
                if len(parts) < 4:
                    continue
                addr_port = parts[3]
                match = re.search(r":(\d+)$", addr_port)
                if not match:
                    continue
                port = int(match.group(1))
                if port in (22, 53, 54):
                    continue
                proc = "Unknown"
                proc_match = re.search(r'users:\(\("([^"]+)"', line)
                if proc_match:
                    proc = proc_match.group(1)
                services.append({
                    "port": port, "address": addr_port, "process": proc,
                    "label": runtime.DEFAULT_LABELS.get(port, proc),
                })
    except Exception:
        pass
    return services
