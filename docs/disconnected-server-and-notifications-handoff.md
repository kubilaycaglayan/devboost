# Handoff: stop disconnected-server activity and reduce background notifications

## Objective and user decisions

The user explicitly requires: **a disconnected server's activities must all stop**.
They do not rely on tunnels belonging to disconnected servers.

Fix that behavior and the repeated macOS “DevBoost can run in the background”
notifications. Keep the implementation focused on the existing runtime and job
registration paths. This document is an implementation handoff, not a statement
that the fixes have been implemented.

## Scope

- Stop DevBoost-owned tunnels, sync workers, and server-specific remote work when
  the associated server is disconnected.
- Prevent new work for that server until explicit reconnection, including work
  started through CLI/API entry points or scheduled workers.
- Enforce the same rule after app startup and relaunch.
- Preserve saved forwards, labels, sync settings, history, and existing reconnect
  intent. Disconnect is suspension, not deletion.
- Avoid unnecessary background-job registrations and repeated notifications.
- Leave other connected servers' activities and server-independent local usage
  collection functioning.

Stopping activity means stopping DevBoost's operations and owned local processes.
It does not mean stopping remote Docker containers, remote services, or arbitrary
SSH sessions started outside DevBoost.

## Confirmed findings

These findings were checked on 2026-12-06 against the checkout and running app.
Revalidate live state before implementation; the counts below are observations,
not values to hard-code.

### Broken server runtime binding

In `devboost_app/server_management.py`:

- `enforce_server_runtime_state()` and `set_server_connected()` call
  `suspend_server_runtime()` / `restore_server_runtime()`.
- Those two helpers are absent from `_FUNCTIONS`, so `_bound_functions()` does not
  bind their global lookups to the compatibility runtime.
- The helpers reference runtime callbacks unavailable in their original module
  globals. Their broad exception handlers silently swallow the failures.
- An isolated reproduction using mocked runtime callbacks invoked zero suspension
  callbacks for a disconnected server and zero restoration callbacks for a
  connected server. The installed module matched the checkout.

The live `art` server was disconnected in config while its 14 persistent tunnel
jobs remained loaded and running/retrying. Their SSH logs showed connection
failures. This establishes a real lifecycle bug; simply hiding disconnected
servers in the dashboard is insufficient.

### Background registration and notification churn

- There were 19 tunnel plists and three sync plists. All 19 persistent forward
  records had corresponding tunnel jobs. One sync plist referenced a sync ID no
  longer present in config; it was not loaded when checked.
- macOS background-task logs contained 40 DevBoost advisory notification requests
  in the preceding two hours, including 38 immediately following the relaunch.
- At relaunch, logs showed 23 existing DevBoost background records being replaced
  with records marked `not notified` after detecting a modified plist or
  executable. Notification requests followed in bursts.
- `build-app.sh` recompiles the shared native executable, ad-hoc signs the bundle,
  and replaces the installed app. `codesign` reported no Team Identifier.
- Tunnel and sync plists point at that shared native executable.
- `create_launchagent()` and `create_sync_agent()` rewrite/reload existing jobs
  without first checking whether their definitions changed. Startup has multiple
  restore paths.

The logs establish the notification bursts and registration resets. They do not
prove that eliminating redundant reloads alone will prevent notifications after
an actual executable update. Do not promise zero macOS notifications.

### Other observed activity

There was a local-port 9156 bind conflict and repeated SSH timeouts. These are
runtime findings, not proof of the notification trigger. Do not expand this patch
into SSH connectivity troubleshooting or port reassignment. Correctly suspending
jobs for disconnected servers should remove their participation in conflicts.

## Implementation plan

### 1. Fix and verify the runtime binding

Repair binding of the existing suspension/restoration helpers. Add regression
coverage through the real public lifecycle entry points, rather than mocking the
helpers whose binding is broken.

Verify that disconnect reaches tunnel suspension, owned process shutdown, and
sync suspension. Verify that reconnect reaches the existing restore callbacks.
Keep cleanup failures observable using the diagnostics already present. A failed
stop must not be silently reported as successful completion of all cleanup.

### 2. Make disconnect stop existing work and prevent restarts

Review the current stop paths before adding mechanisms:

- `devboost_app/server_management.py`: connection-state changes, startup
  enforcement, and server suspension/restoration.
- `devboost_app/forwarding.py`: persistent/session tunnels, process ownership,
  launchd suspension, and reconnect behavior.
- `devboost_app/folder_sync.py`: scheduled jobs and an already-running sync.

Stop scheduling/restarting a disconnected server's jobs and terminate its
DevBoost-owned activity, including in-flight work. Unloading a scheduled job is
not by itself evidence that every active child operation has stopped. Determine
how current operations own their subprocesses and implement the smallest
server-scoped cancellation needed for this requirement.

Handle concurrent disconnect/start operations: once disconnection takes effect,
late requests and stale workers must not start or recreate server work. Avoid
stale config saves reversing the disconnected state. Keep process attribution
specific enough that stopping one server cannot stop another server's jobs or an
unrelated user's SSH process.

### 3. Check all existing entry points for disconnected-server activity

An API-only check is insufficient because workers and CLI paths can bypass it.
Audit the existing call paths, including:

