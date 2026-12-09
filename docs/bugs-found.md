# Bugs found

Investigated 2026-12-04 against commit `28f274e` and the current worktree.
Scope: configuration persistence, forward creation, and dashboard POST parsing.
These are confirmed findings, not fixes. The existing Claude usage edits were
left untouched. This review does not claim exhaustive coverage of the application.

## 1. Stale background saves still overwrite server metadata (high)

**Source:** `devboost_app/configuration.py:239` (`save_config`),
`devboost_app/usage_accounts.py:120` (`get_usage_status`).

Only `forward_configs`, `labels`, and `server_labels` are merged against the
latest disk contents. Every other field is replaced from the caller's snapshot.
Usage refresh holds that snapshot while waiting for provider results and then
saves it, creating a realistic window for overwriting a user's changes.

**Reproduction:** Load two snapshots. Change a server name in the second and
save it. Add a usage snapshot to the first and save it. Reload: the server name
has reverted. The probe below prints `STALE_SERVER_EDIT: True`.

**Impact:** Server edits can silently disappear. The same replacement mechanism
also exposes other unmerged settings, including accounts and sync configuration,
to lost updates; those individual operations were not separately reproduced.
The preceding port-label fix does not address these other fields.

**Suggested fix:** Apply mutations under a locked read/modify/write transaction,
or merge explicit changes for all independently editable state. Add a regression
that interleaves a slow usage refresh with a server edit.

## 2. Invalid forward ports are persisted before validation (medium)

**Source:** `devboost_app/forwarding.py:821` (`add_forward`),
`dashboard/http.py:312` (POST `/api/forward`).

`add_forward` converts ports with `int()` but never checks the valid range
1–65535. It saves the rule and label before attempting SSH. The API forwards
its supplied numbers directly to this function.

**Reproduction:** Call `add_forward(70000, remote_port=-1, ...)` with tunnel
side effects stubbed. Reloading config contains `(70000, -1)`, as printed below.

**Impact:** Invalid rules and history entries are accepted into persistent
state. SSH cannot establish the requested forward. Noninteger JSON values can
also raise uncaught `TypeError` because the route only catches `ValueError`.
The numeric-range persistence failure was directly reproduced.

**Suggested fix:** Validate both ports before any save or tunnel cleanup; return
a client error for invalid values. Test boundary values and JSON types.

## 3. Session SSH failures are silently treated as success (high)

**Source:** `devboost_app/forwarding.py:782` (`_start_session_forward`),
`devboost_app/forwarding.py:821` (`add_forward`), `dashboard/http.py:312`.

The SSH subprocess discards stderr and its return code is ignored. The rule is
already saved as `running: true`. `add_forward` returns normally, so the HTTP
route responds with `ok: true` and “forwarded successfully” even when SSH fails.

**Reproduction:** Keep the real session starter but replace `subprocess.run`
with a completed process having exit code 255. `add_forward` returns normally;
the probe prints `SSH_FAILURE_NOT_REPORTED: True`.

**Impact:** Authentication, host connectivity, and bind failures appear to be
successful additions. Status may subsequently reveal an inactive tunnel, but
the creation response gives no actionable explanation.

**Suggested fix:** Inspect SSH's result, retain a useful bounded error message,
and propagate startup failure to the API. Define whether failed rules remain
configured, and ensure the persisted state matches that decision.

## 4. Valid JSON with a nonobject root crashes POST request handling (medium)

**Source:** `dashboard/http.py:66` (`_read_json`),
`dashboard/http.py:297` (`do_POST`).

The JSON reader accepts any JSON root. After parsing, `/api/forward` calls
`body.get(...)` without checking that the body is an object. A list therefore
raises `AttributeError` outside the parsing error handler.

**Reproduction:** Send `POST /api/forward`, `Content-Type: application/json`,
body `[]` to the isolated local HTTP server. The client receives
`RemoteDisconnected`, not a JSON 400 response. The server remains running;
this finding concerns the individual request.

**Suggested fix:** Require a dictionary immediately after JSON parsing and
respond with HTTP 400 for array, string, number, boolean, and null roots.

## Reproduction harness

Run from the repository root with `python3`. This uses a temporary
`DEVBOOST_APP_DIR`, an ephemeral loopback HTTP port, and mocked tunnel/process
side effects. It neither edits the user's configuration nor starts SSH.
The HTTP server suppresses its expected exception traceback in finding 4.

```python
import os,tempfile,subprocess,threading,urllib.request,http.client,json,sys
from unittest.mock import patch
sys.path.insert(0,os.getcwd())
with tempfile.TemporaryDirectory() as state:
 os.environ['DEVBOOST_APP_DIR']=state
 import devboost
 from devboost_app import forwarding
 from http.server import HTTPServer
 cfg=devboost.load_config();devboost.save_config(cfg);sid=cfg['servers'][0]['id']
 stale=devboost.load_config();current=devboost.load_config();current['servers'][0]['name']='Changed name';devboost.save_config(current)
 stale['usage_snapshots']['probe']={'ok':True};devboost.save_config(stale)
 print('STALE_SERVER_EDIT:',devboost.load_config()['servers'][0]['name']!='Changed name')
 with patch.object(devboost,'kill_port_processes'),patch.object(devboost,'remove_launchagent'),patch.object(forwarding,'_start_session_forward'):
  devboost.add_forward(70000,remote_port=-1,label='Invalid',server_ref=sid)
 print('INVALID_PORT_PERSISTED:',[(r['local_port'],r['remote_port']) for r in devboost.load_config()['forward_configs']])
 # Exercise the real session starter, replacing only the external SSH command.
 with patch.object(devboost,'kill_port_processes'),patch.object(devboost,'remove_launchagent'),patch.object(forwarding.subprocess,'run',return_value=subprocess.CompletedProcess([],255)):
  result=devboost.add_forward(49174,label='Failed SSH',server_ref=sid)
 print('SSH_FAILURE_NOT_REPORTED:',result is None)
 class QuietServer(HTTPServer):
  def handle_error(self,*args):pass
 server=QuietServer(('127.0.0.1',0),devboost.DashboardHandler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
 try:
  conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
  conn.request('POST','/api/forward',body='[]',headers={'Content-Type':'application/json'})
  try:print('ARRAY_JSON_STATUS:',conn.getresponse().status)
  except http.client.RemoteDisconnected:print('ARRAY_JSON_CLOSES_CONNECTION: True')
  conn.close()
 finally:server.shutdown();server.server_close();thread.join()
```

Observed output:

```text
STALE_SERVER_EDIT: True
INVALID_PORT_PERSISTED: [(70000, -1)]
SSH_FAILURE_NOT_REPORTED: True
ARRAY_JSON_CLOSES_CONNECTION: True
```
