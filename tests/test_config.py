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
