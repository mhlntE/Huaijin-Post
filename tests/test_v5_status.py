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
        self.assertEqual(rows["codex-desktop"]["evidence_level"], "native_receipt")
        for row in platforms:
            self.assertIs(row["v5_verified"], False, row)
            self.assertTrue(row["entrypoints"], row)
            self.assertTrue(row["limitation"], row)
            self.assertTrue(row["next_step"], row)
            self.assertNotIn("entry", row)

    def test_v5_06_native_evidence_does_not_claim_live_or_full_verification(self):
        rows = {row["platform"]: row for row in
                self.run_post("--operator", "gui-status")["platforms"]}
        self.assertEqual(
            {name: row.get("native_evidence", {}).get("level") for name, row in rows.items()},
            {
                "codex-desktop": "native_receipt",
                "antigravity-desktop": "mcp_receipt",
                "dsh-desktop": "native_receipt",
                "workbuddy": "not_verified",
                "claude-desktop": "not_verified",
                "zcode": "not_verified",
                "grok-desktop": "not_verified",
                "claude-cage": "mcp_receipt",
            },
            "native evidence levels must separate historical, partial, and unverified records",
        )
        codex = rows["codex-desktop"]
        self.assertTrue(codex["cli_native_verified"])
        self.assertEqual(codex["native_evidence"], {
            "level": "native_receipt", "recorded_in": "G6", "bidirectional": True, "bound_sessions": 2,
            "targeted_notices": 2, "target_turns": 2, "bystander_turns": 0, "native_receipts": 2,
            "receipt_kind": "codex_turn", "sender_status_checks": 2, "archived_sessions": 2,
        })

        cage = rows["claude-cage"]["native_evidence"]
        self.assertEqual(cage["recorded_in"], "G6")
        self.assertIs(cage["bidirectional"], True)
        self.assertEqual(cage["targeted_notices"], 2)
        self.assertEqual(cage["target_turns"], 2)
        self.assertEqual(cage["bystander_turns"], 0)
        self.assertEqual(cage["receipt_kind"], "mcp_response")
        self.assertEqual(cage["mcp_receipts"], 2)
        self.assertEqual(cage["native_receipts"], 0)
        self.assertIs(cage["independent_final_item_id_observed"], False)

        antigravity = rows["antigravity-desktop"]["native_evidence"]
        self.assertEqual(antigravity["recorded_in"], "G6")
        self.assertIs(antigravity["bidirectional"], True)
        self.assertEqual(antigravity["targeted_notices"], 2)
        self.assertEqual(antigravity["native_wakes"], 2)
        self.assertEqual(antigravity["mail_pickups"], 2)
        self.assertEqual(antigravity["receipt_kind"], "mcp_response")
        self.assertEqual(antigravity["mcp_receipts"], 2)
        self.assertEqual(antigravity["native_receipts"], 0)
        self.assertEqual(antigravity["bystander_reply_groups_added"], 0)
        self.assertIs(antigravity["independent_final_item_id_observed"], False)
        self.assertNotIn("target_turns", antigravity)
        self.assertNotIn("bystander_turns", antigravity)

        dsh = rows["dsh-desktop"]["native_evidence"]
        self.assertEqual(dsh["recorded_in"], "G6")
        self.assertEqual(dsh["bound_sessions"], 2)
        self.assertEqual(dsh["native_wakes"], 1)
        self.assertEqual(dsh["mail_pickups"], 1)
        self.assertEqual(dsh["receipt_kind"], "native_gui")
        self.assertEqual(dsh["native_receipts"], 1)
        self.assertNotIn("bidirectional", dsh)

        for row in rows.values():
            self.assertEqual(row["live_session_status"], "not_checked")
            self.assertIs(row["v5_verified"], False)
            if row["native_evidence"]["level"] == "not_verified":
                self.assertEqual(row["native_evidence"], {"level": "not_verified"})
        self.assertFalse(self.home.exists())
        self.assertEqual(self.calls(), [])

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
        desktop = routes["dsh-desktop"]["dsh_desktop_plugin"]
        self.assertEqual(desktop["path"], "tools/dsh/desktop-profile.patch.example.yml")
        self.assertEqual(desktop["scope"], "desktop_profile_allowlisted_sessions")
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
                cli = routes["agent_cli"]
                self.assertTrue(cli["command"].startswith("--operator pair-cli " + platform + " "))
                self.assertEqual(cli["send"], "hjpost send <role> <idempotency-key> <body>")
                self.assertEqual(row["outbound"], "hjpost send")
                self.assertFalse(row["cli_native_verified"])
                self.assertFalse(routes["mcp"]["can_send"])
                self.assertFalse(routes["gui_app"]["can_send"])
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
        self.assertEqual(workbuddy["live_session_status"], "not_checked")
        self.assertEqual(workbuddy["native_evidence"], {"level": "not_verified"})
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
