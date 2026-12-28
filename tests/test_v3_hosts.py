"""V3-01, V3-04 and V3-09 host-origin metadata through the local hjpost binary."""

from contextlib import closing
import shutil
import sqlite3

from v2_fixture import V2Case, thread_id, thread_row


class HostMetadataTests(V2Case):
    fixture_dir = "../v3/identity"

    def roster(self):
        return {row["thread_id"]: row for row in self.run_post("roster")["threads"]}

    def test_v3_01_v3_09_source_evidence_marks_only_explicit_cli(self):
        self.init()
        duplicate_title = "Project Duplicate title"
        cli = thread_row(1, self.workspace, duplicate_title, source="cli")
        ambiguous = thread_row(2, self.workspace, duplicate_title, source="vscode")
        ambiguous["originator"] = "codex_cli_rs"
        server = thread_row(3, self.workspace, duplicate_title, source="appServer")
        self.set_threads([cli, ambiguous, server])
        self.run_post("discover")

        rows = self.roster()
        self.assertEqual({n: rows[thread_id(n)].get("kind") for n in (1, 2, 3)},
                         {1: "cli", 2: "unknown", 3: "unknown"})
        for row, expected_source in zip((rows[thread_id(n)] for n in (1, 2, 3)),
                                        ("cli", "vscode", "appServer"), strict=True):
            self.assertEqual((row["platform"], row["source"], row["title"], row["present"]),
                             ("codex", expected_source, duplicate_title, True))
            self.assertEqual(row["state"], "awaiting_authorization")

    def test_v3_04_managed_origin_follows_uuid_through_roster_changes(self):
        self.init()
        managed_id, other_id = thread_id(1), thread_id(2)
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            database.execute("INSERT INTO managed_hosts VALUES (?, ?, ?, ?, ?)",
                             (managed_id, "codex", "cli", "Project 中文", 1))
        self.assertEqual(self.run_post("roster")["threads"], [])

        managed = thread_row(1, self.workspace, "Project 中文", source="appServer")
        other = thread_row(2, self.workspace, "Project 中文", source="appServer")
        self.set_threads([other, managed])
        self.run_post("discover")
        rows = self.roster()
        self.assertEqual((rows[managed_id]["kind"], rows[other_id]["kind"]), ("cli", "unknown"))
        for target in (managed_id, other_id):
            self.run_post("whoami", thread=target, ok=False)

        self.set_threads([other])
        self.run_post("discover")
        rows = self.roster()
        self.assertEqual((rows[managed_id]["kind"], rows[managed_id]["present"]), ("cli", False))
        self.assertEqual(rows[other_id]["kind"], "unknown")

        renamed = thread_row(1, self.workspace, "Project Renamed", source="vscode")
        self.set_threads([renamed, other])
        self.run_post("discover")
        rows = self.roster()
        self.assertEqual((rows[managed_id]["kind"], rows[managed_id]["source"],
                          rows[managed_id]["title"], rows[managed_id]["present"]),
                         ("cli", "vscode", "Project Renamed", True))
        self.assertEqual(rows[other_id]["kind"], "unknown")

    def test_v3_01_record_uses_exact_thread_and_preserves_creation_time(self):
        # Give the actual runtime a narrow test entry point for the otherwise internal registrar.
        install = self.base / "test installation"
        modules = install / "lua"
        modules.mkdir(parents=True)
        for name in ("common.lua", "hosts.lua"):
            shutil.copy2(self.exe.parent / "lua" / name, modules)
        program = install / self.exe.name
        shutil.copy2(self.exe, program)
        self.exe = program
        (modules / "main.lua").write_text(
            '''local C = require("common")
local H = require("hosts")
return function(args)
    if args[1] == "init" then
        C.tx(function()
            H.install()
            hj.sql("PRAGMA user_version = 3")
        end)
    elseif args[1] == "record" then H.record(args[2], args[3], args[4], args[5])
    else error("unknown_command", 0) end
    return {}
end
''',
            encoding="utf-8",
        )
        self.run_post("init")
        target = thread_id(1)
        self.run_post("record", target, "codex", "cli", "Project 合成")
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            database.execute("UPDATE managed_hosts SET created = ? WHERE thread_id = ?", (1, target))
        self.run_post("record", target, "codex", "cli", "Project Renamed")
        self.run_post("record", target, "codex", "gui", "Project Forged", ok=False)
        self.run_post("record", "synthetic-invalid-id", "codex", "cli", "Project Forged", ok=False)
        self.run_post("record", thread_id(2), "codex", "cli", "Project\nForged", ok=False)
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database:
            rows = database.execute("SELECT * FROM managed_hosts").fetchall()
        self.assertEqual(rows, [(target, "codex", "cli", "Project Renamed", 1)])
