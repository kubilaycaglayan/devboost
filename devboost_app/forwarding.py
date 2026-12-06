"""SSH forwarding and LaunchAgent management service."""

from . import config_diagnostics as diagnostics
from . import launch_agents, server_work

import inspect
import glob
import os
import plistlib
import re
import shlex
import signal
import subprocess
import time
import types
import uuid


class _RuntimeGlobals(dict):
    def __init__(self, runtime, base):
        super().__init__(base)
        self._runtime = runtime

    def __missing__(self, key):
        try:
            return getattr(self._runtime, key)
        except AttributeError as exc:
            raise KeyError(key) from exc


_FUNCTIONS = ["_start_session_forward","get_plist_label","get_plist_path","_infer_server_id_for_plist","_resolve_forward_server","_forward_process_belongs_to_server","is_server_reachable","get_listening_ports","_extract_ssh_destination","get_ssh_forwards","get_launchagents","get_launchagents_for_server","_scan_all_agents_raw","get_all_forwards_status","get_servers_status","create_launchagent","restore_always_forward_agents","remove_launchagent","remove_launchagents_for_server","suspend_launchagents_for_server","restore_launchagents_for_server","kill_port_processes","kill_server_processes","add_forward","update_forward_label","remove_forward","toggle_always","clean_orphaned_tunnels"]
_FUNCTIONS += ["_create_launchagent", "_add_forward", "_require_connected_forward_server",
               "_owned_forward_agents"]


def get_plist_label(port, server_id=None):
    # Legacy single-arg format preserved for the default server (backward compat with
    # existing tests and already-installed LaunchAgents): "<prefix>-<port>".
    # Additional servers are namespaced: "<prefix>-<server_id>-<port>" to avoid
    # filename collisions when two hosts forward the same local port.
    if server_id is None:
        return f"{AGENT_PREFIX}-{port}"
    try:
        cfg = load_config()
        legacy_id = get_legacy_server(cfg).get("id")
    except Exception:
        legacy_id = None
    if legacy_id is not None and server_id == legacy_id:
        # Keep legacy filename for the bootstrap server so existing agents survive
        # pinning/reordering tabs. Additional servers are namespaced below.
        return f"{AGENT_PREFIX}-{port}"
    safe_sid = re.sub(r"[^A-Za-z0-9_-]+", "-", str(server_id)) or "server"
    return f"{AGENT_PREFIX}-{safe_sid}-{port}"

def get_plist_path(port, server_id=None):
    return os.path.join(LAUNCH_AGENTS_DIR, f"{get_plist_label(port, server_id)}.plist")

def _resolve_forward_server(cfg, server_ref=None):
    if server_ref is None:
        return resolve_server(cfg)
    server = get_server(cfg, server_ref)
    if not server:
        raise ValueError(f"Unknown server: {server_ref}")
    return server

def _forward_process_belongs_to_server(dest, server, cfg):
    if dest and dest == server.get("ssh_host"):
        return True
    ip = server.get("ip")
    if not dest or not ip or dest != ip:
        return False
    owners = [srv for srv in cfg.get("servers", []) if srv.get("ip") == ip]
    return len(owners) == 1 and owners[0].get("id") == server.get("id")

def _infer_server_id_for_plist(data, ssh_dest, port):
    """Best-effort attribution of a LaunchAgent plist to a server id."""
    try:
        cfg = load_config()
        servers = cfg.get("servers", [])
    except Exception:
        servers = []
    # Primary: match ssh destination arg to a known server
    if ssh_dest:
        host_matches = [srv for srv in servers if ssh_dest == srv.get("ssh_host")]
        if len(host_matches) == 1:
            return host_matches[0].get("id")
        ip_matches = [srv for srv in servers if ssh_dest == srv.get("ip")]
        if len(ip_matches) == 1:
            return ip_matches[0].get("id")
    # Secondary: parse namespaced label "<prefix>-<server_id>-<port>"
    try:
        label = data.get("Label", "")
        prefix = AGENT_PREFIX + "-"
        if label.startswith(prefix):
            rest = label[len(prefix):]
            # rest is either "<port>" (legacy default) or "<server_id>-<port>"
            if "-" in rest:
                maybe_sid, _, maybe_port = rest.rpartition("-")
                if maybe_port == str(port) and any(s.get("id") == maybe_sid for s in servers):
                    return maybe_sid
    except Exception:
        pass
    return None

def is_server_reachable(ssh_host=None, server=None):
    if not isinstance(server, dict):
        server = get_server(load_config(), ssh_host or SSH_HOST)
    if not server:
        return False
    try:
        with server_work.connected(CONFIG_DIR, server["id"], load_config):
            res = server_work.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=2", server["ssh_host"], "true"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
            )
        return res.returncode == 0
    except Exception:
        return False

