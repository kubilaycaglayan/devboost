import os
import plistlib
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import devboost
from devboost_app import launch_agents


class TestManager(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_launch_dir = devboost.LAUNCH_AGENTS_DIR
        self.orig_log_dir = devboost.LOG_DIR
        self.orig_config_dir, self.orig_config_file = devboost.CONFIG_DIR, devboost.CONFIG_FILE
        devboost.LAUNCH_AGENTS_DIR = self.temp_dir.name
        devboost.LOG_DIR = self.temp_dir.name
        devboost.CONFIG_DIR = self.temp_dir.name
        devboost.CONFIG_FILE = os.path.join(self.temp_dir.name, "config.json")

    def tearDown(self):
        devboost.LAUNCH_AGENTS_DIR = self.orig_launch_dir
        devboost.LOG_DIR = self.orig_log_dir
        devboost.CONFIG_DIR, devboost.CONFIG_FILE = self.orig_config_dir, self.orig_config_file
        self.temp_dir.cleanup()

    def test_plist_label_and_path(self):
        label = devboost.get_plist_label(3030)
        self.assertTrue(label.endswith("-3030"))
        path = devboost.get_plist_path(3030)
        self.assertTrue(path.endswith("-3030.plist"))
        self.assertTrue(path.startswith(self.temp_dir.name))

    @patch("subprocess.run")
    def test_reconcile_only_rewrites_changed_definition(self, run):
        path = os.path.join(self.temp_dir.name, "com.devboost.test.plist")
        desired = {"Label": "com.devboost.test", "ProgramArguments": ["/test"]}
        with open(path, "wb") as stream:
            plistlib.dump(desired, stream)
        inode = os.stat(path).st_ino

        for registered in (True, False):
            with self.subTest(registered=registered):
                run.reset_mock()
                run.side_effect = [
                    MagicMock(returncode=0 if registered else 113),
                    MagicMock(returncode=0),
                ]
                launch_agents.reconcile(path, desired)
                self.assertEqual(os.stat(path).st_ino, inode)
                self.assertEqual([call.args[0][1] for call in run.call_args_list],
                                 ["print"] if registered else ["print", "load"])

        run.reset_mock()
        run.side_effect = [MagicMock(returncode=0)] * 3
        desired["ProgramArguments"] = ["/updated"]
        launch_agents.reconcile(path, desired)
        self.assertEqual([call.args[0][1] for call in run.call_args_list],
                         ["print", "unload", "load"])
        with open(path, "rb") as stream:
            self.assertEqual(plistlib.load(stream), desired)

    @patch("subprocess.run")
    def test_reconcile_reports_registration_failure(self, run):
        path = os.path.join(self.temp_dir.name, "com.devboost.test.plist")
        run.side_effect = [
            MagicMock(returncode=113),
            MagicMock(returncode=5, stderr="Input/output error"),
        ]
        with self.assertRaisesRegex(OSError, "launchctl load failed"):
            launch_agents.reconcile(path, {"Label": "com.devboost.test"})

    @patch("subprocess.run")
    def test_create_launchagent_structure(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        plist_path = devboost.create_launchagent(8080, 8080)
        self.assertTrue(os.path.exists(plist_path))

        with open(plist_path, "rb") as f:
            data = plistlib.load(f)

        self.assertEqual(data["Label"], devboost.get_plist_label(8080))
        self.assertTrue(data["RunAtLoad"])
        self.assertTrue(data["KeepAlive"])
        self.assertEqual(data["ThrottleInterval"], 10)

        # Verify arguments (scoped DevBoost wrapper, not raw /usr/bin/ssh)
        args = data["ProgramArguments"]
        self.assertTrue(args[0].endswith("DevBoost-tunnel"))
        self.assertNotIn("/usr/bin/ssh", args)
        self.assertIn("-N", args)
        self.assertIn("-L", args)
        self.assertIn("127.0.0.1:8080:127.0.0.1:8080", args)
        self.assertIn("[::1]:8080:127.0.0.1:8080", args)
        self.assertIn(devboost.SSH_HOST, args)

    def test_get_launchagents_discovery(self):
        # Create 2 mock plists
        p1 = os.path.join(self.temp_dir.name, f"{devboost.AGENT_PREFIX}-3000.plist")
        p2 = os.path.join(self.temp_dir.name, f"{devboost.AGENT_PREFIX}-9000.plist")

        for port, path in [(3000, p1), (9000, p2)]:
            data = {
                "Label": devboost.get_plist_label(port),
                "ProgramArguments": ["ssh", "-N", "-L", f"{port}:127.0.0.1:{port}", "remote-host"]
            }
            with open(path, "wb") as f:
                plistlib.dump(data, f)

        agents = devboost.get_launchagents()
        self.assertIn(3000, agents)
        self.assertIn(9000, agents)
        self.assertEqual(agents[3000]["remote_port"], 3000)
        self.assertEqual(agents[9000]["remote_port"], 9000)

    @patch("subprocess.run")
    @patch("devboost.get_packaged_app_executable")
    def test_packaged_app_migrates_legacy_tunnel_agent(self, mock_packaged, mock_run):
        packaged = "/Applications/DevBoost.app/Contents/MacOS/DevBoost"
        mock_packaged.return_value = packaged
        mock_run.return_value = MagicMock(returncode=0)
        cfg = devboost.load_config()
        server = cfg["servers"][0]
        cfg["forward_configs"] = [{"server_id": server["id"], "local_port": 3000,
                                   "remote_port": 3000, "always": True}]
        devboost.save_config(cfg)
        plist_path = os.path.join(self.temp_dir.name, f"{devboost.AGENT_PREFIX}-3000.plist")
        with open(plist_path, "wb") as f:
            plistlib.dump({
                "Label": devboost.get_plist_label(3000),
                "ProgramArguments": ["/old/devboost/bin/DevBoost-tunnel", "-N", server["ssh_host"]],
                "StandardOutPath": "/old/logs/devboost-forward-server-3000.log",
                "StandardErrorPath": "/old/logs/devboost-forward-server-3000.err",
            }, f)

        self.assertEqual(devboost.restore_packaged_forward_agents(), 1)
        with open(plist_path, "rb") as f:
            data = plistlib.load(f)
        self.assertEqual(data["ProgramArguments"][:2], [packaged, "--tunnel"])
        self.assertEqual(data["StandardOutPath"],
                         os.path.join(self.temp_dir.name, "devboost-forward-server-3000.log"))
        self.assertEqual(data["StandardErrorPath"],
                         os.path.join(self.temp_dir.name, "devboost-forward-server-3000.err"))

    @patch("devboost_app.launch_agents.subprocess.run")
    @patch("devboost.get_packaged_app_executable",
           return_value="/Applications/DevBoost.app/Contents/MacOS/DevBoost")
    def test_disconnected_saved_agent_is_suspended_without_migration(self, _packaged, run):
        server = devboost.add_server("offline-box")
        cfg = devboost.load_config()
        cfg["forward_configs"] = [{"server_id": server["id"], "local_port": 3000,
                                   "remote_port": 3000, "always": True}]
        devboost.save_config(cfg)
        label = devboost.get_plist_label(3000, server["id"])
        path = devboost.get_plist_path(3000, server["id"])
        desired = {"Label": label, "ProgramArguments": ["/old/DevBoost-tunnel", "-N", "offline-box"]}
        with open(path, "wb") as stream:
            plistlib.dump(desired, stream)
        run.return_value = MagicMock(returncode=0)

        self.assertEqual(devboost.restore_packaged_forward_agents(), 0)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["print", "unload"])
        with open(path, "rb") as stream:
            self.assertEqual(plistlib.load(stream), desired)
        self.assertEqual(devboost.load_config()["forward_configs"], cfg["forward_configs"])

    @patch("devboost_app.launch_agents.subprocess.run")
    def test_reconcile_removes_only_owned_sync_jobs_without_saved_records(self, run):
        server = devboost.add_server("offline-box")
        cfg = devboost.load_config()
        cfg["syncs"] = [{"id": "saved", "server_id": server["id"], "always": True}]
        devboost.save_config(cfg)
        for sync_id, args in [("saved", ["DevBoost", "sync-run", "saved"]),
                              ("stale", ["DevBoost", "sync-run", "stale"]),
                              ("other", ["something-else"])]:
            with open(devboost.get_sync_plist_path(sync_id), "wb") as stream:
                plistlib.dump({"Label": devboost.get_sync_plist_label(sync_id),
                               "ProgramArguments": args}, stream)
        run.return_value = MagicMock(returncode=0)
        devboost.folder_sync.invoke("prune_stale_sync_agents", devboost)
        self.assertFalse(os.path.exists(devboost.get_sync_plist_path("stale")))
        self.assertTrue(os.path.exists(devboost.get_sync_plist_path("saved")))
        self.assertTrue(os.path.exists(devboost.get_sync_plist_path("other")))

    @patch("os.kill")
    @patch("devboost.get_ssh_forwards")
    def test_clean_orphaned_tunnels(self, mock_forwards, mock_kill):
        mock_forwards.return_value = [
            {"pid": 1001, "local_port": 8080, "is_listening": True},
            {"pid": 1002, "local_port": 8080, "is_listening": False},
            {"pid": 1003, "local_port": 43127, "is_listening": False},
        ]
        killed = devboost.clean_orphaned_tunnels()
        self.assertEqual(killed, 2)
        mock_kill.assert_any_call(1002, 9)
        mock_kill.assert_any_call(1003, 9)


if __name__ == "__main__":
    unittest.main()
