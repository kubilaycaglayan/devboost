import json
import os
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import devboost


class TestUsageMonitoring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file, self.old_dir = devboost.CONFIG_FILE, devboost.CONFIG_DIR
        devboost.CONFIG_DIR = self.tmp.name
        devboost.CONFIG_FILE = os.path.join(self.tmp.name, "config.json")

    def tearDown(self):
        devboost.CONFIG_FILE, devboost.CONFIG_DIR = self.old_file, self.old_dir
        self.tmp.cleanup()

    def test_multiple_accounts_and_secret_metadata_only(self):
        one = devboost.save_usage_account({"provider": "codex", "name": "work", "usage_command": ["python3", "-c", "import json; print(json.dumps({'quotas':[{'used':2,'limit':10}]}))"]})
        two = devboost.save_usage_account({"provider": "claude", "name": "personal", "balance_url": "https://example.test/balance", "token_env": "CLAUDE_KEY"})
        self.assertNotEqual(one["id"], two["id"])
        accounts = devboost.get_usage_accounts()
        self.assertEqual(len(accounts), 2)
        self.assertEqual(accounts[0]["usage_command"][0], "python3")
        self.assertEqual(accounts[1]["token_env"], "CLAUDE_KEY")

    def test_existing_account_can_be_updated_without_changing_id(self):
        account = devboost.save_usage_account({
            "provider": "custom", "name": "old", "balance_url": "https://example.test/old",
        })
        devboost.save_usage_account({
            "id": account["id"], "provider": "custom", "name": "new",
            "balance_url": "https://example.test/new", "token_env": "PROVIDER_KEY",
        })
        accounts = devboost.get_usage_accounts()
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0]["id"], account["id"])
        self.assertEqual(accounts[0]["name"], "new")
        self.assertEqual(accounts[0]["balance_url"], "https://example.test/new")
        self.assertEqual(accounts[0]["token_env"], "PROVIDER_KEY")

    def test_usage_accounts_can_be_reordered_and_edit_keeps_position(self):
        first = devboost.save_usage_account({"provider": "custom", "name": "first", "balance_url": "https://example.test/first"})
        second = devboost.save_usage_account({"provider": "custom", "name": "second", "balance_url": "https://example.test/second"})
        third = devboost.save_usage_account({"provider": "custom", "name": "third", "balance_url": "https://example.test/third"})
        self.assertEqual([a["id"] for a in devboost.reorder_usage_accounts([third["id"], first["id"], second["id"]])],
                         [third["id"], first["id"], second["id"]])
        devboost.save_usage_account({"id": first["id"], "provider": "custom", "name": "updated",
                                     "balance_url": "https://example.test/updated"})
        self.assertEqual([a["id"] for a in devboost.get_usage_accounts()],
                         [third["id"], first["id"], second["id"]])

    def test_edit_with_unknown_id_cannot_create_an_account(self):
        original = devboost.save_usage_account({
            "provider": "custom", "name": "original", "balance_url": "https://example.test/original",
        })
        with self.assertRaisesRegex(ValueError, "usage account not found"):
            devboost.save_usage_account({
                "id": "stale-id", "provider": "custom", "name": "accidental-new-row",
                "balance_url": "https://example.test/new",
            })
        accounts = devboost.get_usage_accounts()
        self.assertEqual([account["id"] for account in accounts], [original["id"]])

    def test_command_snapshot_is_normalized_and_persisted(self):
        account = devboost.save_usage_account({"provider": "opencode", "name": "local", "usage_command": ["python3", "-c", "import json; print(json.dumps({'usage': {'daily': {'used': 3, 'limit': 7}}, 'balance': 4.5}))"]})
        status = devboost.get_usage_status(refresh=True)
        snapshot = status["snapshots"][account["id"]]
        self.assertTrue(snapshot["ok"])
        self.assertEqual(snapshot["quotas"][0]["remaining"], 4)
        self.assertEqual(snapshot["balances"][0]["remaining"], 4.5)
        self.assertEqual(snapshot["last_valid_query_at"], snapshot["updated_at"])

    def test_failed_refresh_keeps_last_valid_query_time(self):
        account = devboost.save_usage_account({
            "provider": "custom", "name": "test",
            "usage_command": ["python3", "-c", "print('{}')"],
        })
        first = devboost.get_usage_status(refresh=True)["snapshots"][account["id"]]
        with patch.object(devboost, "_read_usage_command", side_effect=ValueError("temporary failure")):
            second = devboost.get_usage_status(refresh=True)["snapshots"][account["id"]]
        self.assertFalse(second["ok"])
        self.assertEqual(second["last_valid_query_at"], first["last_valid_query_at"])

    def test_usage_status_filters_disabled_and_account_id(self):
        enabled = devboost.save_usage_account({"provider": "custom", "name": "enabled",
                                                "usage_command": ["python3", "-c", "print('{}')"]})
        disabled = devboost.save_usage_account({"provider": "custom", "name": "disabled",
                                                 "enabled": False, "usage_command": ["python3", "-c", "print('{}')"]})
        status = devboost.get_usage_status(account_id=disabled["id"])
        self.assertEqual(status["accounts"], [])
        status = devboost.get_usage_status(account_id=enabled["id"])
        self.assertEqual([a["id"] for a in status["accounts"]], [enabled["id"]])

    @patch.object(devboost, "_read_codex_upstream", side_effect=ValueError("offline"))
    @patch.object(devboost, "_read_codex_api", return_value={"quotas": [{"remaining": 7, "unit": "%"}]})
    def test_usage_status_refreshes_against_selected_server(self, remote, _upstream):
        devboost.save_usage_account({"provider": "codex", "name": "remote"})
        server = devboost.add_server("box", name="Remote box")
        cfg = devboost.load_config()
        cfg["connected_server_ids"].append(server["id"])
        devboost.save_config(cfg)
        status = devboost.get_usage_status(refresh=True, server_ref=server["id"])
        self.assertEqual(status["server_id"], server["id"])
        self.assertEqual(status["server_host"], "box")
        self.assertEqual(status["snapshots"]["codex-remote"]["quotas"][0]["remaining"], 7)
        self.assertEqual(remote.call_args.args[0]["id"], "codex-remote")
        self.assertEqual(remote.call_args.kwargs["server"]["ssh_host"], "box")

    def test_disconnected_usage_refresh_only_returns_saved_snapshot(self):
        account = devboost.save_usage_account({"provider": "codex", "name": "remote"})
        server = devboost.add_server("box")
        cfg = devboost.load_config()
        cfg["usage_snapshots"][f"{server['id']}:{account['id']}"] = {"quotas": [{"remaining": 7}]}
        devboost.save_config(cfg)
        with patch.object(devboost, "_read_codex_upstream") as upstream:
            status = devboost.get_usage_status(refresh=True, server_ref=server["id"])
        upstream.assert_not_called()
        self.assertEqual(status["snapshots"][account["id"]]["quotas"], [{"remaining": 7}])

    def test_remove_usage_account_removes_snapshot(self):
        account = devboost.save_usage_account({"provider": "custom", "name": "remove",
                                                "usage_command": ["python3", "-c", "print('{}')"]})
        devboost.get_usage_status(refresh=True)
        self.assertTrue(devboost.remove_usage_account(account["id"]))
        self.assertFalse(devboost.remove_usage_account(account["id"]))
        cfg = devboost.load_config()
        self.assertNotIn(account["id"], cfg["usage_snapshots"])

    def test_http_requires_safe_url(self):
        with self.assertRaises(ValueError):
            devboost._read_usage_http({"balance_url": "http://remote.example/balance"})

    @patch.object(devboost.urllib.request, "urlopen")
    def test_codex_upstream_maps_windows_and_auth_headers(self, urlopen):
        auth_path = os.path.join(self.tmp.name, "auth.json")
        with open(auth_path, "w", encoding="utf-8") as stream:
            json.dump({"tokens": {"access_token": "access-secret", "account_id": "account-1"}}, stream)

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return json.dumps({
                    "plan_type": "plus",
                    "rate_limit": {"primary_window": {"used_percent": 63, "limit_window_seconds": 18000, "reset_at": 1788904848},
                                    "secondary_window": {"used_percent": 10, "limit_window_seconds": 604800, "reset_at": 1789491648}},
                    "credits": {"balance": "0", "unlimited": False},
                    "rate_limit_reset_credits": {"available_count": 1},
                }).encode()
        urlopen.return_value = Response()
        result = devboost._read_codex_upstream({"codex_home": self.tmp.name})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://chatgpt.com/backend-api/wham/usage")
        self.assertEqual(request.get_header("Authorization"), "Bearer access-secret")
        self.assertEqual(request.get_header("Chatgpt-account-id"), "account-1")
        self.assertEqual(result["source"], "[HTTPS] OpenAI upstream")
        self.assertEqual(result["quotas"][0]["remaining"], 37)
        self.assertEqual(result["quotas"][1]["window_minutes"], 10080)
        self.assertEqual(result["available_resets"], 1)

    def test_codex_upstream_failure_falls_back_to_local_records_with_label(self):
        records = os.path.join(self.tmp.name, "sessions")
        os.makedirs(records)
        with open(os.path.join(records, "rollout.jsonl"), "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"payload": {"thread_token_usage": {"input_tokens": 10, "output_tokens": 4}}}) + "\n")
        account = {"provider": "codex", "name": "local", "codex_home": self.tmp.name}
        with patch.object(devboost, "_read_codex_upstream", side_effect=ValueError("offline")):
            snapshot = devboost.refresh_usage_account(account)
        self.assertTrue(snapshot["ok"])
        self.assertTrue(snapshot["stale"])
        self.assertTrue(snapshot["source"].startswith("[Local]"))
        self.assertIn("Showing local usage", snapshot["message"])
        self.assertEqual(snapshot["local_usage"]["used"], 14)

    def test_opencode_stats_text_is_normalized(self):
        result = devboost._parse_opencode_stats("Total Cost                                        $1.25\nInput                                              3.9M\nOutput                                           217.1K\n")
        self.assertEqual(result["balances"][0]["spent"], 1.25)
        self.assertAlmostEqual(result["quotas"][0]["used"], 4117100)

    @patch.dict(os.environ, {"ANTHROPIC_KEY": "secret"}, clear=False)
    @patch.object(devboost.urllib.request, "urlopen")
    def test_claude_api_uses_anthropic_auth_header(self, urlopen):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return b'{"balance": 2}'
        urlopen.return_value = Response()
        devboost._read_usage_http({"provider": "claude", "balance_url": "https://api.example.test/usage", "token_env": "ANTHROPIC_KEY"})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("X-api-key"), "secret")
        self.assertEqual(request.get_header("Anthropic-version"), "2023-06-01")

    @patch.object(devboost.urllib.request, "urlopen")
    def test_http_rate_limit_headers_become_remaining_quota(self, urlopen):
        class Headers(dict):
            def items(self): return super().items()
        class Response:
            headers = Headers({"x-ratelimit-remaining-requests": "7", "x-ratelimit-limit-requests": "10"})
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return b'{"ok": true}'
        urlopen.return_value = Response()
        result = devboost._normalize_usage_payload(devboost._read_usage_http({"balance_url": "https://api.example.test/status"}))
        self.assertEqual(result["quotas"][0]["remaining"], 7)
        self.assertEqual(result["quotas"][0]["limit"], 10)

    def test_admin_report_buckets_are_normalized(self):
        result = devboost._normalize_usage_payload({"data": [{"results": [{"input_tokens": 10, "output_tokens": 5, "input_cached_tokens": 2}]}]})
        self.assertEqual(result["quotas"][0]["used"], 17)
        self.assertEqual(result["source"], "provider admin usage API")

    def test_agy_quota_json_is_normalized(self):
        result = devboost._normalize_usage_payload({
            "models": [{"model_id": "gemini", "remaining_fraction": 0.72, "reset_time": "tomorrow"}],
            "providers": [{"provider": "google", "pool_remaining_percent": 61}],
        })
        self.assertEqual(result["source"], "agy-quota")
        self.assertEqual(result["quotas"][0]["remaining"], 72)
        self.assertEqual(result["quotas"][1]["remaining"], 61)

    def test_agy_native_usage_envelope_is_normalized(self):
        result = devboost._normalize_usage_payload({"command": {"name": "usage", "data": {"groups": [{
            "name": "Gemini Models", "buckets": [{"name": "Weekly Limit Remaining", "window": "weekly",
            "remaining_fraction": .72, "reset_time": "2030-01-01T00:00:00Z"}]}]}}})
        self.assertEqual(result["source"], "Agy live usage")
        self.assertEqual(result["quotas"][0]["remaining"], 72)
        self.assertEqual(result["quotas"][0]["reset_at"], "2030-01-01T00:00:00Z")

    def test_agy_five_hour_window_precedes_weekly_within_each_model_group(self):
        groups = [{
            "name": name,
            "buckets": [
                {"name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": .72},
                {"name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": .45},
            ],
        } for name in ("Gemini Models", "Claude and GPT models")]
        payload = devboost._normalize_usage_payload({"command": {"name": "usage", "data": {"groups": groups}}})
        account = devboost.save_usage_account({"provider": "agy", "name": "work"})
        with patch.object(devboost, "_read_agy_usage", return_value=payload):
            live = devboost.get_usage_status()["snapshots"][account["id"]]
        cached = devboost.get_usage_status(cached_only=True)["snapshots"][account["id"]]
        self.assertEqual(cached, live)
        self.assertEqual([(quota["name"], quota["remaining"]) for quota in live["quotas"]], [
            ("Gemini Models · Five Hour Limit Remaining", 45),
            ("Gemini Models · Weekly Limit Remaining", 72),
            ("Claude and GPT models · Five Hour Limit Remaining", 45),
            ("Claude and GPT models · Weekly Limit Remaining", 72),
        ])

    def test_agy_menubar_group_visibility_is_per_account_and_preserves_snapshots(self):
        first = devboost.save_usage_account({"provider": "agy", "name": "work"})
        second = devboost.save_usage_account({"provider": "agy", "name": "personal"})
        cfg = devboost.load_config()
        cfg.setdefault("usage_snapshots", {})[first["id"]] = {"quotas": [{"name": "Claude and GPT models · Weekly"}]}
        devboost.save_config(cfg)
        updated = devboost.set_agy_menubar_group_visibility(first["id"], "Claude and GPT models", False)
        self.assertEqual(updated["hidden_menubar_groups"], ["Claude and GPT models"])
        self.assertEqual(devboost.get_usage_accounts()[1]["hidden_menubar_groups"], [])
        self.assertIn(first["id"], devboost.load_config()["usage_snapshots"])
        updated = devboost.set_agy_menubar_group_visibility(first["id"], "Claude and GPT models", True)
        self.assertEqual(updated["hidden_menubar_groups"], [])
        updated = devboost.set_agy_menubar_group_visibility(first["id"], "Gemini Models", False)
        self.assertEqual(updated["hidden_menubar_groups"], ["Gemini Models"])
        updated = devboost.set_agy_menubar_group_visibility(first["id"], "Credits", False)
        self.assertEqual(updated["hidden_menubar_groups"], ["Credits", "Gemini Models"])
        with self.assertRaises(ValueError):
            devboost.set_agy_menubar_group_visibility(second["id"], "Claude and GPT models", "false")

    def test_provider_dropdown_visibility_persists_without_clearing_usage(self):
        first = devboost.save_usage_account({"provider": "codex", "name": "work"})
        second = devboost.save_usage_account({"provider": "claude", "name": "personal"})
        cfg = devboost.load_config()
        cfg.setdefault("usage_snapshots", {})[first["id"]] = {"quotas": [{"remaining": 50}]}
        devboost.save_config(cfg)
        self.assertTrue(first["show_in_menubar_dropdown"])
        updated = devboost.set_usage_menubar_dropdown_visibility(first["id"], False)
        self.assertFalse(updated["show_in_menubar_dropdown"])
        accounts = devboost.get_usage_accounts()
        self.assertFalse(accounts[0]["show_in_menubar_dropdown"])
        self.assertTrue(accounts[1]["show_in_menubar_dropdown"])
        self.assertIn(first["id"], devboost.load_config()["usage_snapshots"])
        devboost.set_usage_menubar_dropdown_visibility(first["id"], True)
        self.assertTrue(devboost.get_usage_accounts()[0]["show_in_menubar_dropdown"])
        with self.assertRaises(ValueError):
            devboost.set_usage_menubar_dropdown_visibility(second["id"], "false")

    def test_agy_group_order_is_saved_per_account(self):
        first = devboost.save_usage_account({"provider": "agy", "name": "work"})
        second = devboost.save_usage_account({"provider": "agy", "name": "personal"})
        order = ["Credits", "Claude and GPT models", "Gemini Models"]
        updated = devboost.set_agy_group_order(first["id"], order)
        self.assertEqual(updated["agy_group_order"], order)
        self.assertEqual(devboost.get_usage_accounts()[1]["agy_group_order"], [])
        with self.assertRaises(ValueError):
            devboost.set_agy_group_order(second["id"], ["Credits", "Credits"])

    def test_agy_title_groups_start_empty_and_toggle_independently(self):
        account = devboost.save_usage_account({"provider": "agy", "name": "work"})
        self.assertEqual(account["menubar_title_groups"], [])
        selected = devboost.set_agy_menubar_title_group_visibility(account["id"], "Credits", True)
        self.assertEqual(selected["menubar_title_groups"], ["Credits"])
        self.assertEqual(selected["hidden_menubar_groups"], [])
        selected = devboost.set_agy_menubar_title_group_visibility(account["id"], "Credits", False)
        self.assertEqual(selected["menubar_title_groups"], [])
        with self.assertRaises(ValueError):
            devboost.set_agy_menubar_title_group_visibility(account["id"], "Credits", "true")

    def test_agy_settings_survive_unrelated_stale_config_save(self):
        first = devboost.save_usage_account({"provider": "agy", "name": "work"})
        second = devboost.save_usage_account({"provider": "agy", "name": "personal"})
        stale = devboost.load_config()
        devboost.set_agy_group_order(first["id"], ["Credits", "Gemini Models"])
        devboost.set_agy_menubar_group_visibility(first["id"], "Gemini Models", False)
        devboost.set_agy_menubar_title_group_visibility(first["id"], "Credits", True)
        devboost.reorder_usage_accounts([second["id"], first["id"]])
        stale["menubar_enabled"] = False
        devboost.save_config(stale)

        accounts = devboost.get_usage_accounts()
        self.assertEqual([account["id"] for account in accounts], [second["id"], first["id"]])
        self.assertEqual(accounts[1]["agy_group_order"], ["Credits", "Gemini Models"])
        self.assertEqual(accounts[1]["hidden_menubar_groups"], ["Gemini Models"])
        self.assertEqual(accounts[1]["menubar_title_groups"], ["Credits"])
        self.assertFalse(devboost.load_config()["menubar_enabled"])

    def test_concurrent_agy_switch_edits_merge_per_setting(self):
        account = devboost.save_usage_account({"provider": "agy", "name": "work"})
        first = devboost.load_config()
        second = devboost.load_config()
        added = devboost.save_usage_account({"provider": "agy", "name": "personal"})
        first["usage_accounts"][0]["hidden_menubar_groups"] = ["Gemini Models"]
        second["usage_accounts"][0]["menubar_title_groups"] = ["Credits"]
        devboost.save_config(first)
        devboost.save_config(second)
        accounts = devboost.get_usage_accounts()
        self.assertEqual([item["id"] for item in accounts], [account["id"], added["id"]])
        saved = accounts[0]
        self.assertEqual(saved["hidden_menubar_groups"], ["Gemini Models"])
        self.assertEqual(saved["menubar_title_groups"], ["Credits"])

    def test_slow_agy_refresh_returns_latest_menubar_visibility(self):
        account = devboost.save_usage_account({"provider": "agy", "name": "work"})
        def read_usage(_account, server=None):
            devboost.set_agy_menubar_group_visibility(account["id"], "Claude and GPT models", False)
            return {"quotas": [{"name": "Claude and GPT models · Weekly", "remaining": 50, "unit": "%"}]}
        with patch.object(devboost, "_read_agy_usage", side_effect=read_usage):
            status = devboost.get_usage_status(refresh=True)
        self.assertEqual(status["accounts"][0]["hidden_menubar_groups"], ["Claude and GPT models"])

    def test_agy_failure_keeps_last_live_values_as_stale(self):
        account = devboost.save_usage_account({"provider": "agy", "name": "work"})
        live = {"source": "Agy live usage", "quotas": [{"remaining": 72, "unit": "%"}], "balances": []}
        with patch.object(devboost, "_read_agy_usage", return_value=live):
            first = devboost.get_usage_status()["snapshots"][account["id"]]
        with patch.object(devboost, "_read_agy_usage", side_effect=ValueError("offline")):
            second = devboost.get_usage_status(refresh=True)["snapshots"][account["id"]]
        self.assertTrue(second["stale"])
        self.assertEqual(second["quotas"], first["quotas"])
        self.assertEqual(second["last_valid_query_at"], first["last_valid_query_at"])

    GROK_LIVE = {"source": "Grok live usage", "stale": False, "plan_type": "Premium",
                 "quotas": [{"name": "Weekly · Current week", "used": 9.4, "limit": 100, "remaining": 90.6,
                             "unit": "%", "reset_at": "2026-12-31T09:58:14Z", "window_minutes": 10080}],
                 "balances": [{"name": "PAYG", "currency": "USD", "spent": 0.0, "mode": "unlimited"}]}

    def test_grok_account_is_an_auto_source_with_live_refresh(self):
        account = devboost.save_usage_account({"provider": "grok", "name": "art-ts"})
        self.assertEqual(account["id"], "grok-art-ts")
        self.assertTrue(account["has_command"])
        with patch.object(devboost, "_read_grok_usage", return_value=dict(self.GROK_LIVE)) as read:
            snapshot = devboost.get_usage_status()["snapshots"][account["id"]]
            devboost.get_usage_status()
        self.assertEqual(read.call_count, 1, "a fresh Grok snapshot is reused within the live window")
        self.assertTrue(snapshot["ok"])
        self.assertEqual(snapshot["source"], "Grok live usage")
        self.assertEqual(snapshot["plan_type"], "Premium")
        self.assertEqual(snapshot["quotas"][0]["window_minutes"], 10080)
        self.assertEqual(snapshot["balances"][0]["mode"], "unlimited")
        self.assertIn("last_valid_query_at", snapshot)

    def test_grok_refresh_on_server_passes_selected_host(self):
        account = devboost.save_usage_account({"provider": "grok", "name": "remote"})
        server = {"id": "srv", "ssh_host": "art-ts"}
        with patch.object(devboost, "_read_grok_usage", return_value=dict(self.GROK_LIVE)) as read, \
                patch.object(devboost.usage_accounts.server_work, "connected") as connected, \
                patch.object(devboost.usage_accounts.server_work, "check_current"):
            connected.return_value.__enter__.return_value = None
            connected.return_value.__exit__.return_value = False
            result = devboost.refresh_usage_account(devboost.load_config()["usage_accounts"][0], server=server)
        self.assertTrue(result["ok"])
        self.assertEqual(read.call_args.kwargs["server"], server)
        self.assertEqual(account["provider"], "grok")

    def test_grok_groups_toggle_independently_and_weekly_defaults_to_title(self):
        account = devboost.save_usage_account({"provider": "grok", "name": "work"})
        self.assertEqual(account["menubar_title_groups"], ["Weekly"])
        self.assertEqual(account["hidden_menubar_groups"], [])
        selected = devboost.set_agy_menubar_title_group_visibility(account["id"], "PAYG", True)
        self.assertEqual(selected["menubar_title_groups"], ["Weekly", "PAYG"])
        selected = devboost.set_agy_menubar_title_group_visibility(account["id"], "Weekly", False)
        self.assertEqual(selected["menubar_title_groups"], ["PAYG"])
        selected = devboost.set_agy_menubar_title_group_visibility(account["id"], "PAYG", False)
        self.assertEqual(selected["menubar_title_groups"], [], "an explicit empty selection is preserved")
        hidden = devboost.set_agy_menubar_group_visibility(account["id"], "PAYG", False)
        self.assertEqual(hidden["hidden_menubar_groups"], ["PAYG"])
        ordered = devboost.set_agy_group_order(account["id"], ["PAYG", "Weekly"])
        self.assertEqual(ordered["agy_group_order"], ["PAYG", "Weekly"])

    def test_group_settings_reject_ungrouped_providers(self):
        account = devboost.save_usage_account({"provider": "claude", "name": "work"})
        for call in (lambda: devboost.set_agy_menubar_group_visibility(account["id"], "Weekly", False),
                     lambda: devboost.set_agy_menubar_title_group_visibility(account["id"], "Weekly", True),
                     lambda: devboost.set_agy_group_order(account["id"], ["Weekly"])):
            with self.assertRaises(ValueError):
                call()

    def test_grok_failure_keeps_last_live_values_as_stale(self):
        account = devboost.save_usage_account({"provider": "grok", "name": "work"})
        with patch.object(devboost, "_read_grok_usage", return_value=dict(self.GROK_LIVE)):
            first = devboost.get_usage_status()["snapshots"][account["id"]]
        with patch.object(devboost, "_read_grok_usage", side_effect=ValueError("Grok usage query failed.")):
            second = devboost.get_usage_status(refresh=True)["snapshots"][account["id"]]
        self.assertTrue(second["stale"])
        self.assertEqual(second["quotas"], first["quotas"])
        self.assertEqual(second["balances"], first["balances"])
        self.assertEqual(second["last_valid_query_at"], first["last_valid_query_at"])
        self.assertIn("Showing last successful Grok values", second["message"])

    def test_claude_failure_keeps_last_live_windows_over_local_tokens(self):
        account = devboost.save_usage_account({"provider": "claude", "name": "work"})
        live = {
            "source": "[HTTPS] Claude Code subscription",
            "quotas": [{"name": "Current session (5-hour window)", "remaining": 72, "unit": "%"}],
            "balances": [],
            "plan_type": "pro",
        }
        local = {
            "source": "[Local] claude local records · live quota unavailable",
            "quotas": [{"name": "tokens observed", "used": 1234, "unit": "tokens"}],
            "balances": [],
            "local_usage": {"name": "tokens observed", "used": 1234, "unit": "tokens"},
        }
        with patch.object(devboost, "_read_claude_usage", return_value=live):
            first = devboost.get_usage_status()["snapshots"][account["id"]]
        with patch.object(devboost, "_read_claude_usage", side_effect=ValueError("HTTP 429")), \
             patch.object(devboost, "_read_local_transcript_usage", return_value=local):
            second = devboost.get_usage_status(refresh=True)["snapshots"][account["id"]]
        self.assertTrue(second["stale"])
        self.assertEqual(second["quotas"], first["quotas"])
        self.assertEqual(second["source"], first["source"])
        self.assertEqual(second["plan_type"], "pro")
        self.assertIn("last successful usage windows", second["message"])

    def test_balance_is_derived_from_granted_and_used(self):
        result = devboost._normalize_usage_payload({"total_granted": 10, "total_used": 3})
        self.assertEqual(result["balances"][0]["remaining"], 7)
        self.assertEqual(result["balances"][0]["spent"], 3)

    def test_deepseek_topped_up_balance_is_normalized_with_label_and_currency(self):
        result = devboost._normalize_usage_payload({"is_available": True, "balance_infos": [
            {"currency": "USD", "total_balance": "12.50", "granted_balance": "2.50", "topped_up_balance": "10.00"},
            {"currency": "CNY", "topped_up_balance": "0"},
        ]})
        self.assertEqual(result["balances"], [
            {"name": "Topped up", "remaining": 10, "currency": "USD", "spent": None},
            {"name": "Topped up", "remaining": 0, "currency": "CNY", "spent": None},
        ])

    @patch.object(devboost.urllib.request, "urlopen")
    @patch.dict(os.environ, {"OPENAI_ADMIN_KEY": "secret"}, clear=False)
    def test_codex_provider_api_builds_time_window(self, urlopen):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return b'{"data": []}'
        urlopen.return_value = Response()
        devboost._read_provider_api({"provider": "codex", "token_env": "OPENAI_ADMIN_KEY", "api_days": 2})
        request = urlopen.call_args.args[0]
        self.assertIn("start_time=", request.full_url)
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")

    @patch.object(devboost, "_read_codex_upstream", side_effect=ValueError("offline"))
    @patch.object(devboost.shutil, "which", return_value=None)
    def test_provider_without_machine_adapter_is_explicit(self, _which, _upstream):
        snapshot = devboost.refresh_usage_account({"provider": "codex", "name": "work", "local_path": os.path.join(self.tmp.name, "missing")})
        self.assertFalse(snapshot["ok"])
        self.assertIn("no codex usage records", snapshot["message"])

    @patch.object(devboost.usage_helpers.shutil, "which", return_value="/usr/local/bin/opencode")
    def test_provider_default_command_detects_installed_cli(self, _which):
        self.assertEqual(devboost._provider_default_command("opencode"), ["opencode", "stats"])

    @patch.object(devboost.usage_helpers.shutil, "which", return_value=None)
    def test_usage_refresh_without_adapter_has_actionable_error(self, _which):
        snapshot = devboost.refresh_usage_account({"provider": "opencode", "name": "local"})
        self.assertFalse(snapshot["ok"])
        self.assertIn("no safe machine-readable usage adapter", snapshot["message"])
        self.assertNotIn("shutil", snapshot["message"])

    @patch.object(devboost, "_read_codex_upstream", side_effect=ValueError("offline"))
    def test_codex_local_rate_limits_are_native_quota_data(self, _upstream):
        records = os.path.join(self.tmp.name, "codex")
        os.makedirs(records)
        with open(os.path.join(records, "rollout.jsonl"), "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"payload": {"thread_token_usage": {"input_tokens": 10, "output_tokens": 4}, "rate_limits": {"primary": {"used_percent": 25, "resets_at": 4102444800, "window_minutes": 300}, "secondary": {"used_percent": 40, "resets_at": 4102444800, "window_minutes": 10080}, "credits": {"balance": "3"}, "plan_type": "plus"}}}) + "\n")
        snapshot = devboost.refresh_usage_account({"provider": "codex", "name": "local", "local_path": records})
        self.assertTrue(snapshot["ok"])
        self.assertEqual(snapshot["quotas"][0]["remaining"], 75)
        self.assertEqual(snapshot["balances"][0]["remaining"], 3)

    @patch.object(devboost, "_read_codex_upstream", side_effect=ValueError("offline"))
    @patch.object(devboost.usage_service.time, "time", return_value=2000)
    def test_codex_expired_record_does_not_invent_a_reset(self, _time, _upstream):
        records = os.path.join(self.tmp.name, "codex-expired")
        os.makedirs(records)
        with open(os.path.join(records, "rollout.jsonl"), "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"payload": {"rate_limits": {
                "primary": {"used_percent": 91, "resets_at": 1000, "window_minutes": 300},
                "secondary": {"used_percent": 40, "resets_at": 3000, "window_minutes": 10080},
            }}}) + "\n")
        snapshot = devboost.refresh_usage_account({"provider": "codex", "name": "local", "local_path": records})
        self.assertIsNone(snapshot["quotas"][0]["used"])
        self.assertIsNone(snapshot["quotas"][0]["remaining"])
        self.assertIn("expired", snapshot["quotas"][0]["name"])
        self.assertTrue(snapshot["stale"])
        self.assertNotIn("last_valid_query_at", snapshot)
        self.assertEqual(snapshot["quotas"][1]["used"], 40)


if __name__ == "__main__":
    unittest.main()