def get_listening_ports():
    """Returns dict of {port: {'pid': int, 'cmd': str, 'node': str}}."""
    ports = {}
    try:
        res = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True)
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 9:
                cmd, pid, node = parts[0], parts[1], parts[8]
                m = re.search(r":(\d+)$", node)
                if m:
                    p = int(m.group(1))
                    ports[p] = {"cmd": cmd, "pid": int(pid), "node": node}
    except Exception:
        pass
    return ports

def _extract_ssh_destination(cmdline):
    """Extract the SSH destination without treating option values as hosts."""
    try:
        tokens = shlex.split(cmdline.strip())
        if tokens and tokens[0].isdigit():
            tokens.pop(0)
        ssh_index = next((i for i, token in enumerate(tokens)
                          if os.path.basename(token) == "ssh" or token == get_tunnel_executable()), None)
        if ssh_index is None:
            return ""
        args = tokens[ssh_index + 1:]
        takes_value = {"-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J",
                       "-L", "-l", "-m", "-O", "-o", "-P", "-p", "-Q", "-R", "-S", "-W", "-w"}
        positional = []
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--":
                positional.extend(args[i + 1:])
                break
            if token in takes_value:
                i += 2
                continue
            if token.startswith("-"):
                i += 1
                continue
            positional.append(token)
            i += 1
        for token in reversed(positional):
            if re.match(r"^[\w.@-]+$", token):
                return token
    except Exception:
        pass
    return ""

def get_ssh_forwards(server=None, server_id=None):
    """Parses ps output to find SSH forwards, optionally filtered to one server.

    Without a server filter returns all DevBoost-like forwards (backward compat).
    With a server, matches destination host or configured IP.
    """
    target_server = None
    if isinstance(server, dict):
        target_server = server
    elif server_id:
        try:
            cfg = load_config()
            srv = get_server(cfg, server_id)
            if srv:
                target_server = srv
        except Exception:
            pass
        if target_server is None:
            return []
    forwards = []
    listening_ports = get_listening_ports()
    try:
        cfg = load_config()
    except Exception:
        cfg = {"servers": []}
    known_hosts = {host for srv in cfg.get("servers", [])
                   for host in (srv.get("ssh_host"), srv.get("ip")) if host}
    try:
        res = subprocess.run(["ps", "-A", "-o", "pid,command"], capture_output=True, text=True)
        for line in res.stdout.splitlines():
            if "ssh" in line and "-L" in line:
                dest = _extract_ssh_destination(line)
                if target_server:
                    if not _forward_process_belongs_to_server(dest, target_server, cfg):
                        continue
                else:
                    if dest not in known_hosts and dest not in {"localhost", "127.0.0.1"}:
                        continue
                m = re.search(r"-L\s+(?:127\.0\.0\.1:|localhost:)?(\d+):(?:127\.0\.0\.1|localhost)?:?(\d+)", line)
                if m:
                    local_p = int(m.group(1))
                    remote_p = int(m.group(2))
                    try:
                        pid = int(line.strip().split()[0])
                    except ValueError:
                        continue
                    is_listen = (local_p in listening_ports and listening_ports[local_p]["pid"] == pid)
                    forwards.append({
                        "pid": pid,
                        "local_port": local_p,
                        "remote_port": remote_p,
                        "is_listening": is_listen,
                        "cmd": line.strip(),
                        "ssh_dest": dest,
                    })
    except Exception:
        pass
    return forwards

def get_launchagents(server_id=None):
    """Finds all LaunchAgents for port forwarding (both current prefix and legacy formats).

    Returns {port: agent} for backward compat when server_id is None and only one
    server exists; otherwise returns {(server_id, port): agent} flattened per server.
    For multi-server callers use get_launchagents_for_server(server).
    """
    # Full discovery with server attribution
    by_server_port = {}
    patterns = [
        os.path.join(LAUNCH_AGENTS_DIR, f"{AGENT_PREFIX}-*.plist"),
        os.path.join(LAUNCH_AGENTS_DIR, "com.*.ssh-forward-*.plist"),
        os.path.join(LAUNCH_AGENTS_DIR, "*ssh-forward-*.plist"),
    ]
    seen_paths = set()
    for pat in patterns:
        for plist_path in glob.glob(pat):
            if plist_path in seen_paths:
                continue
            seen_paths.add(plist_path)
            m = re.search(r"-(\d+)\.plist$", plist_path)
            if m:
                port = int(m.group(1))
                try:
                    with open(plist_path, "rb") as f:
                        data = plistlib.load(f)
                        remote_port = port
                        ssh_dest = ""
                        args = data.get("ProgramArguments", [])
                        for i, arg in enumerate(args):
                            if arg == "-L" and i + 1 < len(args):
                                lm = re.search(r"(\d+):(?:127\.0\.0\.1|localhost)?:?(\d+)", args[i+1])
                                if lm:
                                    remote_port = int(lm.group(2))
                        if args:
                            ssh_dest = args[-1] if args[-1] and not args[-1].startswith("-") else ""
                        sid = _infer_server_id_for_plist(data, ssh_dest, port)
                        by_server_port.setdefault((sid, port), {
                            "port": port,
                            "remote_port": remote_port,
                            "label": data.get("Label", get_plist_label(port)),
                            "path": plist_path,
                            "ssh_dest": ssh_dest,
                            "server_id": sid,
                        })
                except Exception:
                    by_server_port.setdefault((None, port), {
                        "port": port,
                        "remote_port": port,
                        "label": get_plist_label(port),
                        "path": plist_path,
                        "ssh_dest": "",
                        "server_id": None,
                    })
    if server_id is not None:
        return {port: agent for (sid, port), agent in by_server_port.items() if sid == server_id}
    # Backward compat: legacy callers expect {port: agent}. If only the default
    # server exists (or attribution failed -> None), flatten None/default entries.
    try:
        default_id = get_legacy_server().get("id")
    except Exception:
        default_id = None
    try:
        cfg_servers = load_config().get("servers", [])
    except Exception:
        cfg_servers = []
    if len(cfg_servers) <= 1:
        flat = {}
        for (sid, port), agent in by_server_port.items():
            if sid is None or sid == default_id:
                flat.setdefault(port, agent)
        # Also surface namespaced entries whose sid didn't resolve (e.g. tests
        # creating mock plists with a foreign host) so legacy flows keep working.
        for (sid, port), agent in by_server_port.items():
            flat.setdefault(port, agent)
        return flat
    # Multi-server without filter: return only unattributed/default flattened to
    # avoid silently mixing hosts; per-server callers should pass server_id.
    flat = {}
    for (sid, port), agent in by_server_port.items():
        if sid is None or sid == default_id:
            flat.setdefault(port, agent)
    return flat

