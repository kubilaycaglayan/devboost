import json
import os
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import devboost
from devboost_app import usage_service


class TestUsageAdapters(unittest.TestCase):
    def setUp(self):
        self.runtime = types.SimpleNamespace(USAGE_TIMEOUT=4)

    @patch("devboost_app.usage_service.subprocess.run")
    def test_command_reads_json_and_maps_environment(self, run):
        run.return_value = types.SimpleNamespace(returncode=0, stdout='{"balance": 2}', stderr="")
        with patch.dict(os.environ, {"SOURCE_KEY": "secret"}, clear=False):
            result = usage_service.read_usage_command(self.runtime, {
                "usage_command": "tool --json", "env": {"TARGET_KEY": "SOURCE_KEY"},
            })
        self.assertEqual(result["balance"], 2)
        self.assertEqual(run.call_args.kwargs["env"]["TARGET_KEY"], "secret")
        self.assertEqual(run.call_args.kwargs["timeout"], 4)

    @patch("devboost_app.usage_service.run_ssh_command")
    def test_command_runs_on_selected_server(self, ssh):
        ssh.return_value = types.SimpleNamespace(returncode=0, stdout='{"balance": 2}', stderr="")
        result = usage_service.read_usage_command(self.runtime, {
            "provider": "custom", "usage_command": ["tool", "--json"]
        }, server={"ssh_host": "box"})
        self.assertEqual(result["balance"], 2)
        self.assertEqual(ssh.call_args.args[0], "box")
        self.assertIn("tool --json", ssh.call_args.args[1])

    @patch("devboost_app.usage_service.run_ssh_command")
    def test_remote_opencode_command_includes_noninteractive_install_paths(self, ssh):
        ssh.return_value = types.SimpleNamespace(returncode=0, stdout='{"usage": {}}', stderr="")
        usage_service.read_usage_command(self.runtime, {
            "provider": "opencode", "usage_command": ["opencode", "stats"]
        }, server={"ssh_host": "box"})
        remote_command = ssh.call_args.args[1]
        self.assertIn(".opencode/bin", remote_command)
        self.assertIn(".local/bin", remote_command)
        self.assertIn("sh -lc", remote_command)

    @patch("devboost_app.usage_service.run_ssh_command")
    def test_agy_usage_runs_native_command_with_local_bin_on_selected_server(self, ssh):
        ssh.return_value = types.SimpleNamespace(returncode=0, stdout=json.dumps({
            "command": {"name": "usage", "data": {"groups": [{"name": "Gemini", "buckets": [{
                "name": "Weekly Limit Remaining", "remaining_fraction": .72,
                "reset_time": "2030-01-01T00:00:00Z"}]}]}}}), stderr="")
        result = usage_service.read_agy_usage(self.runtime, {"provider": "agy"}, {"ssh_host": "box"})
        self.assertEqual(result["quotas"][0]["remaining"], 72)
        self.assertEqual(result["quotas"][0]["reset_at"], "2030-01-01T00:00:00Z")
        self.assertEqual(ssh.call_args.args[0], "box")
        self.assertIn("$HOME/.local/bin", ssh.call_args.args[1])

    GROK_PAYLOAD = {"status": "ok", "plan": "Premium", "period": "weekly",
                    "usedPercent": 9.382448537378115, "resetsAt": "2026-12-31T09:58:14Z",
                    "payAsYouGo": {"mode": "unlimited", "usedCents": 0}, "partialFailure": None}

    def test_grok_usage_is_a_weekly_group_and_separate_payg_balance(self):
        result = usage_service.normalize_grok_usage(self.GROK_PAYLOAD)
        self.assertEqual(result["source"], "Grok live usage")
        self.assertEqual(result["plan_type"], "Premium")
        quota = result["quotas"][0]
        self.assertEqual(quota["name"], "Weekly · Current week")
        self.assertAlmostEqual(quota["remaining"], 90.617551462621885)
        self.assertEqual((quota["limit"], quota["unit"], quota["window_minutes"]), (100, "%", 10080))
        self.assertEqual(quota["reset_at"], "2026-12-31T09:58:14Z")
        self.assertEqual(result["balances"], [{"name": "PAYG", "currency": "USD", "spent": 0.0, "mode": "unlimited"}])
        self.assertNotIn("message", result)

    def test_grok_payg_limit_reports_remaining_and_partial_failure(self):
        payload = dict(self.GROK_PAYLOAD, partialFailure={"payAsYouGo": "x"},
                       payAsYouGo={"mode": "capped", "usedCents": 1250, "limitCents": 5000})
        result = usage_service.normalize_grok_usage(payload)
        self.assertEqual(result["balances"][0], {"name": "PAYG", "currency": "USD", "spent": 12.5,
                                                 "mode": "capped", "limit": 50.0, "remaining": 37.5})
        self.assertIn("partial failure", result["message"])

    def test_grok_usage_rejects_missing_or_failed_limits(self):
        for payload in ({"status": "error"}, {"status": "ok"}, {"usedPercent": 140}, []):
            with self.assertRaises(ValueError):
                usage_service.normalize_grok_usage(payload)

    @patch("devboost_app.usage_service.run_ssh_command")
    def test_grok_usage_runs_on_selected_server_with_install_paths(self, ssh):
        ssh.return_value = types.SimpleNamespace(returncode=0, stdout=json.dumps(self.GROK_PAYLOAD), stderr="")
        result = usage_service.read_grok_usage(self.runtime, {"provider": "grok"}, {"ssh_host": "art-ts"})
        self.assertEqual(result["quotas"][0]["unit"], "%")
        self.assertEqual(ssh.call_args.args[0], "art-ts")
        remote_command = ssh.call_args.args[1]
        for text in ("sh -lc", "$HOME/.local/bin", "$HOME/.grok/bin", "grok usage --json"):
            self.assertIn(text, remote_command)
        self.assertEqual(ssh.call_args.kwargs["timeout"], 4)

    @patch("devboost_app.usage_service.run_ssh_command")
    def test_grok_usage_reports_missing_cli_without_remote_output(self, ssh):
        ssh.return_value = types.SimpleNamespace(returncode=127, stdout="", stderr="sh: secret-path: not found")
        with self.assertRaisesRegex(ValueError, "Grok CLI not found on this host"):
            usage_service.read_grok_usage(self.runtime, {"provider": "grok"}, {"ssh_host": "box"})
        ssh.return_value = types.SimpleNamespace(returncode=1, stdout="", stderr="token=abc")
        with self.assertRaises(ValueError) as caught:
            usage_service.read_grok_usage(self.runtime, {"provider": "grok"}, {"ssh_host": "box"})
        self.assertNotIn("token", str(caught.exception))

    @patch("devboost_app.usage_service.subprocess.run")
    @patch("devboost_app.usage_service._grok_local_executable", return_value="/Users/me/.local/bin/grok")
    def test_grok_usage_runs_locally(self, _exe, run):
        run.return_value = types.SimpleNamespace(returncode=0, stdout=json.dumps(self.GROK_PAYLOAD), stderr="")
        result = usage_service.read_grok_usage(self.runtime, {"provider": "grok"})
        self.assertEqual(run.call_args.args[0], ["/Users/me/.local/bin/grok", "usage", "--json"])
        self.assertEqual(result["balances"][0]["name"], "PAYG")

    @patch("devboost_app.usage_service._grok_local_executable", return_value=None)
    def test_grok_usage_reports_missing_local_cli(self, _exe):
        with self.assertRaisesRegex(ValueError, "Grok CLI not found"):
            usage_service.read_grok_usage(self.runtime, {"provider": "grok"})

    @patch("devboost_app.usage_service.subprocess.run")
    @patch("devboost_app.usage_service.shutil.which", return_value="/usr/local/bin/agy")
    def test_agy_usage_uses_slash_command_and_normalizes_groups(self, _which, run):
        payload = {"command": {"name": "usage", "data": {"groups": [{
            "name": "Third party", "buckets": [{"id": "weekly", "remaining_fraction": .25}]
        }]}}}
        run.return_value = types.SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        result = usage_service.read_agy_usage(self.runtime, {"provider": "agy"})
        self.assertEqual(result["quotas"][0]["name"], "Third party · weekly")
        self.assertEqual(result["quotas"][0]["remaining"], 25)
        self.assertIn("/usage", run.call_args_list[0].args[0])

    @patch("devboost_app.usage_service.subprocess.run")
    @patch("devboost_app.usage_service.shutil.which", return_value="/usr/local/bin/agy")
    def test_agy_credits_are_a_separate_balance(self, _which, run):
        usage = {"command": {"name": "usage", "data": {"groups": [{
            "name": "Gemini Models", "buckets": [{"name": "Weekly", "remaining_fraction": .6}]
        }]}}}
        credits = {"command": {"name": "credits", "data": {"remaining_credits": 500}}}
        run.side_effect = [types.SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr="")
                           for value in (usage, credits)]
        result = usage_service.read_agy_usage(self.runtime, {"provider": "agy"})
        self.assertEqual(result["quotas"][0]["remaining"], 60)
        self.assertEqual(result["balances"], [{"name": "Credits", "remaining": 500.0, "currency": "credits"}])
        self.assertIn("/credits", run.call_args_list[1].args[0])

    @patch("devboost_app.usage_service.subprocess.run")
    @patch("devboost_app.usage_service.shutil.which", return_value="/usr/local/bin/agy")
    def test_agy_credit_failure_keeps_model_quotas(self, _which, run):
        usage = {"command": {"name": "usage", "data": {"groups": [{
            "name": "Gemini Models", "buckets": [{"name": "Weekly", "remaining_fraction": .6}]
        }]}}}
        run.side_effect = [types.SimpleNamespace(returncode=0, stdout=json.dumps(usage), stderr=""),
                           types.SimpleNamespace(returncode=1, stdout="", stderr="unavailable")]
        result = usage_service.read_agy_usage(self.runtime, {"provider": "agy"})
        self.assertEqual(result["quotas"][0]["remaining"], 60)
        self.assertEqual(result["balances"], [])

    @patch("devboost_app.usage_service.run_ssh_command")
    def test_remote_transcript_reads_records_from_selected_server(self, ssh):
        ssh.return_value = types.SimpleNamespace(
            returncode=0,
            stdout=("DEVBOOST_USAGE_FILE:/home/me/rollout.jsonl\n"
                    + json.dumps({"payload": {"thread_token_usage": {
                        "input_tokens": 10, "output_tokens": 4,
                        "cached_input_tokens": 2, "cache_write_input_tokens": 1},
                        "rate_limits": {"primary": {"used_percent": 20, "resets_at": 4102444800},
                                         "credits": {"balance": "3"}}}}) + "\n"),
            stderr="",
        )
        result = usage_service.read_remote_transcript_usage(self.runtime, {
            "provider": "codex", "local_path": "~/sessions"
        }, "box")
        self.assertEqual(result["quotas"][0]["remaining"], 80)
        self.assertEqual(result["balances"][0]["remaining"], 3)
        self.assertEqual(ssh.call_args.args[0], "box")
        self.assertIn('"$HOME"/sessions', ssh.call_args.args[1])

    @patch("devboost_app.usage_service.subprocess.run")
    def test_command_rejects_bad_exit_invalid_length_and_non_json(self, run):
        run.return_value = types.SimpleNamespace(returncode=2, stdout="", stderr="bad command")
        with self.assertRaisesRegex(RuntimeError, "bad command"):
            usage_service.read_usage_command(self.runtime, {"usage_command": ["tool"]})
        with self.assertRaisesRegex(ValueError, "invalid"):
            usage_service.read_usage_command(self.runtime, {"usage_command": ["x"] * 33})
        run.return_value = types.SimpleNamespace(returncode=0, stdout="plain text", stderr="")
        with self.assertRaisesRegex(ValueError, "must print JSON"):
            usage_service.read_usage_command(self.runtime, {"usage_command": ["tool"]})

    @patch("devboost_app.usage_service.parse_opencode_stats", return_value={"quotas": []})
    @patch("devboost_app.usage_service.subprocess.run")
    def test_opencode_command_accepts_table_output(self, run, parse):
        run.return_value = types.SimpleNamespace(returncode=0, stdout="table", stderr="")
        self.assertEqual(usage_service.read_usage_command(self.runtime, {
            "provider": "opencode", "usage_command": ["opencode", "stats"]
        }), {"quotas": []})
        parse.assert_called_once_with("table")

    def test_local_transcript_sums_supported_usage_and_ignores_bad_lines(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "rollout.jsonl")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write("not json\n")
                stream.write(json.dumps({"payload": {"thread_token_usage": {
                    "input_tokens": 10, "output_tokens": 4, "cached_input_tokens": 2,
                    "cache_write_input_tokens": 1}, "rate_limits": {
                        "primary": {"used_percent": 20, "resets_at": 4102444800, "window_minutes": 300},
                        "credits": {"balance": "3"}, "plan_type": "plus"}}}) + "\n")
            result = usage_service.read_local_transcript_usage(devboost, {
                "provider": "codex", "local_path": root,
            })
        self.assertEqual(result["quotas"][0]["name"], "Primary (5-hour window)")
        self.assertEqual(result["quotas"][0]["remaining"], 80)
        self.assertEqual(result["balances"][0]["remaining"], 3)
        self.assertEqual(result["plan_type"], "plus")

    @patch("devboost_app.usage_service.urllib.request.urlopen")
    def test_http_auth_headers_and_localhost_policy(self, urlopen):
        class Response:
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return b'{"balance": 1}'
        urlopen.return_value = Response()
        with patch.dict(os.environ, {"KEY": "secret"}, clear=False):
            usage_service.read_usage_http(self.runtime, {
                "provider": "custom", "balance_url": "http://localhost:9999/usage",
                "token_env": "KEY", "auth_header": "X-Token",
            })
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("X-token"), "Bearer secret")
        with self.assertRaises(ValueError):
            usage_service.read_usage_http(self.runtime, {"balance_url": "http://remote/usage"})

    @patch("devboost_app.usage_service.read_usage_http", return_value={"data": []})
    def test_provider_api_rejects_unknown_provider_and_clamps_days(self, read_http):
        with self.assertRaises(ValueError):
            usage_service.read_provider_api(self.runtime, {"provider": "custom"})
        with patch("devboost_app.usage_service.time.time", return_value=100000):
            usage_service.read_provider_api(self.runtime, {"provider": "codex", "api_days": 999})
        request_account = read_http.call_args.args[1]
        self.assertIn("balance_url", request_account)
        self.assertIn("start_time=", request_account["balance_url"])


if __name__ == "__main__":
    unittest.main()
