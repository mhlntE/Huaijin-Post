"""Isolated Windows client-candidate discovery checks. No candidates are launched."""

import os
from pathlib import Path
import unittest

from v2_fixture import V2Case


KINDS = {
    "codex": "cli", "codex-desktop": "desktop",
    "antigravity": "cli", "antigravity-desktop": "desktop",
    "dsh": "cli", "dsh-desktop": "desktop",
    "workbuddy-code": "cli", "workbuddy": "desktop",
    "claude-code": "cli", "claude-desktop": "desktop", "zcode": "desktop",
    "grok-build": "cli", "grok-desktop": "desktop", "claude-cage": "desktop",
    "claude-cage-code": "cli", "zcode-cli": "cli",
}


def override_name(platform):
    return "HJPOST_BIN_" + platform.upper().replace("-", "_")


@unittest.skipUnless(os.name == "nt", "Windows discovery fixture")
class PlatformTests(V2Case):
    fixture_dir = "../v4/platforms"

    def setUp(self):
        super().setUp()
        self.probe_env = {override_name(platform): str(self.base / "absent.exe") for platform in KINDS}
        self.probe_env.update(
            PATH="",
            USERPROFILE=str(self.base / "home 中文"),
            LOCALAPPDATA=str(self.base / "install metadata"),
            APPDATA=str(self.base / "roaming metadata"),
            ProgramFiles=str(self.base / "programs"),
            ProgramW6432=str(self.base / "programs"),
        )
        self.probe_env["ProgramFiles(x86)"] = str(self.base / "programs x86")

    def child_env(self, thread=None, overrides=None):
        env = super().child_env(thread)
        for platform in KINDS:
            env.pop(override_name(platform), None)
        env.update(self.probe_env)
        env.update(overrides or {})
        return env

    def fixture(self, relative_path, body=b""):
        path = self.base / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return path

    def platforms(self):
        reply = self.run_post("--operator", "platforms")
        rows = {row["platform"]: row for row in reply["platforms"]}
        self.assertEqual(len(reply["platforms"]), len(KINDS))
        self.assertEqual({key: row["kind"] for key, row in rows.items()}, KINDS)
        self.assertFalse(self.home.exists())
        return rows

    def assert_candidate(self, row, expected, source):
        self.assertIs(row["found"], True)
        self.assertEqual(Path(row["entry"]), expected)
        self.assertEqual(row["source"], source)

    def test_v3_07_v3_09_all_platforms_remain_explicit_when_missing(self):
        rows = self.platforms()
        for row in rows.values():
            self.assertIs(row["found"], False)
            self.assertEqual(row["source"], "invalid_override")
            self.assertFalse(row.get("entry"))
            self.assertNotIn("authorized", row)
            self.assertNotIn("online", row)

    def test_v3_07_explicit_paths_are_distinct_and_never_launched(self):
        desktop = self.fixture("目录 Desktop/DeepSeek Harness.exe")
        sentinel = self.base / "do-not-run"
        cli = self.fixture("目录 CLI/dsh.cmd", b'@echo should-not-run > "%DUMMY_RUN_MARKER%"\r\n')
        self.probe_env.update(
            HJPOST_BIN_DSH=str(cli), HJPOST_BIN_DSH_DESKTOP=str(desktop), DUMMY_RUN_MARKER=str(sentinel),
        )
        rows = self.platforms()
        self.assert_candidate(rows["dsh"], cli, "override")
        self.assert_candidate(rows["dsh-desktop"], desktop, "override")
        self.assertFalse(sentinel.exists())

    def test_v3_07_absolute_path_order_and_known_user_root(self):
        self.fixture("agy.exe")
        self.fixture("relative bins/agy.exe")
        first = self.fixture("目录 Allowed A/agy.exe")
        second = self.fixture("Allowed B/agy.exe")
        claude = self.fixture("home 中文/.local/bin/claude.exe")
        self.probe_env.pop(override_name("antigravity"))
        self.probe_env.pop(override_name("claude-code"))
        self.probe_env["PATH"] = f';.;relative bins;"{first.parent}";{second.parent}'
        rows = self.platforms()
        self.assert_candidate(rows["antigravity"], first, "path")
        self.assert_candidate(rows["claude-code"], claude, "well_known")
        self.assertIs(rows["claude-desktop"]["found"], False)

    def test_v3_07_dsh_companion_and_independent_workbuddy_cli(self):
        desktop = self.fixture("portable DSH/DeepSeek Harness.exe")
        cli = self.fixture("portable DSH/resources/runtime/cli/bin/dsh.cmd")
        workbuddy = self.fixture("portable WorkBuddy/WorkBuddy.exe")
        partial = self.fixture("portable WorkBuddy/app.asar.unpacked/cli/bin/codebuddy")
        codebuddy = self.fixture("independent code tool/bin/codebuddy")
        self.probe_env.update(
            HJPOST_BIN_DSH_DESKTOP=str(desktop), HJPOST_BIN_WORKBUDDY=str(workbuddy),
            PATH=f"{partial.parent};{codebuddy.parent}",
        )
        self.probe_env.pop(override_name("dsh"))
        self.probe_env.pop(override_name("workbuddy-code"))
        rows = self.platforms()
        self.assert_candidate(rows["dsh"], cli, "companion")
        self.assert_candidate(rows["dsh-desktop"], desktop, "override")
        self.assert_candidate(rows["workbuddy-code"], codebuddy, "path")
        self.assert_candidate(rows["workbuddy"], workbuddy, "override")

    def test_v3_09_invalid_overrides_do_not_try_path_or_guess_desktop(self):
        cli = self.fixture("portable/bin/grok.exe")
        self.fixture("portable/bin/Cursor.exe")
        self.fixture("portable/bin/grok.cmd")
        self.probe_env["PATH"] = str(cli.parent)
        self.probe_env["HJPOST_BIN_GROK_BUILD"] = "portable/bin/grok.exe"
        self.probe_env.pop(override_name("grok-desktop"))
        rows = self.platforms()
        self.assertIs(rows["grok-build"]["found"], False)
        self.assertEqual(rows["grok-build"]["source"], "invalid_override")
        self.assertIs(rows["grok-desktop"]["found"], False)
        self.assertEqual(rows["grok-desktop"]["source"], "not_found")

    def test_v3_07_known_antigravity_root_and_ambiguous_claude_filename(self):
        agy = self.fixture("install metadata/agy/bin/agy.exe")
        desktop = self.fixture("other portable desktop/Claude.exe")
        self.fixture("other portable desktop/resources/app.asar")
        cli = self.fixture("other portable CLI/claude.exe")
        self.probe_env.update(HJPOST_BIN_CLAUDE_DESKTOP=str(desktop),
                              PATH=f"{desktop.parent};{cli.parent}")
        self.probe_env.pop(override_name("antigravity"))
        self.probe_env.pop(override_name("claude-code"))
        rows = self.platforms()
        self.assert_candidate(rows["antigravity"], agy, "well_known")
        self.assert_candidate(rows["claude-code"], cli, "path")
        self.assert_candidate(rows["claude-desktop"], desktop, "override")

    def test_v3_07_cage_cli_only_is_a_distinct_path_candidate(self):
        cli = self.fixture("隔离 Cage 目录/ReSoUrCeS/cAgE.ExE")
        self.probe_env[override_name("claude-cage")] = str(cli)
        self.probe_env.pop(override_name("claude-cage-code"))
        self.probe_env["PATH"] = str(cli.parent)
        rows = self.platforms()
        self.assert_candidate(rows["claude-cage-code"], cli, "path")
        self.assertIs(rows["claude-cage"]["found"], False)
        self.assertEqual(rows["claude-cage"]["source"], "invalid_override")

    def test_v3_07_cage_desktop_only_never_substitutes_for_cli(self):
        desktop = self.fixture("隔离 Cage 目录/Cage.exe")
        self.probe_env.pop(override_name("claude-cage"))
        self.probe_env.pop(override_name("claude-cage-code"))
        self.probe_env["PATH"] = str(desktop.parent)
        rows = self.platforms()
        self.assert_candidate(rows["claude-cage"], desktop, "path")
        self.assertIs(rows["claude-cage-code"]["found"], False)
        self.assertEqual(rows["claude-cage-code"]["source"], "not_found")

    def test_v3_07_cage_discovers_both_roles_through_either_directory(self):
        desktop = self.fixture("便携 Cage 目录/CAGE.exe")
        cli = self.fixture("便携 Cage 目录/resources/cage.exe")
        self.probe_env.pop(override_name("claude-cage"))
        self.probe_env.pop(override_name("claude-cage-code"))
        cases = (
            (f"{cli.parent};{desktop.parent}", "path", "path"),
            (str(cli.parent), "companion", "path"),
            (str(desktop.parent), "path", "companion"),
        )
        for search, desktop_source, cli_source in cases:
            with self.subTest(desktop=desktop_source, cli=cli_source):
                self.probe_env["PATH"] = search
                rows = self.platforms()
                self.assert_candidate(rows["claude-cage"], desktop, desktop_source)
                self.assert_candidate(rows["claude-cage-code"], cli, cli_source)

    def test_v3_09_cage_overrides_cannot_swap_roles_and_block_fallback(self):
        desktop = self.fixture("便携 Cage 目录/Cage.exe")
        cli = self.fixture("便携 Cage 目录/resources/cage.exe")
        self.probe_env["PATH"] = f"{cli.parent};{desktop.parent}"
        self.probe_env[override_name("claude-cage")] = str(desktop)
        self.probe_env[override_name("claude-cage-code")] = str(cli)
        rows = self.platforms()
        self.assert_candidate(rows["claude-cage"], desktop, "override")
        self.assert_candidate(rows["claude-cage-code"], cli, "override")

        self.probe_env[override_name("claude-cage")] = str(cli)
        self.probe_env[override_name("claude-cage-code")] = str(desktop)
        rows = self.platforms()
        for platform in ("claude-cage", "claude-cage-code"):
            self.assertIs(rows[platform]["found"], False)
            self.assertEqual(rows[platform]["source"], "invalid_override")

        self.probe_env[override_name("claude-cage")] = str(desktop)
        self.probe_env[override_name("claude-cage-code")] = "resources/cage.exe"
        rows = self.platforms()
        self.assert_candidate(rows["claude-cage"], desktop, "override")
        self.assertIs(rows["claude-cage-code"]["found"], False)
        self.assertEqual(rows["claude-cage-code"]["source"], "invalid_override")

    def test_v3_07_zcode_bundled_cli_is_distinct_and_reports_missing_provider_layout(self):
        desktop = self.fixture("便携 ZCode 目录/ZCode.exe")
        cli = self.fixture("便携 ZCode 目录/resources/glm/zcode.cjs")
        self.fixture("便携 ZCode 目录/resources/glm/glm/provider/zcode-builtin.json", b"{}")
        self.probe_env.pop(override_name("zcode"))
        self.probe_env.pop(override_name("zcode-cli"))
        self.probe_env["PATH"] = str(desktop.parent)
        rows = self.platforms()
        self.assert_candidate(rows["zcode"], desktop, "path")
        self.assert_candidate(rows["zcode-cli"], cli, "companion")
        self.assertEqual(rows["zcode-cli"]["warning"], "zcode_provider_layout_unverified")
        self.assertNotIn("warning", rows["zcode"])

        self.fixture("便携 ZCode 目录/resources/glm/provider/zcode-builtin.json", b"{}")
        rows = self.platforms()
        self.assert_candidate(rows["zcode-cli"], cli, "companion")
        self.assertNotIn("warning", rows["zcode-cli"])

    def test_v3_07_zcode_cli_on_path_does_not_identify_desktop(self):
        cli = self.fixture("独立 ZCode 工具/zcode.cjs")
        self.probe_env[override_name("zcode")] = str(cli)
        self.probe_env.pop(override_name("zcode-cli"))
        self.probe_env["PATH"] = str(cli.parent)
        rows = self.platforms()
        self.assert_candidate(rows["zcode-cli"], cli, "path")
        self.assertIs(rows["zcode"]["found"], False)
        self.assertEqual(rows["zcode"]["source"], "invalid_override")

    def test_v3_07_zcode_desktop_only_does_not_supply_cli(self):
        desktop = self.fixture("独立 ZCode 桌面/ZCode.exe")
        self.probe_env.pop(override_name("zcode"))
        self.probe_env.pop(override_name("zcode-cli"))
        self.probe_env["PATH"] = str(desktop.parent)
        rows = self.platforms()
        self.assert_candidate(rows["zcode"], desktop, "path")
        self.assertIs(rows["zcode-cli"]["found"], False)
        self.assertEqual(rows["zcode-cli"]["source"], "not_found")

    def test_v3_09_zcode_cli_override_requires_exact_absolute_existing_script(self):
        desktop = self.fixture("便携 ZCode 目录/ZCode.exe")
        direct = self.fixture("独立 ZCode 工具/zcode.cjs")
        self.fixture("便携 ZCode 目录/resources/glm/zcode.cjs")
        other_script = self.fixture("独立 ZCode 工具/launcher.cjs")
        missing = self.base / "absent" / "zcode.cjs"
        not_a_file = self.base / "directory" / "zcode.cjs"
        not_a_file.mkdir(parents=True)
        self.probe_env["PATH"] = f"{direct.parent};{desktop.parent}"
        self.probe_env[override_name("zcode")] = str(desktop)
        self.probe_env[override_name("zcode-cli")] = str(direct)
        rows = self.platforms()
        self.assert_candidate(rows["zcode"], desktop, "override")
        self.assert_candidate(rows["zcode-cli"], direct, "override")

        for invalid in (desktop, other_script, missing, not_a_file, "relative/zcode.cjs"):
            with self.subTest(entry=invalid):
                self.probe_env[override_name("zcode-cli")] = str(invalid)
                rows = self.platforms()
                self.assert_candidate(rows["zcode"], desktop, "override")
                self.assertIs(rows["zcode-cli"]["found"], False)
                self.assertEqual(rows["zcode-cli"]["source"], "invalid_override")
                self.assertNotIn("warning", rows["zcode-cli"])
