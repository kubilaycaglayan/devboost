import os
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import devboost
from devboost_app.forwarding import _session_forward_args


class TestServerLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_file, self.old_dir = devboost.CONFIG_FILE, devboost.CONFIG_DIR
        devboost.CONFIG_DIR = self.temp.name
        devboost.CONFIG_FILE = os.path.join(self.temp.name, "config.json")

    def tearDown(self):
        devboost.CONFIG_FILE, devboost.CONFIG_DIR = self.old_file, self.old_dir
        self.temp.cleanup()

    def test_add_update_pin_reorder_and_duplicate_server(self):
        first = devboost.load_config()["servers"][0]
        second = devboost.add_server("staging.example", "Staging", "10.0.0.2")
        self.assertEqual(second["name"], "Staging")
        with self.assertRaises(ValueError):
            devboost.add_server("staging.example")
        updated = devboost.update_server_entry(second["id"], name="", ip=" 10.0.0.3 ")
        self.assertEqual(updated["name"], "staging.example")
        self.assertEqual(updated["ip"], "10.0.0.3")
        devboost.set_server_pinned(second["id"], True)
        self.assertEqual(devboost.get_servers()[0]["id"], second["id"])
        ordered = devboost.reorder_servers([first["id"], second["id"]])
        self.assertEqual([s["id"] for s in ordered], [second["id"], first["id"]])

    def test_migration_deduplicates_ids_and_moves_legacy_metadata(self):
        cfg = {
            "servers": [{"id": "same", "ssh_host": "one"}, {"id": "same", "ssh_host": "two"}],
            "labels": {"3000": "App"}, "history": [{"local_port": 3000}],
        }
        migrated, changed = devboost.ensure_servers_migrated(cfg)
        self.assertTrue(changed)
        self.assertEqual([s["id"] for s in migrated["servers"]], ["same", "same-2"])
        self.assertEqual(migrated["server_labels"]["same"]["3000"], "App")
        self.assertEqual(migrated["history"][0]["server_id"], "same")

    def test_legacy_label_owner_does_not_change_when_server_is_removed(self):
        cfg = {
            "servers": [{"id": "old", "ssh_host": "one"}, {"id": "new", "ssh_host": "two"}],
            "labels": {"3000": "Old app"}, "server_labels": {},
        }
        migrated, _ = devboost.ensure_servers_migrated(cfg)
        self.assertEqual(migrated["legacy_labels_server_id"], "old")
        self.assertEqual(migrated["server_labels"]["old"]["3000"], "Old app")
        migrated["servers"] = [migrated["servers"][1]]
        again, _ = devboost.ensure_servers_migrated(migrated)
        self.assertEqual(again["legacy_labels_server_id"], "old")
        self.assertNotIn("3000", again["server_labels"].get("new", {}))

    def test_removing_legacy_owner_does_not_reassign_flat_labels(self):
        first = devboost.load_config()["servers"][0]
        second = devboost.add_server("staging")
        cfg = devboost.load_config()
        cfg["labels"] = {"3000": "Old app"}
        cfg["server_labels"][first["id"]] = {"3000": "Old app"}
        cfg["legacy_labels_server_id"] = first["id"]
        devboost.save_config(cfg)
        with patch.object(devboost, "remove_launchagents_for_server"), \
                patch.object(devboost, "kill_server_processes"), \
                patch.object(devboost, "remove_sync_agent"):
            self.assertTrue(devboost.remove_server_entry(first["id"]))
        saved = devboost.load_config()
        self.assertEqual(saved["legacy_labels_server_id"], "")
        self.assertEqual(saved["labels"], {})
        self.assertNotIn("3000", devboost.get_server_labels(saved, second["id"]))

    def test_labels_keep_legacy_bootstrap_copy_in_sync(self):
        cfg = devboost.load_config()
        sid = cfg["servers"][0]["id"]
        devboost.set_server_label(cfg, sid, 3030, "Dashboard")
        self.assertEqual(cfg["server_labels"][sid]["3030"], "Dashboard")
        self.assertEqual(cfg["labels"]["3030"], "Dashboard")
        devboost.remove_server_label(cfg, sid, 3030)
        self.assertNotIn("3030", cfg["server_labels"][sid])
        self.assertNotIn("3030", cfg["labels"])

    def test_update_forward_label_persists_without_restarting_tunnel(self):
        cfg = devboost.load_config()
        sid = cfg["servers"][0]["id"]
        cfg["forward_configs"] = [{"server_id": sid, "local_port": 3030, "remote_port": 3030}]
        devboost.save_config(cfg)
        devboost.update_forward_label(3030, "Grafana", server_ref=sid)
        saved = devboost.load_config()
        self.assertEqual(saved["server_labels"][sid]["3030"], "Grafana")
        self.assertEqual(saved["labels"]["3030"], "Grafana")

    def test_remove_server_cleans_related_state_and_agents(self):
        first = devboost.load_config()["servers"][0]
        second = devboost.add_server("staging")
        cfg = devboost.load_config()
        cfg["server_labels"][second["id"]] = {"3000": "x"}
        cfg["history"] = [{"server_id": second["id"]}, {"server_id": first["id"]}]
        cfg["folder_history"] = [{"server_id": second["id"]}]
        cfg["syncs"] = [{"id": "sync-1", "server_id": second["id"]}, {"id": "sync-2", "server_id": first["id"]}]
        devboost.save_config(cfg)
        with patch.object(devboost, "remove_launchagents_for_server"), \
                patch.object(devboost, "kill_server_processes"), \
                patch.object(devboost, "remove_sync_agent") as remove_agent:
            self.assertTrue(devboost.remove_server_entry(second["id"]))
        result = devboost.load_config()
        self.assertEqual(len(result["servers"]), 1)
        self.assertNotIn(second["id"], result["server_labels"])
        self.assertEqual(result["history"], [{"server_id": first["id"]}])
        self.assertEqual(len(result["syncs"]), 1)
        self.assertEqual(result["syncs"][0]["id"], "sync-2")
        self.assertEqual(result["syncs"][0]["server_id"], first["id"])
        remove_agent.assert_called_once_with("sync-1")

    def test_cannot_remove_last_server_or_unknown_server(self):
        with self.assertRaises(ValueError):
            devboost.remove_server_entry(devboost.load_config()["servers"][0]["id"])
        self.assertFalse(devboost.remove_server_entry("unknown"))

    def test_multiple_servers_can_be_connected_independently(self):
        first = devboost.load_config()["servers"][0]
        second = devboost.add_server("staging.example", "Staging")
        with patch.object(devboost, "restore_launchagents_for_server") as restore_forwards, \
                patch.object(devboost, "restore_sync_agents_for_server") as restore_syncs, \
                patch.object(devboost, "suspend_launchagents_for_server") as suspend_forwards, \
                patch.object(devboost, "suspend_sync_agents_for_server") as suspend_syncs, \
                patch.object(devboost, "kill_server_processes") as kill:
            devboost.set_server_connected(second["id"], True)
            self.assertEqual(restore_forwards.call_args.args[0]["id"], second["id"])
            restore_syncs.assert_called_once_with(second["id"])
            cfg = devboost.load_config()
            self.assertEqual(set(cfg["connected_server_ids"]), {first["id"], second["id"]})
            devboost.set_server_connected(first["id"], False)
            self.assertEqual(suspend_forwards.call_args.args[0]["id"], first["id"])
            self.assertEqual(kill.call_args.args[0]["id"], first["id"])
            suspend_syncs.assert_called_once_with(first["id"])
            cfg = devboost.load_config()
            self.assertEqual(cfg["connected_server_ids"], [second["id"]])
            self.assertTrue(devboost.is_server_connected(cfg, second["id"]))
            self.assertFalse(devboost.is_server_connected(cfg, first["id"]))

    def test_disconnect_reports_cleanup_failure_and_continues(self):
        server = devboost.load_config()["servers"][0]
        with patch.object(devboost, "suspend_launchagents_for_server",
                          side_effect=OSError("unload failed")), \
                patch.object(devboost, "kill_server_processes"), \
                patch.object(devboost, "suspend_sync_agents_for_server") as suspend_syncs:
            result = devboost.set_server_connected(server["id"], False)
        suspend_syncs.assert_called_once_with(server["id"])
        self.assertFalse(result["ok"])
        self.assertIn("unload failed", result["message"])
        self.assertFalse(devboost.is_server_connected(devboost.load_config(), server["id"]))

    def test_startup_suspends_disconnected_servers_before_restoring_connected(self):
        connected = devboost.load_config()["servers"][0]
        disconnected = devboost.add_server("staging")
        operations = []
        with patch.object(devboost, "suspend_launchagents_for_server",
                          side_effect=lambda server: operations.append(("suspend", server["id"]))), \
                patch.object(devboost, "kill_server_processes"), \
                patch.object(devboost, "suspend_sync_agents_for_server"), \
                patch.object(devboost, "restore_launchagents_for_server",
                             side_effect=lambda server: operations.append(("restore", server["id"]))), \
                patch.object(devboost, "restore_sync_agents_for_server"):
            self.assertEqual(devboost.enforce_server_runtime_state(), [connected["id"]])
        self.assertEqual(operations, [("suspend", disconnected["id"]),
                                      ("restore", connected["id"])])

    def test_stop_session_tunnels_requires_saved_rule_and_exact_command(self):
        cfg = devboost.load_config()
        server = cfg["servers"][0]
        cfg["forward_configs"] = [
            {"server_id": server["id"], "local_port": 3030, "remote_port": 3031,
             "always": False}
        ]
        devboost.save_config(cfg)
        owned = " ".join(_session_forward_args(server, 3030, 3031))
        unconfigured = " ".join(_session_forward_args(server, 4040, 4041))
        manual = f"ssh -N -L 3030:127.0.0.1:3031 {server['ssh_host']}"
        with patch("subprocess.run") as run, patch("os.kill") as kill:
            run.return_value.stdout = f"21 {owned}\n22 {unconfigured}\n23 {manual}\n"
            self.assertEqual(devboost.kill_server_processes(server), 1)
        kill.assert_called_once_with(21, 9)

    def test_background_save_keeps_newer_connection_state(self):
        cfg = devboost.load_config()
        first = cfg["servers"][0]["id"]
        second = devboost.add_server("staging")["id"]
        stale = devboost.load_config()
        latest = devboost.load_config()
        latest["connected_server_ids"] = [second]
        latest["active_server_id"] = latest["last_connected_server_id"] = second
        devboost.save_config(latest)

        stale["usage_snapshots"]["account"] = {"ok": True}
        devboost.save_config(stale)

        saved = devboost.load_config()
        self.assertEqual(saved["connected_server_ids"], [second])
        self.assertFalse(devboost.is_server_connected(saved, first))
        self.assertEqual(saved["active_server_id"], second)
        self.assertEqual(saved["last_connected_server_id"], second)
        self.assertEqual(saved["usage_snapshots"]["account"], {"ok": True})

    def test_repeated_forward_suspension_preserves_resume_intent(self):
        cfg = devboost.load_config()
        server = cfg["servers"][0]
        cfg["forward_configs"] = [
            {"server_id": server["id"], "local_port": port, "remote_port": port,
             "always": False, "running": running, "resume_on_connect": False}
            for port, running in [(3030, True), (3031, False)]
        ]
        devboost.save_config(cfg)
        with patch.object(devboost, "get_launchagents_for_server", return_value={}):
            devboost.suspend_launchagents_for_server(server)
            devboost.suspend_launchagents_for_server(server)
        rows = devboost.load_config()["forward_configs"]
        self.assertEqual([row["running"] for row in rows], [False, False])
        self.assertEqual([row["resume_on_connect"] for row in rows], [True, False])


if __name__ == "__main__":
    unittest.main()