def get_launchagents_for_server(server):
    """LaunchAgents belonging to one server: {port: agent}."""
    sid = server.get("id") if isinstance(server, dict) else server
    # Attributed discovery filtered by sid (handles legacy None attribution)
    result = {}
    try:
        cfg = load_config()
    except Exception:
        cfg = {"servers": []}
    # Direct scan to avoid flattening ambiguity
    patterns = [os.path.join(LAUNCH_AGENTS_DIR, f"{AGENT_PREFIX}-*.plist")]
    for plist_path in glob.glob(patterns[0]):
        m = re.search(r"-(\d+)\.plist$", plist_path)
        if not m:
            continue
        port = int(m.group(1))
        try:
            with open(plist_path, "rb") as f:
                data = plistlib.load(f)
        except Exception:
            continue
        args = data.get("ProgramArguments", [])
        ssh_dest = args[-1] if args and args[-1] and not args[-1].startswith("-") else ""
        inferred = _infer_server_id_for_plist(data, ssh_dest, port)
        # Attribute: explicit match, or legacy unattributed plist whose ssh_dest
        # matches this server, or legacy default-server filename for default server.
        is_legacy_name = os.path.basename(plist_path) == f"{get_plist_label(port)}.plist"
        default_id = None
        try:
            default_id = get_legacy_server(cfg).get("id")
        except Exception:
            pass
        match = False
        if inferred == sid:
            match = True
        elif inferred is None:
            if isinstance(server, dict):
                if _forward_process_belongs_to_server(ssh_dest, server, cfg):
                    match = True
                elif is_legacy_name and sid == default_id:
                    match = True
                elif is_legacy_name and sid is None:
                    match = True
        if match:
            remote_port = port
            for i, arg in enumerate(args):
                if arg == "-L" and i + 1 < len(args):
                    lm = re.search(r"(\d+):(?:127\.0\.0\.1|localhost)?:?(\d+)", args[i+1])
                    if lm:
                        remote_port = int(lm.group(2))
            result[port] = {"port": port, "remote_port": remote_port,
                            "label": data.get("Label", ""), "path": plist_path,
                            "ssh_dest": ssh_dest, "server_id": sid}
    # Fallback: include anything the generic scan attributed to this sid
    for (asid, aport), agent in _scan_all_agents_raw().items():
        if asid == sid:
            result.setdefault(aport, agent)
    return result

def _scan_all_agents_raw():
    """Raw {(server_id, port): agent} scan used by per-server resolution."""
    out = {}
    patterns = [
        os.path.join(LAUNCH_AGENTS_DIR, f"{AGENT_PREFIX}-*.plist"),
        os.path.join(LAUNCH_AGENTS_DIR, "com.*.ssh-forward-*.plist"),
        os.path.join(LAUNCH_AGENTS_DIR, "*ssh-forward-*.plist"),
    ]
    seen = set()
    for pat in patterns:
        for plist_path in glob.glob(pat):
            if plist_path in seen:
                continue
            seen.add(plist_path)
            m = re.search(r"-(\d+)\.plist$", plist_path)
            if not m:
                continue
            port = int(m.group(1))
            try:
                with open(plist_path, "rb") as f:
                    data = plistlib.load(f)
                args = data.get("ProgramArguments", [])
                ssh_dest = args[-1] if args and args[-1] and not args[-1].startswith("-") else ""
                remote_port = port
                for i, arg in enumerate(args):
                    if arg == "-L" and i + 1 < len(args):
                        lm = re.search(r"(\d+):(?:127\.0\.0\.1|localhost)?:?(\d+)", args[i+1])
                        if lm:
                            remote_port = int(lm.group(2))
                sid = _infer_server_id_for_plist(data, ssh_dest, port)
                out.setdefault((sid, port), {"port": port, "remote_port": remote_port,
                                             "label": data.get("Label", ""), "path": plist_path,
                                             "ssh_dest": ssh_dest, "server_id": sid})
            except Exception:
                continue
    return out


