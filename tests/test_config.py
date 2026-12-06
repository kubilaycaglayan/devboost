import os
import json
import tempfile
import unittest
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import devboost


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_config_dir = devboost.CONFIG_DIR
        self.orig_config_file = devboost.CONFIG_FILE
        devboost.CONFIG_DIR = self.temp_dir.name
        devboost.CONFIG_FILE = os.path.join(self.temp_dir.name, "config.json")

    def tearDown(self):
        devboost.CONFIG_DIR = self.orig_config_dir
        devboost.CONFIG_FILE = self.orig_config_file
        self.temp_dir.cleanup()

    def test_load_default_config_when_missing(self):
        cfg = devboost.load_config()
        self.assertIn("labels", cfg)
        self.assertIn("rules", cfg)

    def test_save_and_load_config(self):
        data = {
            "labels": {"3030": "My Custom Grafana", "8080": "Custom App"},
            "rules": {"3030": {"always": True}}
        }
        devboost.save_config(data)

        loaded = devboost.load_config()
        self.assertEqual(loaded["labels"]["3030"], "My Custom Grafana")
        self.assertEqual(loaded["labels"]["8080"], "Custom App")
        self.assertTrue(loaded["rules"]["3030"]["always"])

    def test_stale_config_save_preserves_concurrent_forward_addition(self):
        initial = devboost.load_config()
        server_id = initial["servers"][0]["id"]
        devboost.save_config(initial)

        stale_snapshot = devboost.load_config()
        current = devboost.load_config()
        current["forward_configs"].append({
            "server_id": server_id,
            "local_port": 9156,
            "remote_port": 9156,
            "always": False,
            "running": True,
        })
        devboost.save_config(current)

        stale_snapshot["usage_snapshots"]["account"] = {"ok": True}
        devboost.save_config(stale_snapshot)

        saved = devboost.load_config()
        self.assertEqual(
            [(row["server_id"], row["local_port"]) for row in saved["forward_configs"]],
            [(server_id, 9156)],
        )

        stale_snapshot = devboost.load_config()
        current = devboost.load_config()
        current["forward_configs"].clear()
        devboost.save_config(current)
        stale_snapshot["usage_snapshots"]["account"] = {"ok": False}
        devboost.save_config(stale_snapshot)
        self.assertEqual(devboost.load_config()["forward_configs"], [])

    def test_background_save_preserves_added_forward_labels(self):
        initial = devboost.load_config()
        sid = initial["servers"][0]["id"]
        devboost.save_config(initial)
        stale = devboost.load_config()
        from devboost_app import forwarding
        with patch.object(devboost, "kill_port_processes"), \
                patch.object(devboost, "remove_launchagent"), \
                patch.object(forwarding, "_start_session_forward"):
            devboost.add_forward(49173, label="Live Preview", server_ref=sid)
        stale["usage_snapshots"]["account"] = {"ok": True}
        devboost.save_config(stale)
        saved = devboost.load_config()
        self.assertEqual(devboost.get_server_labels(saved, sid)["49173"], "Live Preview")
        self.assertEqual(saved["labels"]["49173"], "Live Preview")
        self.assertEqual(saved["forward_configs"][0]["local_port"], 49173)
        self.assertTrue(saved["usage_snapshots"]["account"]["ok"])

    def test_concurrent_labels_merge_by_server_and_port(self):
        initial = devboost.load_config()
        initial["server_labels"] = {"art-ts": {"3000": "UI", "8080": "API"}}
        devboost.save_config(initial)
        first = devboost.load_config()
        second = devboost.load_config()
        first["server_labels"]["art-ts"]["3000"] = "New UI"
        first["server_labels"]["other"] = {"9000": "Other"}
        devboost.save_config(first)
        second["server_labels"]["art-ts"]["8080"] = "New API"
        devboost.save_config(second)
        expected = {"art-ts": {"3000": "New UI", "8080": "New API"},
                    "other": {"9000": "Other"}}
        self.assertEqual(devboost.load_config()["server_labels"], expected)
        # Reusing a snapshot must advance its baseline after each save.
        first["server_labels"]["art-ts"]["3000"] = "Newest UI"
        devboost.save_config(first)
        expected["art-ts"]["3000"] = "Newest UI"
        self.assertEqual(devboost.load_config()["server_labels"], expected)

    def test_stale_save_does_not_resurrect_deleted_labels(self):
        initial = devboost.load_config()
        initial["server_labels"] = {"art-ts": {"3000": "UI", "8080": "API"},
                                    "other": {"9000": "Other"}}
        devboost.save_config(initial)
        stale = devboost.load_config()
        current = devboost.load_config()
        del current["server_labels"]["art-ts"]["3000"]
        del current["server_labels"]["other"]
        devboost.save_config(current)
        devboost.save_config(stale)
        self.assertEqual(devboost.load_config()["server_labels"],
                         {"art-ts": {"8080": "API"}})

    def test_config_backup_recovers_previous_labels_after_corruption(self):
        first = {"labels": {"3030": "Grafana"}, "docker_labels": [{"name": "Work", "match": "work"}]}
        second = {"labels": {"8080": "App"}, "docker_labels": [{"name": "Other", "match": "other"}]}
        devboost.save_config(first)
        devboost.save_config(second)
        with open(devboost.CONFIG_FILE, "w", encoding="utf-8") as stream:
            stream.write("{corrupt")
        recovered = devboost.load_config()
        self.assertEqual(recovered["labels"], {"3030": "Grafana"})
        self.assertEqual(recovered["docker_labels"][0]["name"], "Work")

    def test_default_labels_mapping(self):
        self.assertEqual(devboost.DEFAULT_LABELS.get(3030), "Grafana Dashboard")
        self.assertEqual(devboost.DEFAULT_LABELS.get(11434), "Ollama LLM API")
        self.assertEqual(devboost.DEFAULT_LABELS.get(9090), "Prometheus Metrics")

    def test_default_state_is_outside_the_source_checkout(self):
        self.assertEqual(
            devboost._default_app_dir(),
            os.path.join(os.path.expanduser("~"), "Library", "Application Support", "DevBoost"),
        )

    def test_load_invalid_json_returns_complete_defaults(self):
        os.makedirs(self.temp_dir.name, exist_ok=True)
        with open(devboost.CONFIG_FILE, "w", encoding="utf-8") as stream:
            stream.write("{not json")
        cfg = devboost.load_config()
        for key in ("labels", "rules", "docker_labels", "history", "servers", "syncs", "usage_accounts"):
            self.assertIn(key, cfg)

    def test_legacy_config_is_migrated_only_from_app_directory(self):
        legacy = os.path.join(self.temp_dir.name, "legacy.json")
        with open(legacy, "w", encoding="utf-8") as stream:
            json.dump({"labels": {"3030": "Old"}}, stream)
        with patch.object(devboost, "APP_DIR", self.temp_dir.name), \
                patch.object(devboost, "LEGACY_CONFIG_FILES", [legacy]):
            cfg = devboost.load_config()
        self.assertEqual(cfg["labels"]["3030"], "Old")
        self.assertTrue(os.path.exists(devboost.CONFIG_FILE))

    def test_legacy_config_is_not_migrated_across_directories(self):
        with tempfile.TemporaryDirectory() as other:
            legacy = os.path.join(other, "legacy.json")
            with open(legacy, "w", encoding="utf-8") as stream:
                json.dump({"labels": {"3030": "Old"}}, stream)
            with patch.object(devboost, "APP_DIR", other), \
                    patch.object(devboost, "LEGACY_CONFIG_FILES", [legacy]):
                cfg = devboost.load_config()
        self.assertNotEqual(cfg["labels"].get("3030"), "Old")


