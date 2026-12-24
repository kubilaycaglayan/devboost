import copy
import json
import os
import tempfile
import types
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import devboost
from devboost_app import usage_service


MISTRAL_PAYLOAD = {
    "subscription": {"plan_name": "FREE", "vibe_payg_enabled": False},
    "budget": {
        "usage_percentage": 6.2628562,
        "included": True,
        "initial_budget": 10.0,
        "reset_at": "2027-01-11T00:00:00Z",
        "payg_enabled": False,
        "windows": [{
            "name": "month",
            "usage_percentage": 6.2628562,
            "resets_at": "2027-01-11T00:00:00Z",
        }],
    },
}


class TestMistralUsageAdapters(unittest.TestCase):
    def setUp(self):
        self.runtime = types.SimpleNamespace(USAGE_TIMEOUT=4)

    def test_normalize_mistral_usage_shows_left_not_used(self):
        result = usage_service.normalize_mistral_usage(MISTRAL_PAYLOAD)
        self.assertEqual(result["source"], "Mistral Vibe live usage")
        self.assertEqual(result["plan_type"], "FREE")
        self.assertFalse(result["payg_enabled"])
        quota = result["quotas"][0]
        self.assertEqual(quota["name"], "Month · Current month")
        self.assertEqual(quota["window"], "month")
        self.assertEqual((quota["limit"], quota["unit"]), (100, "%"))
        self.assertAlmostEqual(quota["used"], 6.2628562)
        self.assertAlmostEqual(quota["remaining"], 93.7371438)
        self.assertEqual(quota["reset_at"], "2027-01-11T00:00:00Z")

    def test_normalize_mistral_usage_accepts_raw_budget_and_multiple_windows(self):
        result = usage_service.normalize_mistral_usage({
            "plan_name": "PRO",
            "vibe_budget": {
                "usage_percentage": 10,
                "payg_enabled": True,
                "reset_at": "2027-02-01T00:00:00Z",
                "windows": [
                    {"name": "month", "usage_percentage": 10, "resets_at": "2027-02-01T00:00:00Z"},
                    {"name": "week", "usage_percentage": 25, "resets_at": "2027-01-25T00:00:00Z"},
                ],
            },
        })
        self.assertEqual(result["plan_type"], "PRO")
        self.assertTrue(result["payg_enabled"])
        self.assertEqual([q["remaining"] for q in result["quotas"]], [90, 75])
        self.assertEqual([q["window"] for q in result["quotas"]], ["month", "week"])

    def test_normalize_mistral_usage_rejects_missing_or_invalid_budget(self):
        for payload in ([], {}, {"budget": {}}, {"budget": {"windows": [{"name": "month", "usage_percentage": -1}]}}):
            with self.assertRaises(ValueError):
                usage_service.normalize_mistral_usage(payload)

    def test_local_mistral_read_uses_vibe_python_and_parses_envelope(self):
        executable = "/Users/me/.local/share/uv/tools/mistral-vibe/bin/python"
        with patch("devboost_app.usage_service._mistral_python", return_value=executable), \
                patch("devboost_app.usage_service.subprocess.run") as run:
            run.return_value = types.SimpleNamespace(
                returncode=0, stdout=json.dumps({"result": MISTRAL_PAYLOAD}), stderr="",
            )
            result = usage_service.read_mistral_usage(self.runtime, {"provider": "mistral"})
        self.assertAlmostEqual(result["quotas"][0]["remaining"], 93.7371438)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], [executable, "-c"])
        self.assertIn("HttpBillingGateway", argv[2])
        self.assertEqual(run.call_args.kwargs["timeout"], 4)

    def test_remote_mistral_read_uses_vibe_paths_and_selected_host(self):
        with patch("devboost_app.usage_service.run_ssh_command") as ssh:
            ssh.return_value = types.SimpleNamespace(
                returncode=0, stdout=json.dumps({"result": MISTRAL_PAYLOAD}), stderr="",
            )
            result = usage_service.read_mistral_usage(
                self.runtime, {"provider": "mistral"}, {"ssh_host": "art-ts"},
            )
        self.assertEqual(result["source"], "Mistral Vibe live usage")
        self.assertEqual(ssh.call_args.args[0], "art-ts")
        command = ssh.call_args.args[1]
        for text in ("sh -lc", "$HOME/.local/share/uv/tools/mistral-vibe/bin/python", "HttpBillingGateway"):
            self.assertIn(text, command)
        self.assertEqual(ssh.call_args.kwargs["timeout"], 4)

    def test_mistral_read_errors_do_not_leak_remote_output(self):
        executable = "/Users/me/.local/share/uv/tools/mistral-vibe/bin/python"
        with patch("devboost_app.usage_service._mistral_python", return_value=executable), \
                patch("devboost_app.usage_service.subprocess.run") as run:
            run.return_value = types.SimpleNamespace(returncode=1, stdout="", stderr="token=secret")
            with self.assertRaises(ValueError) as caught:
                usage_service.read_mistral_usage(self.runtime, {"provider": "mistral"})
            self.assertNotIn("secret", str(caught.exception))
            run.return_value = types.SimpleNamespace(
                returncode=0, stdout=json.dumps({"error": "token=secret"}), stderr="",
            )
            with self.assertRaises(ValueError) as caught:
                usage_service.read_mistral_usage(self.runtime, {"provider": "mistral"})
            self.assertNotIn("secret", str(caught.exception))

    def test_mistral_missing_local_vibe_is_actionable(self):
        with patch("devboost_app.usage_service._mistral_python", return_value=None):
            with self.assertRaisesRegex(ValueError, "Mistral Vibe is not installed"):
                usage_service.read_mistral_usage(self.runtime, {"provider": "mistral"})