def _owned_forward_agents(server_id):
    """Yield each DevBoost plist for a server, including duplicate legacy labels."""
    for path in glob.glob(os.path.join(LAUNCH_AGENTS_DIR, "*.plist")):
        filename = os.path.basename(path)
        if not (filename.startswith(f"{AGENT_PREFIX}-") or "ssh-forward-" in filename):
            continue
        match = re.search(r"-(\d+)\.plist$", filename)
        if not match:
            continue
        try:
            with open(path, "rb") as stream:
                data = plistlib.load(stream)
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        label = data.get("Label")
        args = data.get("ProgramArguments") or []
        if label != filename[:-6] or not args:
            continue
        executable = os.path.basename(args[0])
        if not (label.startswith(f"{AGENT_PREFIX}-")
                or executable == TUNNEL_WRAPPER_NAME
                or (executable == "DevBoost" and args[1:2] == ["--tunnel"])):
            continue
        port = int(match.group(1))
        if _infer_server_id_for_plist(data, args[-1], port) == server_id:
            yield port, path, label

def get_all_forwards_status(server_ref=None):
    cfg = load_config()
    server = _resolve_forward_server(cfg, server_ref)
    sid = server.get("id")
    runtime_active = is_server_connected(cfg, sid)
    ssh_procs = get_ssh_forwards(server=server) if runtime_active else []
    # A disconnected server is configuration-only. Do not inspect the global
    # LaunchAgents/process tables, because those can contain runtime state for
    # another server and must not leak into this server's inactive view.
    agents = get_launchagents_for_server(server) if runtime_active else {}

    all_ports = set()
    all_ports.update(agents.keys())
    for item in cfg.get("forward_configs", []):
        if isinstance(item, dict) and item.get("server_id") == sid:
            try:
                all_ports.add(int(item.get("local_port")))
            except (TypeError, ValueError):
                pass
    for f in ssh_procs:
        all_ports.add(f["local_port"])
    for p_str in get_server_labels(cfg, sid).keys():
        try:
            all_ports.add(int(p_str))
        except ValueError:
            pass

    proc_map = {}
    for proc in ssh_procs:
        lp = proc["local_port"]
        proc_map.setdefault(lp, []).append(proc)
    configured = {}
    for item in cfg.get("forward_configs", []):
        if isinstance(item, dict) and item.get("server_id") == sid:
            try:
                configured[int(item.get("local_port"))] = item
            except (TypeError, ValueError):
                pass

    # Cross-server local-port conflict detection: same local port bound by another host.
    # Maps port -> owner info so the UI can say *which* connection holds the port.
    conflicting_owners = {}
    try:
        all_procs = get_ssh_forwards() if runtime_active else []
        for p in all_procs:
            if not p.get("is_listening"):
                continue
            dest = p.get("ssh_dest", "") or ""
            if _forward_process_belongs_to_server(dest, server, cfg):
                continue
            port = p["local_port"]
            if port in conflicting_owners:
                continue
            owner = next((srv for srv in cfg.get("servers", [])
                          if srv.get("ssh_host") == dest and srv.get("id") != sid), None)
            if owner is None and dest:
                ip_owners = [srv for srv in cfg.get("servers", [])
                             if srv.get("ip") == dest and srv.get("id") != sid]
                if len(ip_owners) == 1:
                    owner = ip_owners[0]
            if owner is not None:
                conflicting_owners[port] = {
                    "server_id": owner.get("id"),
                    "name": owner.get("name") or owner.get("ssh_host"),
                    "ssh_host": owner.get("ssh_host"),
                }
            elif dest:
                # Listening proc for an unknown host — still report the raw destination
                conflicting_owners[port] = {"server_id": None, "name": dest, "ssh_host": dest}
            # else: unattributed listener (no dest parsed) — leave unclaimed
    except Exception:
        pass

    results = []
    orphaned_count = 0

    for port in sorted(all_ports):
        config = configured.get(port, {})
        is_always = port in agents or bool(config.get("always"))
        procs = proc_map.get(port, [])
        active_proc = next((p for p in procs if p["is_listening"]), None)
        orphans = [p["pid"] for p in procs if not p["is_listening"]]
        orphaned_count += len(orphans)

        remote_port = port
        if port in agents:
            remote_port = agents[port]["remote_port"]
        elif config.get("remote_port") is not None:
            remote_port = config.get("remote_port")
        elif procs:
            remote_port = procs[0]["remote_port"]

        label = get_server_labels(cfg, sid).get(str(port))
        if not label:
            label = DEFAULT_LABELS.get(port, f"Port {port}")

        is_active = active_proc is not None
        pid = active_proc["pid"] if active_proc else None

        owner = conflicting_owners.get(port)
        results.append({
            "local_port": port,
            "remote_port": remote_port,
            "label": label,
            "always": is_always,
            "active": is_active,
            "pid": pid,
            "orphans": orphans,
            "plist_label": agents.get(port, {}).get("label") if is_always else None,
            "conflict": owner is not None and not is_active,
            "conflict_with": owner if (owner is not None and not is_active) else None,
        })

    _diagnostic_status(sid, {
        "server_id": sid, "runtime_active": runtime_active,
        "configured": diagnostics.state(cfg)["forwards"],
        "agents": [{"port": port, "path": agent.get("path"), "label": agent.get("label")}
                   for port, agent in agents.items()],
        "processes": [{key: proc.get(key) for key in
                       ("pid", "local_port", "remote_port", "is_listening")} for proc in ssh_procs],
        "visible": [{key: row.get(key) for key in
                     ("local_port", "remote_port", "active", "always", "pid", "orphans", "conflict")}
                    for row in results],
    })
    return {
        "server_id": sid,
        "server_name": server.get("name") or server.get("ssh_host"),
        "server_host": server.get("ssh_host"),
        "server_ip": server.get("ip", ""),
        "server_reachable": is_server_reachable(server=server) if runtime_active else False,
        "runtime_active": runtime_active,
        "forwards": results,
        "orphaned_count": orphaned_count,
        "history": get_port_history(limit=10, exclude_ports=all_ports, server_id=sid),
    }