- Forward creation/restoration and scheduled/manual sync execution.
- Remote browsing and service scanning.
- Docker monitoring, logs, and actions.
- Server-specific usage refreshes and remote command execution.

Relevant files include `dashboard/http.py`, `devboost_app/cli.py`,
`devboost_app/docker_service.py`, `docker_monitor.py`,
`devboost_app/usage_accounts.py`, `devboost_app/usage_service.py`, and
`remote_transport.py`.

`_run_sync_unlocked()` already checks connection state before remote work;
verify and retain that behavior, then cover active cancellation and start races.
Other paths must be inspected rather than assumed to be guarded. Disconnected
views may show saved configuration or cached results, but must not trigger remote
refreshes. Reuse existing response conventions; do not introduce a new product
workflow or reconnect automatically as a side effect of a request.

### 4. Enforce suspension at startup; preserve existing reconnect semantics

Reconcile jobs left behind by earlier app versions so disconnected servers have
no active jobs after startup. Keep their records available for later reconnect.
Do not activate disconnected servers during legacy-agent migration or refresh.

On explicit reconnect, preserve the existing intended behavior: restore Always
forwards and Auto syncs, and resume Once forwards that were running before
suspension through the existing resume flag. Do not turn stopped Once forwards
into running ones or immediately rerun interrupted one-off operations merely
because the server reconnects.

### 5. Reduce notification-producing registration changes

For existing forward/sync agents, compare the desired definition with the
installed plist and check registration state before changing anything.

- Unchanged, already registered jobs: no plist rewrite or unload/load cycle.
- Missing registrations: register only when the server should be active.
- Changed definitions: update only the affected job.
- Disconnected servers: keep inactive; do not register/restart their jobs during
  refresh or migration.

Check `run-app.sh`, the `refresh-agents` CLI branch, packaged-app startup, and
server restoration so overlapping paths do not repeatedly register the same job.
Preserve necessary targeted recovery; absence of an SSH listener is not by itself
proof that a launchd registration is missing.

Inspect stale DevBoost-owned entries, including the observed obsolete sync
plist. Remove only entries established to have no corresponding saved record;
never treat a disconnected server's saved job as obsolete solely because it is
inactive.

Notification behavior:

- Do not add a notification/toast for every job stopped, restored, or repaired.
- Use the existing diagnostics for routine details. Surface an actionable cleanup
  failure through the existing operation response instead of a notification burst.
- Do not disable macOS notifications or reset its background-task database.
- Verify ordinary startup/reconnect and genuine rebuilds separately. The shared
  ad-hoc-signed executable remains an explicit notification risk on rebuild.
- If preventing the remaining rebuild notification burst requires a signing
  change or service redesign, report the evidence and discuss that separately.
  Do not silently broaden this patch or guarantee a particular OS banner count.

## Non-goals and invariants

- No single-service supervisor or consolidation of all SSH processes in this patch.
- No new dependencies, broad system permissions, or system-wide process kills.
- No changes to port mappings, labels, Once/Always choices, Auto schedules, or
  folder-sync merge/deletion semantics.
- No unrelated usage-provider fixes or changes to existing uncommitted work.
- No automatic clearing of saved records to make runtime cleanup easier.

## Validation and acceptance criteria

Use isolated state and mocked launchctl/process operations for automated tests.
Tests must not register real temporary agents or affect the user's running jobs.
Cover these behaviors:

1. Public disconnect/reconnect paths invoke the actual runtime callbacks.
2. Disconnect stops both Always and Once forwards, scheduled syncs, active syncs,
   and other DevBoost-owned server work identified by the entry-point audit.
3. New CLI/API/worker work is rejected or skipped while disconnected. Concurrent
   starts and stale workers cannot recreate jobs after suspension.
4. Startup stops leftover jobs belonging to disconnected servers. Their saved
   config and reconnect intent remain intact.
5. Other connected servers and unrelated SSH processes remain unaffected.
6. Repeated disconnects are safe. Repeated reconciliation of healthy unchanged
   jobs causes no plist rewrites or registration calls.
7. Missing or changed jobs for connected servers are still restored correctly;
   cleanup/registration failures are visible rather than silently swallowed.
8. Cached disconnected views perform no remote work. Local usage collection is
   unaffected by a remote server's disconnected state.

Required repository checks:

- `python3 -W error::SyntaxWarning -m py_compile devboost.py`
- Extract the scripts from `HTML_DASHBOARD` and run `node --check`.
- `python3 -m unittest discover tests -v`
- Smoke-test changed API behavior against a live server with an isolated
  `DEVBOOST_APP_DIR` and no real remote operations.
- If native code changes, run the appropriate Swift type check.

Do not rebuild/relaunch the user's app during implementation unless explicitly
requested. When live validation is authorized, verify saved records before and
after, disconnected-server process/job absence, continued connected-server
operation, and macOS background-task notification requests. Compare ordinary
relaunch behavior with an actual rebuilt executable; report any remaining
notification burst rather than declaring it solved from unit tests alone.

## Handoff deliverable

Implement only this focused lifecycle/registration fix. Report changed behavior,
test evidence, any remaining rebuild-related notification limitation, and whether
live validation has been performed. Keep unrelated working-tree changes intact.
