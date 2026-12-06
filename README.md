<p align="center">
  <img src="assets/favicon.png" alt="DevBoost" width="96">
</p>

<h1 align="center">DevBoost</h1>

<p align="center">A dashboard for macOS and iOS, for remote development servers. Quickly helping you stay organized and your services to be observed. </p>

## Features

### Overview

One home screen per server summarizes forwards, Docker, folder syncs, services, and AI usage, on the desktop dashboard and the iOS app.

<table align="center">
  <tr>
    <th>Desktop</th>
    <th>Mobile</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/desktop-home.png"><img src="assets/screenshots/desktop-home.png" alt="Desktop home" height="360"></a></td>
    <td><a href="assets/screenshots/mobile-home.png"><img src="assets/screenshots/mobile-home.png" alt="Mobile home" height="360"></a></td>
  </tr>
</table>

### Terminal & tmux sessions

Open a terminal to your target server straight from the iOS app. DevBoost lists the existing tmux sessions on the server, so you can jump into one with a single tap or create a new session, and pick up your work exactly where you left off. A row of shortcut buttons above the keyboard puts keys like `Esc`, `Tab`, `Ctrl` and the arrows within reach, which makes working on a remote dev box from your phone genuinely easy.

<table align="center">
  <tr>
    <th>Sessions</th>
    <th>Keyboard shortcuts</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/mobile-terminal.png"><img src="assets/screenshots/mobile-terminal.png" alt="Mobile terminal with tmux sessions" height="360"></a></td>
    <td><a href="assets/screenshots/mobile-terminal-keyboard.png"><img src="assets/screenshots/mobile-terminal-keyboard.png" alt="Mobile terminal keyboard shortcut buttons" height="360"></a></td>
  </tr>
</table>

### Port forwards

Forward remote ports over SSH for one session (`Once`) or keep them alive automatically with `launchd` (`Auto`), and open forwarded apps from your Mac or iPhone.

<table align="center">
  <tr>
    <th>Desktop</th>
    <th>Mobile</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/desktop-forwards.png"><img src="assets/screenshots/desktop-forwards.png" alt="Desktop port forwards" height="360"></a></td>
    <td><a href="assets/screenshots/mobile-forwards.png"><img src="assets/screenshots/mobile-forwards.png" alt="Mobile port forwards" height="360"></a></td>
  </tr>
</table>

### Service discovery

DevBoost scans the remote host for listening services and local listeners so you can forward any of them with one click.

<table align="center">
  <tr>
    <th>Desktop</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/desktop-service-discovery.png"><img src="assets/screenshots/desktop-service-discovery.png" alt="Desktop service discovery" height="360"></a></td>
  </tr>
</table>

### Docker

DevBoost finds the Docker containers running on the target server, lists them with their stats and disk usage, and lets you open each container's live logs.

<table align="center">
  <tr>
    <th>Desktop</th>
    <th>Mobile</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/desktop-docker.png"><img src="assets/screenshots/desktop-docker.png" alt="Desktop Docker" height="360"></a></td>
    <td><a href="assets/screenshots/mobile-docker.png"><img src="assets/screenshots/mobile-docker.png" alt="Mobile Docker" height="360"></a></td>
  </tr>
</table>

### Folder sync and file transfer

Sync folders over SSH with safe two-way merging or one-way mirroring from the desktop, and upload files, photos, or videos to the server from your phone.

<table align="center">
  <tr>
    <th>Desktop</th>
    <th>Mobile</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/desktop-folder-syncs.png"><img src="assets/screenshots/desktop-folder-syncs.png" alt="Desktop folder syncs" height="360"></a></td>
    <td><a href="assets/screenshots/mobile-sftp.png"><img src="assets/screenshots/mobile-sftp.png" alt="Mobile file transfer" height="360"></a></td>
  </tr>
</table>

### AI usage

Track usage windows, limits, and balances for supported AI provider accounts on each machine.

<table align="center">
  <tr>
    <th>Desktop</th>
    <th>Mobile</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/desktop-usages.png"><img src="assets/screenshots/desktop-usages.png" alt="Desktop AI usage" height="360"></a></td>
    <td><a href="assets/screenshots/mobile-usage.png"><img src="assets/screenshots/mobile-usage.png" alt="Mobile AI usage" height="360"></a></td>
  </tr>
</table>

### Menu bar and Live Activities

Keep an eye on usage without opening the dashboard: from the macOS menu bar item or an iOS Live Activity on the lock screen.

<table align="center">
  <tr>
    <th>macOS menu bar</th>
    <th>iOS Live Activity</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/menubar-item.png"><img src="assets/screenshots/menubar-item.png" alt="macOS menu bar item" height="360"></a></td>
    <td><a href="assets/screenshots/mobile-live-activities.png"><img src="assets/screenshots/mobile-live-activities.png" alt="iOS Live Activity" height="360"></a></td>
  </tr>
</table>

### Server management

Add, connect, reorder, and switch between servers; the selected server drives forwards, Docker, syncs, services, and usage.

<table align="center">
  <tr>
    <th>Desktop</th>
  </tr>
  <tr>
    <td><a href="assets/screenshots/desktop-server-setup.png"><img src="assets/screenshots/desktop-server-setup.png" alt="Desktop server management" height="360"></a></td>
  </tr>
</table>

## How to run

Requirements: macOS, Python 3, SSH access to at least one development server, and
`rsync` for folder sync.

