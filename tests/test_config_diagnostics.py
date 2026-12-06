"""Diagnostic reliability when discovery, locking, or process ownership changes."""
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devboost_app import config_diagnostics as diagnostics


class TestDiagnosticReliability(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.runtime = SimpleNamespace(CONFIG_FILE=os.path.join(self.directory.name, "config.json"),
                                       __file__=str(Path(diagnostics.__file__)))

    def records(self):
        with open(self.runtime.CONFIG_FILE + ".diagnostics.jsonl") as stream:
            return [json.loads(line) for line in stream]

    def test_failed_journal_falls_back_and_observation_retries(self):
        with patch.object(diagnostics, "_append_record", side_effect=OSError("full")), \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            diagnostics.observe(self.runtime, {"forward_configs": []}, "primary")
        fallback = [line for line in stderr.getvalue().splitlines() if line.startswith("DevBoostDiagnostic ")]
        self.assertEqual(json.loads(fallback[0].split(" ", 1)[1])["event"], "config_observed")
        diagnostics.observe(self.runtime, {"forward_configs": []}, "primary")
        self.assertEqual(self.records()[-1]["event"], "config_observed")

    def test_contended_journal_does_not_block_persistence_forever(self):
        lock_path = self.runtime.CONFIG_FILE + ".diagnostics.jsonl.lock"
        with open(lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with patch.object(diagnostics, "LOCK_TIMEOUT", 0), \
                    patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertFalse(diagnostics.event(self.runtime, "lock_contention_test"))
            self.assertIn("TimeoutError", stderr.getvalue())
            self.assertIn("lock_contention_test", stderr.getvalue())
        self.assertTrue(diagnostics.event(self.runtime, "lock_recovered"))

    def test_discovery_failure_recovery_and_scoped_launchers_are_visible(self):
        delegate = Mock()
        commands = diagnostics.ForwardCommands(self.runtime, delegate)
        for code in (1, 1, 0):
            delegate.run.return_value = SimpleNamespace(returncode=code)
            commands.run(["lsof", "-nP"])
        outcomes = [row for row in self.records() if row["event"] == "forward_discovery_outcome"]
        self.assertEqual([row["returncode"] for row in outcomes], [1, 0])
        delegate.run.side_effect = FileNotFoundError()
        with self.assertRaises(FileNotFoundError):
            commands.run(["ps", "-A"])
        self.assertEqual(self.records()[-1]["event"], "forward_discovery_failed")
        delegate.run.side_effect = None
        commands.run(["/scoped/bin/DevBoost-tunnel", "secret-destination"])
        self.assertEqual(self.records()[-1]["event"], "forward_command_end")
        self.assertNotIn("secret-destination", json.dumps(self.records()))

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_resets_identity_context_and_inherited_lock(self):
        program = '''
import os, signal, sys
from types import SimpleNamespace
from devboost_app import config_diagnostics as d
runtime = SimpleNamespace(CONFIG_FILE=sys.argv[1], __file__=d.__file__)
d.event(runtime, 'parent')
d._CONTEXT.value = {'parent_only': 'must-not-inherit'}
with d._LOCK:
    pid = os.fork()
    if pid == 0:
        signal.alarm(3)
        ok = d.event(runtime, 'child')
        os._exit(0 if ok else 1)
_, status = os.waitpid(pid, 0)
assert os.waitstatus_to_exitcode(status) == 0
'''
        subprocess.run([sys.executable, "-c", program, self.runtime.CONFIG_FILE],
                       check=True, timeout=10, capture_output=True)
        parent, child = self.records()
        self.assertNotEqual(parent["pid"], child["pid"])
        self.assertNotEqual(parent["process"], child["process"])
        self.assertEqual(child["ppid"], parent["pid"])
        self.assertEqual(child["context"], {})


    def test_label_only_port_loss_is_observed_without_label_text(self):
        cfg = {"labels": {"8080": "private-label"},
               "server_labels": {"test": {"8080": "private-label"}}}
        diagnostics.observe(self.runtime, cfg, "primary")
        cfg["labels"].clear()
        cfg["server_labels"]["test"].clear()
        diagnostics.observe(self.runtime, cfg, "primary")
        before, after = self.records()
        self.assertEqual(before["state"]["server_label_ports"], {"test": ["8080"]})
        self.assertEqual(after["state"]["server_label_ports"], {"test": []})
        self.assertEqual(after["previous_state"]["legacy_label_ports"], ["8080"])
        self.assertNotIn("private-label", json.dumps(self.records()))