def get_servers_status():
    """Lightweight per-tab summary for the tab bar (no per-port detail)."""
    cfg = load_config()
    servers = get_servers(cfg)
    sync_agents = {}
    try:
        sync_agents = _scan_sync_agents_raw()
    except Exception:
        sync_agents = {}
    try:
        sync_server_ids = {}
        for s in cfg.get("syncs", []):
            if isinstance(s, dict) and s.get("server_id"):
                sync_server_ids.setdefault(s["server_id"], []).append(s)
    except Exception:
        sync_server_ids = {}
    out = []
    for srv in servers:
        try:
            connected = srv.get("id") in set(cfg.get("connected_server_ids") or [])
            agents = get_launchagents_for_server(srv) if connected else {}
            procs = get_ssh_forwards(server=srv) if connected else []
            active = sum(1 for p in procs if p.get("is_listening"))
            srv_syncs = sync_server_ids.get(srv.get("id"), [])
            auto_syncs = sum(1 for s in srv_syncs if connected and s.get("always") and s.get("id") in sync_agents)
            out.append({
                "id": srv.get("id"),
                "ssh_host": srv.get("ssh_host"),
                "name": srv.get("name") or srv.get("ssh_host"),
                "ip": srv.get("ip", ""),
                "order": srv.get("order", 0),
                "pinned": bool(srv.get("pinned", False)),
                "always_count": len(agents),
                "active_count": active,
                "sync_count": len(srv_syncs),
                "auto_sync_count": auto_syncs,
            })
        except Exception:
            out.append({
                "id": srv.get("id"),
                "ssh_host": srv.get("ssh_host"),
                "name": srv.get("name") or srv.get("ssh_host"),
                "ip": srv.get("ip", ""),
                "order": srv.get("order", 0),
                "pinned": bool(srv.get("pinned", False)),
                "always_count": 0,
                "active_count": 0,
                "sync_count": 0,
                "auto_sync_count": 0,
            })
    return out

def create_launchagent(local_port, remote_port, server_ref=None):
    server = _resolve_forward_server(load_config(), server_ref)
    with server_work.transition(CONFIG_DIR, server["id"]):
        cfg = load_config()
        server = _require_connected_forward_server(cfg, server["id"])
        return _create_launchagent(cfg, server, local_port, remote_port)


def _require_connected_forward_server(cfg, server_id):
    if not is_server_connected(cfg, server_id):
        raise ValueError(f"Server '{server_id}' is disconnected")
    return _resolve_forward_server(cfg, server_id)