From a checkout:

```bash
./run-app.sh
```

This builds and launches the menu-bar app and dashboard at
<http://localhost:3080>. Use `./run-app.sh --foreground` to keep app output in
the terminal. Configure servers in the dashboard, or set the initial server in
the per-user `.env` file before the first launch. Runtime state is kept outside
the repository.

## Using DevBoost

The dashboard shows active forwards, remote services, Docker data, folder syncs,
and usage accounts. Common CLI commands are:

```bash
devboost                 # list forwards
devboost add 8080        # forward remote port 8080 for this session
devboost add 3030 --always "Grafana"
devboost scan            # find listening remote services
devboost sync            # list folder syncs
devboost docker          # show remote containers
devboost usage --refresh # refresh provider usage
devboost clean           # clean orphaned SSH forwards
devboost ui              # open the dashboard
```

Forwards and syncs can be changed between temporary (`Once`) and persistent
(`Auto`) operation. Two-way sync is always a safe merge: newer files win and
deletions never propagate. `mirror --delete` is available only for one-way sync.

## Development

DevBoost is a standard-library-only Python project. The main compatibility entry
point is [`devboost.py`](devboost.py); the dashboard assets live in `dashboard/`.

Run checks before contributing:

```bash
python3 -W error::SyntaxWarning -m py_compile devboost.py
python3 -m unittest discover tests -v
xcodebuild test -project ios/DevBoost/DevBoost.xcodeproj -scheme DevBoost \
  -destination 'platform=iOS Simulator,name=iPhone 17' CODE_SIGNING_ALLOWED=NO
```

The iOS scheme includes unit tests and first-run UI tests; see
[`ios/DevBoost/README.md`](ios/DevBoost/README.md) for mobile coverage details.

Optional local helpers are collected in [`scripts/`](scripts/). For example,
`scripts/send_state_to_phone.py` can publish a redacted dashboard summary via
ntfy; keep `NTFY_TOPIC` and any other personal settings in your environment or
the user-owned DevBoost `.env`, never in this repository.

Please open an issue or pull request with improvements, bug reports, tests, or
ideas. Contributions are welcome.

### Diagnosing disappearing port forwards

DevBoost automatically writes `config.json.diagnostics.jsonl` beside the active
`config.json` (including when `DEVBOOST_APP_DIR` overrides the state directory).
The journal records config save requests, concurrent merge inputs/results, atomic
write attempts and commits, read failures, backup/default recovery, and changes
observed on reads. Each event includes UTC time, process and thread identity,
code/config paths, and the caller stack. Forward ports, server IDs, connection
state, and config revision hashes distinguish deleted records from a changed
server selection or a different runtime/state directory. Unchanged polling reads
are suppressed; writes remain recorded.

After a disappearance, preserve the journal and its `.1` through `.4` rotations
from the affected state directory, plus `config.json.bak`, before further edits.
Compare `config_write_begin` with its matching `config_write_committed` transaction,
and inspect `config_merge` and the caller stack to identify the writer. An observed
change without a matching write may come from another runtime or external writer.
The journal contains only selected forward/connection fields, never full configs,
labels, SSH destinations, credentials, or command arguments. Treat server IDs and
local paths as private when sharing it. Files are created with owner-only access;
the journal rotates at 2 MiB with four backups. Diagnostic I/O failures do not
prevent normal saves. It does not identify external programs that edit the file
or capture changes that occur entirely between DevBoost reads.

Process entries also include code revision hashes and process start timestamps;
save requests identify the snapshot and process that loaded it. The launcher
journals legacy config copies before and after copying. Journal failures emit a
once-per-process/path warning to stderr (the normal app log for detached runs).
All participating runtimes must use the updated code; old binaries and external
writers cannot supply caller identity to this journal.

Diagnostics also correlate POST request routes (without bodies, cookies, or query
strings) with forward operations and persistence events. They record config-lock
wait/acquire/release, SSH and launchctl command outcomes, requested process kills,
and changes in each server view's configured ports, agent paths, SSH PIDs, listener
state, and visible rows. A read-only process census at Python command startup and
after detected record loss captures Python/DevBoost/SSH/rsync PIDs, parent PIDs,
and executable paths, without command arguments. A census is a point-in-time
snapshot; it cannot identify an external writer that already exited.

Python commands journal startup and normal/exception exits. The native launcher
logs structured `DevBoostDiagnostic` lines for native startup, duplicate-instance
rejection, backend and tunnel/sync worker spawn/exit/failure to existing stderr
logs (the app log or each forward agent's `.err` log). Forced termination can
prevent exit events. Rebuild/relaunch the packaged app and replace old workers
through the normal launcher workflow to activate this coverage. Merely editing
the checkout does not instrument processes already running from an older bundle.

If the journal lock stays busy for 250 ms or a journal write fails, the complete
structured event falls back to stderr with the `DevBoostDiagnostic` prefix;
unchanged-state suppression only advances after a successful journal append so
failed observations are retried. Forked Python children reset their process
identity, inherited logging mutex, and request context. Listener/process discovery
(`lsof`/`ps`) records exit-code changes and exceptions, distinguishing a failed
scan from an empty result. Scoped `DevBoost-tunnel` and `DevBoost-dashboard`
commands are included in command-outcome tracing.
Legacy and server-specific label/rule port keys are recorded without label text,
so disappearance of a legacy label-only port is observable even when the
`forward_configs` list itself never changes.
