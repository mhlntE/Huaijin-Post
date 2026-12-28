"""BDD V5-01/02/06: exercise the real read-only diagnostic CLI."""

import json
import os
import unittest

from test_v4_platforms import KINDS, override_name
from v2_fixture import V2Case


GUI_PLATFORMS = {
    "codex-desktop", "antigravity-desktop", "dsh-desktop", "workbuddy",
    "claude-desktop", "zcode", "grok-desktop", "claude-cage",
}


class GuiStatusTests(V2Case):
    fixture_epoch = "v5"
    fixture_dir = "status"

    def child_env(self, thread=None, overrides=None):
        env = super().child_env(thread)
        blocked = str(self.base / "不存在.exe")
        env.update({override_name(name): blocked for name in KINDS})
        env.update(overrides or {})
        return env

    def test_v5_06_lists_gui_capabilities_without_initializing(self):
        result = self.run_post("--operator", "gui-status")
        platforms = result["platforms"]
        rows = {row["platform"]: row for row in platforms}
        self.assertEqual(len(platforms), len(GUI_PLATFORMS))
        self.assertEqual(set(rows), GUI_PLATFORMS)
        self.assertFalse(self.home.exists())
        self.assertEqual(self.calls(), [])
        self.assertEqual(rows["codex-desktop"]["evidence_level"], "historical_native")
        for row in platforms:
            self.assertIs(row["v5_verified"], False, row)
            self.assertTrue(row["entrypoints"], row)
            self.assertTrue(row["limitation"], row)
            self.assertTrue(row["next_step"], row)
            self.assertNotIn("entry", row)

    def test_v5_06_shipped_adapters_report_their_own_scope(self):
        platforms = self.run_post("--operator", "gui-status")["platforms"]
        routes = {row["platform"]: {route["kind"]: route for route in row["entrypoints"]}
                  for row in platforms}
        sidecar = routes["antigravity-desktop"]["official_sidecar"]
        self.assertEqual(sidecar.get("path"), "tools/antigravity/antigravity-desktop-sidecar.ps1")
        self.assertEqual(sidecar["scope"], "desktop_sidecar_one_shot")
        web = routes["dsh-desktop"]["dsh_web_plugin"]
        self.assertEqual(web["path"], "tools/dsh/index.mjs")
        self.assertEqual(web["scope"], "web_only")
        cage = routes["claude-cage"]["shared_agent_workbench"]
        self.assertTrue(cage["command"].startswith("--operator gui-cage "))
        self.assertTrue(cage["command"].endswith(" --authorize"))
        self.assertEqual(cage["scope"], "workbench_notice_only")
        cloud = routes["grok-desktop"]["cloud_agent_api"]
        self.assertEqual(cloud["path"], "tools/grok/grok_cloud.py")
        self.assertEqual(cloud["scope"], "cloud_only")
        self.assertFalse(self.home.exists())
        self.assertEqual(self.calls(), [])

    def test_v5_06_widget_mcp_and_cli_are_different_entrypoints(self):
        platforms = self.run_post("--operator", "gui-status")["platforms"]
        expected_cli = {
            "antigravity-desktop": "antigravity", "dsh-desktop": "dsh",
            "workbuddy": "workbuddy-code", "claude-desktop": "claude-code",
            "zcode": "zcode-cli", "grok-desktop": "grok-build", "claude-cage": "claude-cage-code",
        }
        card_conditions = set()
        for row in platforms:
            platform = row["platform"]
            routes = {route["kind"]: route for route in row["entrypoints"]}
            if platform == "codex-desktop":
                self.assertNotIn("gui_app", routes)
                continue
            with self.subTest(platform=platform):
                widget = routes["gui_app"]
                self.assertEqual(widget["scope"], "mounted_view_if_supported")
                self.assertIn("ui/message", widget.get("requirements", ""))
                card_conditions.add(widget["requirements"])
                self.assertEqual(routes["mcp"]["scope"], "connection_pull_only")
                companion = routes["companion_cli"]
                self.assertEqual(companion["scope"], "cli_only")
                self.assertIn(f"--operator station {expected_cli[platform]} ", companion["command"])
                self.assertIs(row["v5_verified"], False)
        self.assertEqual(len(card_conditions), len(expected_cli))

    def test_v5_06_status_requires_operator_without_initializing(self):
        result = self.run_post("gui-status", ok=False)
        self.assertEqual(result["error"], "operator_required", result)
        self.assertFalse(self.home.exists())

    @unittest.skipUnless(os.name == "nt", "Windows candidate discovery fixture")
    def test_v5_01_02_detected_and_invalid_candidates_do_not_prove_gui_wake(self):
        valid = self.base / "隔离 假客户端" / "WorkBuddy.exe"
        valid.parent.mkdir()
        valid.write_bytes(b"candidate only, never launch")
        env = {override_name("workbuddy"): str(valid)}
        result = self.run_post("--operator", "gui-status", env=env)
        rows = {row["platform"]: row for row in result["platforms"]}
        workbuddy, dsh = rows["workbuddy"], rows["dsh-desktop"]
        self.assertIs(workbuddy["installed"], True)
        self.assertEqual(workbuddy["discovery_source"], "override")
        self.assertIs(dsh["installed"], False)
        self.assertEqual(dsh["discovery_source"], "invalid_override")
        self.assertNotEqual(workbuddy["next_step"], dsh["next_step"])
        self.assertIs(workbuddy["v5_verified"], False)
        self.assertIs(dsh["v5_verified"], False)
        self.assertNotIn(json.dumps(str(valid), ensure_ascii=False), json.dumps(result, ensure_ascii=False))
        self.assertFalse(self.home.exists())
        self.assertEqual(self.calls(), [])

    def test_v4_03_reference_platforms_still_works_without_data(self):
        result = self.run_post("--operator", "platforms")
        self.assertEqual(
            {row["platform"] for row in result["platforms"] if row["kind"] == "desktop"},
            GUI_PLATFORMS,
        )
        self.assertFalse(self.home.exists())


if __name__ == "__main__":
    unittest.main()