def _create_launchagent(cfg, server, local_port, remote_port):
    sid = server.get("id")
    ssh_host = server.get("ssh_host")
    try:
        for proc in get_ssh_forwards():
            if proc.get("local_port") != int(local_port) or not proc.get("is_listening"):
                continue
            if not _forward_process_belongs_to_server(proc.get("ssh_dest"), server, cfg):
                raise ValueError(f"Local port {local_port} is already in use by another connected server")
    except ValueError:
        raise
    except Exception:
        pass
    plist_path = get_plist_path(local_port, sid)
    label = get_plist_label(local_port, sid)
    # Remove any legacy-named agent for the same port+server to avoid duplicates
    # after migrating to namespaced filenames.
    try:
        legacy_path = os.path.join(LAUNCH_AGENTS_DIR, f"{AGENT_PREFIX}-{local_port}.plist")
        if legacy_path != plist_path and os.path.exists(legacy_path):
            try:
                with open(legacy_path, "rb") as f:
                    legacy_data = plistlib.load(f)
                legacy_args = legacy_data.get("ProgramArguments", [])
                legacy_dest = legacy_args[-1] if legacy_args else ""
                if legacy_dest == ssh_host and sid != get_legacy_server(cfg).get("id"):
                    pass  # namespaced server: keep legacy only if it belongs elsewhere
                elif legacy_dest == ssh_host:
                    subprocess.run(["launchctl", "unload", "-w", legacy_path],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    os.remove(legacy_path)
            except OSError:
                pass
    except Exception:
        pass
    data = {
        "Label": label,
        "ProgramArguments": (
            [get_tunnel_executable()] +
            (["--tunnel"] if get_packaged_app_executable() else []) + [
            "-N",
            "-T",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "BatchMode=yes",
            "-L", f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}",
            "-L", f"[::1]:{local_port}:127.0.0.1:{remote_port}",
            ssh_host
            ]
        ),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "StandardOutPath": os.path.join(LOG_DIR, f"devboost-forward-{sid}-{local_port}.log"),
        "StandardErrorPath": os.path.join(LOG_DIR, f"devboost-forward-{sid}-{local_port}.err"),
    }
    launch_agents.reconcile(plist_path, data)
    return plist_path

def restore_always_forward_agents(restore=True):
    """Reconcile connected servers' persistent forwards with launchd.

    The config is the source of truth for which forwards are persistent. This
    repairs jobs left behind by an app update and removes plist-only forwards
    that otherwise appear as Always in the dashboard forever.
    """
    cfg = load_config()
    repaired = 0
    removed = 0
    for server in get_servers(cfg):
        sid = server.get("id")
        if not sid:
            continue
        with server_work.transition(CONFIG_DIR, sid):
            cfg = load_config()
            configured = {}
            for item in cfg.get("forward_configs", []):
                if not isinstance(item, dict) or item.get("server_id") != sid:
                    continue
                try:
                    configured[int(item.get("local_port"))] = item
                except (TypeError, ValueError):
                    continue

            for port, path, label in _owned_forward_agents(sid):
                if port in configured:
                    continue
                try:
                    launch_agents.suspend(path, label)
                    os.unlink(path)
                    removed += 1
                except OSError as exc:
                    _diagnostic_event("stale_forward_cleanup_failed", server_id=sid,
                                      local_port=port, error_type=type(exc).__name__)

            if not restore or not is_server_connected(cfg, sid):
                continue
            for port, item in configured.items():
                if not item.get("always"):
                    continue
                try:
                    create_launchagent(port, int(item.get("remote_port")), server_ref=sid)
                    repaired += 1
                except (OSError, ValueError, TypeError) as exc:
                    _diagnostic_event("forward_restore_failed", server_id=sid, local_port=port,
                                      error_type=type(exc).__name__)
    return {"repaired": repaired, "removed": removed}