if __name__ == "__main__":
    unittest.main()


class TestConfigDiagnostics(unittest.TestCase):
    setUp = TestConfig.setUp
    tearDown = TestConfig.tearDown

    def journal(self):
        with open(devboost.CONFIG_FILE + ".diagnostics.jsonl", encoding="utf-8") as stream:
            return [json.loads(line) for line in stream]

    def test_journal_captures_removal_and_caller_without_credentials(self):
        cfg = devboost.load_config()
        cfg["secret_token"] = "do-not-log-this"
        cfg["forward_configs"] = [{"server_id": "test", "local_port": 8080,
                                   "remote_port": 80, "always": True}]
        devboost.save_config(cfg)
        cfg["forward_configs"].clear()
        devboost.save_config(cfg)
        records = self.journal()
        writes = [row for row in records if row["event"] == "config_write_begin"]
        self.assertEqual(writes[-1]["before"]["forwards"][0]["local_port"], 8080)
        self.assertEqual(writes[-1]["after"]["forwards"], [])
        self.assertTrue(any(frame["function"] == "test_journal_captures_removal_and_caller_without_credentials"
                            for frame in writes[-1]["stack"]))
        self.assertNotIn("do-not-log-this", json.dumps(records))
        self.assertTrue(any(row["event"] == "config_write_committed" for row in records))

    def test_read_failure_and_recovery_are_recorded(self):
        devboost.save_config({"labels": {}})
        devboost.save_config({"labels": {}})
        with open(devboost.CONFIG_FILE, "w") as stream:
            stream.write("{broken")
        devboost.load_config()
        records = self.journal()
        self.assertTrue(any(row["event"] == "config_read_failed" and row["source"] == "primary"
                            for row in records))
        self.assertTrue(any(row["event"] == "config_observed" and row["source"] == "backup"
                            for row in records))

    def test_rotation_and_diagnostic_failure_do_not_break_save(self):
        from devboost_app import config_diagnostics
        with patch.object(config_diagnostics, "MAX_BYTES", 1):
            devboost.save_config({"labels": {}})
            devboost.save_config({"labels": {}})
        self.assertTrue(os.path.exists(devboost.CONFIG_FILE + ".diagnostics.jsonl.1"))
        with patch.object(config_diagnostics.os.path, "getsize", side_effect=OSError("unavailable")):
            devboost.save_config({"labels": {"8080": "Still saved"}})
        self.assertEqual(devboost.load_config()["labels"]["8080"], "Still saved")

    def test_observation_detects_external_loss_without_poll_spam(self):
        cfg = devboost.load_config()
        cfg["forward_configs"] = [{"server_id": "test", "local_port": 8080}]
        devboost.save_config(cfg)
        devboost.load_config()
        count = len(self.journal())
        devboost.load_config()
        self.assertEqual(len(self.journal()), count)
        with open(devboost.CONFIG_FILE, encoding="utf-8") as stream:
            external = json.load(stream)
        external["forward_configs"] = []
        with open(devboost.CONFIG_FILE, "w", encoding="utf-8") as stream:
            json.dump(external, stream)
        devboost.load_config()
        observed = [row for row in self.journal() if row["event"] == "config_observed"][-1]
        self.assertEqual(observed["event"], "config_observed")
        self.assertEqual(observed["previous_state"]["forwards"][0]["local_port"], 8080)
        self.assertEqual(observed["state"]["forwards"], [])

    def test_independent_processes_are_identified_and_preserve_forwards(self):
        import subprocess
        program = '''
import devboost, sys
cfg = devboost.load_config()
cfg['forward_configs'].append({'server_id': 'test', 'local_port': int(sys.argv[1])})
devboost.save_config(cfg)
'''
        env = dict(os.environ, DEVBOOST_APP_DIR=self.temp_dir.name)
        children = [subprocess.Popen([sys.executable, "-c", program, str(port)], env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    for port in (48101, 48102, 48103)]
        for child in children:
            out, err = child.communicate(timeout=15)
            self.assertEqual(child.returncode, 0, err.decode())
        records = self.journal()
        commits = [row for row in records if row['event'] == 'config_write_committed']
        self.assertEqual({row['pid'] for row in commits}, {child.pid for child in children})
        self.assertEqual(len({row['process'] for row in commits}), 3)
        self.assertTrue(all(row['code_revision'] and row['persistence_revision'] for row in commits))
        self.assertEqual({row['local_port'] for row in devboost.load_config()['forward_configs']},
                         {48101, 48102, 48103})

    def test_launcher_copy_diagnostics_without_launching_app(self):
        import subprocess
        from pathlib import Path
        root = Path(devboost.__file__).parent
        launcher = (root / "run-app.sh").read_text()
        function = launcher.split("journal_config_copy() {", 1)[1].split("\ncopy_state_if_missing()", 1)[0]
        source = os.path.join(self.temp_dir.name, "legacy.json")
        with open(source, "w") as stream:
            json.dump({"forward_configs": [{"server_id": "legacy", "local_port": 8123}]}, stream)
        env = dict(os.environ, SOURCE_DIR=str(root), COPY_SOURCE=source,
                   COPY_TARGET=devboost.CONFIG_FILE)
        script = 'journal_config_copy() {' + function + '\njournal_config_copy "$COPY_SOURCE" "$COPY_TARGET" begin\n'
        subprocess.run(["bash", "-c", script], env=env, check=True, capture_output=True)
        record = self.journal()[-1]
        self.assertEqual(record["event"], "launcher_config_copy_begin")
        self.assertEqual(record["state"]["forwards"][0]["local_port"], 8123)


    def test_forward_command_failure_has_request_and_operation_context(self):
        from devboost_app import config_diagnostics, forwarding
        from types import SimpleNamespace
        from unittest.mock import Mock
        delegate = Mock()
        delegate.run.return_value = SimpleNamespace(returncode=255)
        with config_diagnostics.span(devboost, "api_request", route="/api/forward"):
            with config_diagnostics.span(devboost, "forward_operation", action="add_forward"):
                commands = config_diagnostics.ForwardCommands(devboost, delegate)
                result = commands.run(["/usr/bin/ssh", "secret-destination"], check=False)
        self.assertEqual(result.returncode, 255)
        end = next(row for row in self.journal() if row["event"] == "forward_command_end")
        self.assertEqual(end["returncode"], 255)
        self.assertTrue(end["context"]["api_request"])
        self.assertTrue(end["context"]["forward_operation"])
        self.assertNotIn("secret-destination", json.dumps(self.journal()))
        delegate.run.side_effect = OSError("secret exception")
        with self.assertRaises(OSError):
            commands.run(["launchctl", "load", "secret-path"])
        self.assertEqual(self.journal()[-1]["event"], "forward_command_failed")
        self.assertNotIn("secret exception", json.dumps(self.journal()))

    def test_status_evidence_distinguishes_disconnected_from_lost_config(self):
        cfg = devboost.load_config()
        sid = cfg["servers"][0]["id"]
        cfg["connected_server_ids"] = []
        cfg["forward_configs"] = [{"server_id": sid, "local_port": 8123, "remote_port": 8123}]
        devboost.save_config(cfg)
        with patch.object(devboost, "get_port_history", return_value=[]):
            devboost.get_all_forwards_status(sid)
            count = len(self.journal())
            devboost.get_all_forwards_status(sid)
        self.assertEqual(len(self.journal()), count)
        evidence = [row for row in self.journal() if row["event"] == "forward_status_changed"][-1]
        self.assertFalse(evidence["runtime_active"])
        self.assertEqual(evidence["configured"][0]["local_port"], 8123)
        self.assertEqual(evidence["visible"][0]["local_port"], 8123)
        self.assertEqual(evidence["processes"], [])