class TestMistralUsageAccounts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file, self.old_dir = devboost.CONFIG_FILE, devboost.CONFIG_DIR
        devboost.CONFIG_DIR = self.tmp.name
        devboost.CONFIG_FILE = os.path.join(self.tmp.name, "config.json")

    def tearDown(self):
        devboost.CONFIG_FILE, devboost.CONFIG_DIR = self.old_file, self.old_dir
        self.tmp.cleanup()

    def test_mistral_account_refreshes_and_keeps_last_values_as_stale(self):
        account = devboost.save_usage_account({"provider": "mistral", "name": "work"})
        self.assertEqual(account["id"], "mistral-work")
        self.assertTrue(account["has_command"])
        live = usage_service.normalize_mistral_usage(MISTRAL_PAYLOAD)
        with patch.object(devboost, "_read_mistral_usage", return_value=copy.deepcopy(live)) as read:
            first = devboost.get_usage_status()["snapshots"][account["id"]]
            devboost.get_usage_status()
        self.assertEqual(read.call_count, 1)
        self.assertTrue(first["ok"])
        self.assertEqual(first["plan_type"], "FREE")
        self.assertAlmostEqual(first["quotas"][0]["remaining"], 93.7371438)
        with patch.object(devboost, "_read_mistral_usage", side_effect=ValueError("offline")):
            second = devboost.get_usage_status(refresh=True)["snapshots"][account["id"]]
        self.assertTrue(second["stale"])
        self.assertEqual(second["quotas"], first["quotas"])
        self.assertEqual(second["payg_enabled"], False)
        self.assertEqual(second["last_valid_query_at"], first["last_valid_query_at"])
        self.assertIn("Showing last successful Mistral values", second["message"])

    def test_mistral_refresh_passes_selected_server(self):
        account = devboost.save_usage_account({"provider": "mistral", "name": "remote"})
        server = {"id": "srv", "ssh_host": "art-ts"}
        live = usage_service.normalize_mistral_usage(MISTRAL_PAYLOAD)
        with patch.object(devboost, "_read_mistral_usage", return_value=copy.deepcopy(live)) as read, \
                patch.object(devboost.usage_accounts.server_work, "connected") as connected, \
                patch.object(devboost.usage_accounts.server_work, "check_current"):
            connected.return_value.__enter__.return_value = None
            connected.return_value.__exit__.return_value = False
            result = devboost.refresh_usage_account(
                devboost.load_config()["usage_accounts"][0], server=server,
            )
        self.assertTrue(result["ok"])
        self.assertEqual(read.call_args.kwargs["server"], server)
        self.assertEqual(account["provider"], "mistral")


class TestMistralPresentation(unittest.TestCase):
    def test_provider_selector_source_and_menu_label_are_wired(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(root, "dashboard", "index.html"), encoding="utf-8") as stream:
            html = stream.read()
        with open(os.path.join(root, "dashboard", "app.js"), encoding="utf-8") as stream:
            app_js = stream.read()
        with open(os.path.join(root, "macos", "DevBoost.swift"), encoding="utf-8") as stream:
            swift = stream.read()
        self.assertIn('<option value="mistral">Mistral</option>', html)
        self.assertIn('["codex", "agy", "claude", "grok", "mistral", "opencode"]', app_js)
        self.assertIn('a.provider === "mistral"', app_js)
        self.assertIn('case "mistral": return "Mst"', swift)


if __name__ == "__main__":
    unittest.main()
