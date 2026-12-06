import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from docker_monitor import collect_docker_snapshot, parse_docker_output, collect_docker_logs, docker_container_action
import devboost
from docker_monitor import DockerMonitor


class TestDockerMonitor(unittest.TestCase):
    def test_apply_docker_labels_matches_case_insensitively(self):
        containers = [{"name": "api-dev-production"}]
        labels = [
            {"id": "dev", "name": "Dev", "match": "dev", "color": "#58a6ff", "enabled": True},
            {"id": "prod", "name": "Prod", "match": "production", "color": "#f85149", "enabled": True},
        ]
        self.assertEqual(
            [label["name"] for label in devboost.apply_docker_labels(containers, labels)[0]["labels"]],
            ["Dev", "Prod"],
        )

    @patch("docker_monitor.run_ssh_command")
    def test_collect_docker_logs_uses_container_name_and_timestamps(self, mock_ssh):
        mock_ssh.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="2026-01-01T00:00:00Z hello\n", stderr="")
        result = collect_docker_logs("myhost", "api-dev", tail=50)
        self.assertTrue(result["ok"])
        self.assertIn("hello", result["logs"])
        self.assertIn("docker logs --timestamps --tail 50 api-dev", mock_ssh.call_args.args[1])

    def test_parse_docker_output(self):
        stdout = (
            '{"ID":"abc123","Names":"web","Image":"nginx:latest","Size":"12.3MB (virtual 142MB)","Status":"Up 2 minutes"}\n'
            '__DEVBOOST_DOCKER_STATS__\n'
            '{"Container":"abc123","Name":"web","CPUPerc":"1.20%","MemUsage":"10MiB / 1GiB","MemPerc":"1.00%","NetIO":"1kB / 2kB"}\n'
            '__DEVBOOST_DOCKER_DF__\n'
            '{"Type":"Images","TotalCount":"2","Active":"1","Size":"142MB","Reclaimable":"20MB (14%)"}\n'
        )
        containers, stats, disk = parse_docker_output(stdout)
        self.assertEqual(containers[0]["Names"], "web")
        self.assertEqual(stats[0]["CPUPerc"], "1.20%")
        self.assertEqual(disk[0]["Size"], "142MB")

    @patch("docker_monitor.run_ssh_command")
    def test_collect_merges_container_and_stats(self, mock_ssh):
        mock_ssh.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=(
                '{"ID":"abc123","Names":"web","Image":"nginx:latest","Size":"12.3MB (virtual 142MB)","Status":"Up 2 minutes"}\n'
                '__DEVBOOST_DOCKER_STATS__\n'
                '{"Container":"abc123","Name":"web","CPUPerc":"1.20%","MemUsage":"10MiB / 1GiB","MemPerc":"1.00%","NetIO":"1kB / 2kB","BlockIO":"0B / 0B","PIDs":"4"}\n'
                '__DEVBOOST_DOCKER_DF__\n'
                '{"Type":"Images","TotalCount":"2","Active":"1","Size":"142MB","Reclaimable":"20MB (14%)"}\n'
            ),
            stderr="",
        )
        result = collect_docker_snapshot("myhost")
        self.assertTrue(result["ok"])
        self.assertTrue(result["available"])
        self.assertEqual(result["containers"][0]["name"], "web")
        self.assertEqual(result["containers"][0]["disk_size"], "12.3MB (virtual 142MB)")
        self.assertEqual(result["docker_disk"][0]["Type"], "Images")
        self.assertEqual(result["containers"][0]["stats"]["cpu_percent"], "1.20%")
        mock_ssh.assert_called_once()
        self.assertIn("docker ps -a --size", mock_ssh.call_args.args[1])

    @patch("docker_monitor.run_ssh_command")
    def test_collect_restart_policies(self, mock_ssh):
        for policy, enabled in [("always", True), ("unless-stopped", True),
                                ("no", False), ("on-failure", False), (None, None)]:
            with self.subTest(policy=policy):
                output = (
                    '{"ID":"abc123","Names":"web","State":"exited"}\n'
                    '__DEVBOOST_DOCKER_STATS__\n'
                    '__DEVBOOST_DOCKER_DF__\n'
                    '{"Type":"Images","Size":"142MB"}\n'
                    '__DEVBOOST_DOCKER_RESTART__\n'
                )
                if policy is not None:
                    output += json.dumps({"ID": "abc123" + "f" * 58,
                                          "Name": "/web", "Policy": policy})
                mock_ssh.return_value = subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=output, stderr="")
                result = collect_docker_snapshot("myhost")
                self.assertTrue(result["ok"])
                self.assertEqual(result["containers"][0]["restart_policy"], policy)
                self.assertIs(result["containers"][0]["auto_start"], enabled)
                self.assertEqual(result["docker_disk"], [{"Type": "Images", "Size": "142MB"}])
                self.assertIn("docker inspect --type container", mock_ssh.call_args.args[1])

    @patch("docker_monitor.run_ssh_command")
    def test_collect_includes_non_running_state_without_stats(self, mock_ssh):
        mock_ssh.return_value = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout=(
                '{"ID":"dead123","Names":"old-web","Image":"nginx:latest","Status":"Exited (0) 2 hours ago","State":"exited"}\n'
                '__DEVBOOST_DOCKER_STATS__\n'
            ), stderr="",
        )
        result = collect_docker_snapshot("myhost")
        self.assertEqual(result["containers"][0]["state"], "exited")
        self.assertEqual(result["containers"][0]["stats"]["cpu_percent"], "")

    @patch("docker_monitor.run_ssh_command")
    def test_docker_container_action_allows_lifecycle_operations(self, mock_ssh):
        mock_ssh.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="old-web\n", stderr="")
        result = docker_container_action("myhost", "restart", "old-web")
        self.assertTrue(result["ok"])
        self.assertIn("docker restart old-web", mock_ssh.call_args.args[1])

    @patch("docker_monitor.run_ssh_command")
    def test_docker_container_action_rejects_invalid_operation_and_container(self, mock_ssh):
        self.assertFalse(docker_container_action("myhost", "rm", "old-web")["ok"])
        self.assertFalse(docker_container_action("myhost", "start", "bad name")["ok"])
        mock_ssh.assert_not_called()

    @patch("docker_monitor.run_ssh_command")
    def test_collect_reports_missing_docker(self, mock_ssh):
        mock_ssh.return_value = subprocess.CompletedProcess(
            args=[], returncode=127, stdout="", stderr="Docker CLI is not installed on the server\n"
        )
        result = collect_docker_snapshot("myhost")
        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertIn("not installed", result["message"])

    @patch("docker_monitor.run_ssh_command", side_effect=subprocess.TimeoutExpired("ssh", 1))
    def test_collect_snapshot_reports_timeout(self, _ssh):
        result = collect_docker_snapshot("myhost")
        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertIn("timed out", result["message"])

    @patch("docker_monitor.run_ssh_command")
    def test_collect_logs_clamps_tail_and_reports_remote_failure(self, ssh):
        ssh.return_value = subprocess.CompletedProcess(args=[], returncode=1, stdout="partial", stderr="failure")
        result = collect_docker_logs("myhost", "web; echo unsafe", tail=9999)
        self.assertFalse(result["ok"])
        self.assertEqual(result["logs"], "partial")
        self.assertIn("--tail 2000", ssh.call_args.args[1])
        self.assertIn("web; echo unsafe", ssh.call_args.args[1])

    @patch("docker_monitor.collect_docker_snapshot", return_value={
        "ok": True, "available": True, "containers": [], "stats": [], "updated_at": 100,
    })
    @patch("docker_monitor.threading.Thread")
    def test_monitor_refresh_is_request_driven_and_does_not_start_duplicate_workers(self, thread, collect):
        monitor = DockerMonitor(interval=2)
        initial = monitor.get("one", "box")
        self.assertIsNone(initial["available"])
        second = monitor.get("one", "box")
        self.assertIsNone(second["available"])
        thread.assert_called_once()
        collect.assert_not_called()
        worker = thread.call_args.kwargs["target"]
        worker(*thread.call_args.kwargs["args"])
        collect.assert_called_once_with("box")
        self.assertTrue(monitor.get("one", "box")["available"])
        self.assertEqual(thread.call_count, 2)
        monitor.stop()
        self.assertEqual(monitor._entries, {})

    @patch("devboost_app.cli.server_work.run")
    @patch("devboost.load_config")
    def test_lazydocker_uses_interactive_ssh(self, mock_load_config, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        mock_load_config.return_value = {
            "servers": [{"id": "myhost", "ssh_host": "myhost", "name": "My host", "order": 0}],
            "connected_server_ids": ["myhost"],
            "labels": {}, "server_labels": {}, "syncs": [], "history": [],
        }
        with tempfile.TemporaryDirectory() as directory, patch.object(devboost, "CONFIG_DIR", directory):
            devboost.cli_lazydocker("myhost")
        args = mock_run.call_args.args[0]
        self.assertEqual(args[-2:], ["myhost", "lazydocker"])
        self.assertIn("-t", args)


if __name__ == "__main__":
    unittest.main()