def remove_launchagent(local_port, server_ref=None):
    if server_ref is None:
        # Legacy behavior: remove by port across the default view (keeps old tests green)
        agents = get_launchagents()
        if local_port in agents:
            plist_path = agents[local_port]["path"]
            subprocess.run(["launchctl", "unload", "-w", plist_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                os.remove(plist_path)
            except OSError:
                pass
        return
    cfg = load_config()
    server = _resolve_forward_server(cfg, server_ref)
    agents = get_launchagents_for_server(server)
    if local_port in agents:
        plist_path = agents[local_port]["path"]
        subprocess.run(["launchctl", "unload", "-w", plist_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            os.remove(plist_path)
        except OSError:
            pass

def remove_launchagents_for_server(server):
    agents = get_launchagents_for_server(server)
    for port, agent in agents.items():
        try:
            subprocess.run(["launchctl", "unload", "-w", agent["path"]],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            os.remove(agent["path"])
        except OSError:
            pass

def suspend_launchagents_for_server(server):
    """Unload a server's persistent agents but keep their plist configuration."""
    cfg = load_config()
    sid = server.get("id")
    changed = False
    for item in cfg.get("forward_configs", []):
        if (isinstance(item, dict) and item.get("server_id") == sid
                and not item.get("always") and item.get("running")):
            item["resume_on_connect"] = True
            item["running"] = False
            changed = True
    if changed:
        save_config(cfg)
    failures = []
    for _port, path, label in _owned_forward_agents(sid):
        try:
            launch_agents.suspend(path, label)
        except OSError as exc:
            failures.append(f"{label}: {exc}")
    if failures:
        raise OSError(" | ".join(failures))

def restore_launchagents_for_server(server):
    """Reconcile saved forwards and resume suspended Once forwards."""
    cfg = load_config()
    sid = server["id"]
    if not is_server_connected(cfg, sid):
        return
    failures = []
    changed = False
    for item in cfg.get("forward_configs", []):
        if not isinstance(item, dict) or item.get("server_id") != sid:
            continue
        port = item.get("local_port")
        remote_port = item.get("remote_port")
        try:
            if item.get("always"):
                create_launchagent(port, remote_port, server_ref=sid)
            elif item.get("resume_on_connect"):
                _start_session_forward(server, port, remote_port)
                item["running"] = True
                item["resume_on_connect"] = False
                changed = True
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            failures.append(f"Port {port}: {exc}")
    if changed:
        save_config(cfg)
    if failures:
        raise OSError(" | ".join(failures))

def _session_forward_args(server, local_port, remote_port=None):
    remote_port = remote_port if remote_port is not None else local_port
    return [
        "/usr/bin/ssh", "-fN", "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3", "-o", "ExitOnForwardFailure=yes",
        "-o", "BatchMode=yes",
        "-L", f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}",
        "-L", f"[::1]:{local_port}:127.0.0.1:{remote_port}",
        server.get("ssh_host"),
    ]

def _start_session_forward(server, local_port, remote_port=None):
    with server_work.transition(CONFIG_DIR, server["id"]):
        server = _require_connected_forward_server(load_config(), server["id"])
        subprocess.run(_session_forward_args(server, local_port, remote_port),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)

def kill_port_processes(local_port, server_ref=None):
    if server_ref is None:
        ssh_procs = get_ssh_forwards()
    else:
        cfg = load_config()
        ssh_procs = get_ssh_forwards(server=_resolve_forward_server(cfg, server_ref))
    killed = 0
    for p in ssh_procs:
        if p["local_port"] == local_port:
            try:
                _diagnostic_kill(p["pid"], signal.SIGKILL)
                killed += 1
            except OSError:
                pass
    return killed

def kill_server_processes(server, forward_configs=None):
    cfg = load_config()
    if not isinstance(server, dict):
        server = get_server(cfg, server)
    if not server:
        return 0
    if forward_configs is None:
        forward_configs = cfg.get("forward_configs", [])
    # Persistent jobs belong to launchd. A detached Once tunnel can be
    # recognized across dashboard restarts by its full command and saved rule.
    commands = {
        " ".join(_session_forward_args(server, item["local_port"], item.get("remote_port")))
        for item in forward_configs
        if isinstance(item, dict) and item.get("server_id") == server["id"]
        and not item.get("always") and item.get("local_port") is not None
    }
    if not commands:
        return 0
    result = subprocess.run(["ps", "-ww", "-x", "-o", "pid=,command="],
                            capture_output=True, text=True, check=True)
    killed = 0
    failures = []
    for line in result.stdout.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or parts[1].rstrip() not in commands:
            continue
        pid = int(parts[0])
        try:
            _diagnostic_kill(pid, signal.SIGKILL)
            killed += 1
        except ProcessLookupError:
            pass
        except OSError as exc:
            failures.append(f"SSH process {pid}: {exc}")
    if failures:
        raise OSError(" | ".join(failures))
    return killed

def add_forward(local_port, remote_port=None, label="", always=False, server_ref=None):
    server = _resolve_forward_server(load_config(), server_ref)
    with server_work.transition(CONFIG_DIR, server["id"]):
        cfg = load_config()
        server = _require_connected_forward_server(cfg, server["id"])
        return _add_forward(cfg, server, local_port, remote_port, label, always)


def _add_forward(cfg, server, local_port, remote_port, label, always):
    if remote_port is None:
        remote_port = local_port
    sid = server.get("id")
    cfg.setdefault("forward_configs", [])
    cfg["forward_configs"] = [item for item in cfg["forward_configs"]
                               if not (isinstance(item, dict) and item.get("server_id") == sid
                                       and int(item.get("local_port", -1)) == int(local_port))]
    cfg["forward_configs"].append({"server_id": sid, "local_port": int(local_port),
                                    "remote_port": int(remote_port), "always": bool(always),
                                    "running": True, "resume_on_connect": False})
    existing_labels = get_server_labels(cfg, sid)
    if label:
        set_server_label(cfg, sid, local_port, label)
    elif str(local_port) not in existing_labels:
        set_server_label(cfg, sid, local_port, DEFAULT_LABELS.get(int(local_port), f"Port {local_port}"))
    save_config(cfg)
    record_port_history(local_port, remote_port,
                        label=get_server_labels(load_config(), sid).get(str(local_port), ""),
                        server_id=sid)

    kill_port_processes(local_port, server_ref=sid)

    if always:
        create_launchagent(local_port, remote_port, server_ref=sid)
    else:
        remove_launchagent(local_port, server_ref=sid)
        _start_session_forward(server, local_port, remote_port)

def update_forward_label(local_port, label="", server_ref=None):
    """Update a configured forward's display label without restarting its tunnel."""
    local_port = int(local_port)
    if not 1 <= local_port <= 65535:
        raise ValueError("local_port must be a valid port number")
    cfg = load_config()
    server = _resolve_forward_server(cfg, server_ref)
    sid = server.get("id")
    current = next((row for row in get_all_forwards_status(sid)["forwards"]
                    if row["local_port"] == local_port), None)
    if current is None:
        raise ValueError(f"Port {local_port} is not configured for this server")
    set_server_label(cfg, sid, local_port, str(label or "").strip())
    save_config(cfg)

def remove_forward(local_port, server_ref=None):
    cfg = load_config()
    server = _resolve_forward_server(cfg, server_ref)
    sid = server.get("id")
    remove_launchagent(local_port, server_ref=sid)
    kill_port_processes(local_port, server_ref=sid)
    cfg = load_config()
    cfg["forward_configs"] = [item for item in cfg.get("forward_configs", [])
                               if not (isinstance(item, dict) and item.get("server_id") == sid
                                       and int(item.get("local_port", -1)) == int(local_port))]
    remove_server_label(cfg, sid, local_port)
    save_config(cfg)

def toggle_always(local_port, make_always, server_ref=None):
    cfg = load_config()
    server = _resolve_forward_server(cfg, server_ref)
    status = get_all_forwards_status(server.get("id"))
    current = next((f for f in status["forwards"] if f["local_port"] == local_port), None)
    if current is None:
        raise ValueError(f"Port {local_port} is not configured for this server")
    remote_port = current["remote_port"]
    label = current["label"]
    add_forward(local_port, remote_port, label=label, always=make_always, server_ref=server.get("id"))

def clean_orphaned_tunnels(server_ref=None):
    if server_ref:
        cfg = load_config()
        ssh_procs = get_ssh_forwards(server=_resolve_forward_server(cfg, server_ref))
    else:
        ssh_procs = get_ssh_forwards()
    killed = 0
    for p in ssh_procs:
        if not p["is_listening"]:
            try:
                _diagnostic_kill(p["pid"], signal.SIGKILL)
                killed += 1
            except OSError:
                pass
    return killed


def _bound_functions(runtime):
    base = dict(globals())
    namespace = _RuntimeGlobals(runtime, base)
    namespace["subprocess"] = diagnostics.ForwardCommands(runtime, subprocess)
    namespace["_diagnostic_status"] = lambda sid, details: diagnostics.changed(
        runtime, "forward_status_changed", sid, details)
    namespace["_diagnostic_kill"] = lambda pid, sig: diagnostics.signal_process(runtime, pid, sig)
    namespace["_diagnostic_event"] = lambda kind, **details: diagnostics.event(runtime, kind, **details)
    for name in _FUNCTIONS:
        original = base[name]
        if not isinstance(original, types.FunctionType):
            namespace[name] = original
            continue
        namespace[name] = types.FunctionType(
            original.__code__, namespace, original.__name__,
            original.__defaults__, original.__closure__,
        )
        namespace[name].__kwdefaults__ = original.__kwdefaults__
    # Any mocked function on the compatibility runtime is a deliberate seam.
    for name in _FUNCTIONS:
        candidate = getattr(runtime, name, None)
        # The packaged app executes devboost.py as __main__. Its compatibility
        # wrappers must not replace service implementations or recurse.
        candidate_module = getattr(candidate, "__module__", None)
        runtime_module = getattr(runtime, "__name__", "devboost")
        if candidate is not None and candidate_module not in ("devboost", runtime_module):
            namespace[name] = candidate
    return namespace


def invoke(name, runtime, *args, **kwargs):
    namespace = _bound_functions(runtime)
    observed = name not in {"get_plist_label", "get_plist_path", "_infer_server_id_for_plist",
                            "is_server_reachable", "get_listening_ports", "_extract_ssh_destination",
                            "get_ssh_forwards", "get_launchagents", "get_launchagents_for_server",
                            "_scan_all_agents_raw", "get_all_forwards_status", "get_servers_status"}
    details = {}
    try:
        bound = inspect.signature(namespace[name]).bind_partial(*args, **kwargs).arguments
        for key in ("local_port", "remote_port", "always", "make_always"):
            if key in bound and isinstance(bound[key], (int, bool, type(None))):
                details[key] = bound[key]
        server_ref = bound.get("server_ref")
        if isinstance(server_ref, str):
            details["server_id"] = server_ref
        elif isinstance(bound.get("server"), dict):
            details["server_id"] = bound["server"].get("id")
    except (ValueError, TypeError):
        pass
    if observed:
        with diagnostics.span(runtime, "forward_operation", action=name, **details):
            return namespace[name](*args, **kwargs)
    try:
        return namespace[name](*args, **kwargs)
    except Exception as exc:
        diagnostics.event(runtime, "forward_query_failed", action=name,
                          error_type=type(exc).__name__, errno=getattr(exc, "errno", None))
        raise
