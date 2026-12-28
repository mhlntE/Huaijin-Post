"""Black-box runtime checks. Pass a built hjpost executable as the only argument."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


EXE_ARG = os.environ.get("HJPOST_TEST_EXE")
if __name__ == "__main__" and not EXE_ARG and len(sys.argv) == 2:
    EXE_ARG = sys.argv.pop()
EXE = Path(EXE_ARG).resolve(strict=True) if EXE_ARG else None
WORK = Path(__file__).resolve().parents[1] / ".local" / "v4" / "clilab" / "runtime"
WORK.mkdir(parents=True, exist_ok=True)

MAIN = """
return function(args)
    local operator = args[1] == "--operator"
    if operator then table.remove(args, 1) end
    local cmd = args[1]
    if cmd == "init" then
        hj.sql("BEGIN IMMEDIATE")
        hj.sql("CREATE TABLE IF NOT EXISTS sample(key TEXT PRIMARY KEY, value TEXT)")
        hj.sql("PRAGMA user_version=" .. hj.schema_version)
        hj.sql("COMMIT")
        return {home = hj.home, source = hj.home_source}
    elseif cmd == "upgrade" then
        if not operator or args[2] == "reject" then error("operator_mismatch", 0) end
        hj.lock()
        if args[2] == "noop" then return {schema = hj.schema_version, changed = false} end
        local versions = hj.sql("PRAGMA user_version")
        if versions[1].user_version == hj.schema_version then
            return {schema = hj.schema_version, changed = false}
        end
        hj.sql("BEGIN IMMEDIATE")
        hj.sql("CREATE TABLE migrated(ref TEXT PRIMARY KEY)")
        hj.sql("PRAGMA user_version=" .. hj.schema_version)
        if args[2] == "rollback" then error("upgrade_failed", 0) end
        hj.sql("COMMIT")
        return {schema = hj.schema_version, changed = true}
    elseif cmd == "platforms" then
        local result = {database_open = hj.database_open}
        if hj.database_open then
            if args[2] == "try-write" then
                hj.sql("INSERT INTO sample VALUES (?, ?)", "platforms-pending", "must-not-commit")
            end
            result.rows = hj.array(hj.sql("SELECT * FROM sample ORDER BY key"))
        end
        return result
    elseif cmd == "adapter-surface" then
        return {available = type(hj.client_run) == "function" and type(hj.mcp_read) == "function"
            and type(hj.mcp_mode) == "function"}
    elseif cmd == "mcp" then
        if args[2] == "fail-before" then error("fixture_before", 0) end
        if args[2] == "no-mode" then return {unexpected = true} end
        hj.mcp_mode()
        hj.mcp_mode()
        if args[2] == "transaction" then
            hj.sql("BEGIN IMMEDIATE")
            hj.sql("INSERT INTO sample VALUES (?, ?)", "mcp-pending", "uncommitted")
            return
        end
        hj.emit(hj.json({jsonrpc = "2.0", id = 1, result = {ready = true}}))
        if args[2] == "fail-after" then error("fixture_after", 0) end
        return
    elseif cmd == "mcp-denied" then
        hj.mcp_mode()
        return {}
    elseif cmd == "session-surface" then
        return {available = type(hj.session_open) == "function" and type(hj.session_write) == "function"
            and type(hj.session_read) == "function" and type(hj.session_close) == "function"
            and type(hj.terminal_read) == "function" and type(hj.emit) == "function"}
    elseif cmd == "help" or cmd == "version" then
        return {source = hj.home_source, help = cmd}
    elseif cmd == "path" then
        return {home = hj.home, source = hj.home_source, title = args[2], thread = hj.thread_id}
    elseif cmd == "insert" then
        hj.sql("BEGIN IMMEDIATE")
        local rows, changed = hj.sql("INSERT INTO sample VALUES (?, ?)", args[2], args[3])
        hj.sql("COMMIT")
        return {rows = rows, changed = changed}
    elseif cmd == "read" then
        return {rows = hj.array(hj.sql("SELECT * FROM sample ORDER BY key"))}
    elseif cmd == "lock" then
        hj.lock()
        hj.sql("INSERT INTO sample VALUES (?, ?)", "lock-ready", "committed")
        hj.sql("BEGIN IMMEDIATE")
        hj.sql("INSERT INTO sample VALUES (?, ?)", "not-committed", "pending")
        while not hj.stopping() do hj.sleep(50) end
        hj.sql("ROLLBACK")
        return {stopped = true}
    elseif cmd == "try-lock" then
        hj.lock()
        return {acquired = true}
    elseif cmd == "forget-commit" then
        hj.sql("BEGIN IMMEDIATE")
        hj.sql("INSERT INTO sample VALUES (?, ?)", "forgotten", "pending")
        return {}
    elseif cmd == "sandbox" then
        local ok = pcall(require, "../outside")
        local suffix = pcall(require, "cli" .. string.char(0) .. "suffix")
        local seal = require("common")
        return {blocked = io == nil and os == nil and debug == nil and loadfile == nil
            and dofile == nil and load == nil and package == nil and print == nil and not ok and not suffix,
            seal = seal, hosts = require("hosts"), cli = require("cli"),
            bridge = require("bridge"), provider = require("provider"),
            station = require("station"), mcp = require("mcp"),
            random = hj.random(), now = hj.now()}
    elseif cmd == "json" then
        return {value = hj.decode(args[2]), empty = hj.array()}
    elseif cmd == "json-stress" then
        local cases = 0
        local text = string.char(229, 144, 136, 230, 136, 144)
        local invalid = {
            '[1,]', 'nullx', '01', '1e+', '[false,,true]',
            string.char(34, 0xc0, 0x80, 34),
            string.char(34, 0xed, 0xa0, 0x80, 34),
            string.rep('[', 65) .. '0' .. string.rep(']', 65),
        }
        for i = 1, 480 do
            if i % 2 == 0 then
                local encoded = hj.json({index = i, nested = {text, hj.null, false}})
                local recovered = hj.decode(encoded)
                assert(recovered.index == i and recovered.nested[1] == text and
                    recovered.nested[2] == hj.null and recovered.nested[3] == false)
            else
                assert(not pcall(hj.decode, invalid[1 + (i // 2) % #invalid]))
            end
            cases = cases + 1
        end
        return {cases = cases, large = string.rep(text, 8000), array = hj.array(), null = hj.null}
    elseif cmd == "sql-two" then
        hj.sql("INSERT INTO sample VALUES ('leak','leak'); SELECT 1")
        return {}
    elseif cmd == "sql-named" then
        hj.sql("SELECT :named", 7)
        return {}
    elseif cmd == "sql-attach" then
        hj.sql("ATTACH DATABASE ? AS outside", args[2])
        return {}
    elseif cmd == "sql-bad" then
        hj.sql("unknown_private_test_text")
        return {}
    elseif cmd == "script-bad" then
        error("test_failure", 0)
    end
    error("unknown_command", 0)
end
"""


@unittest.skipUnless(EXE, "provide a built hjpost executable")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(dir=WORK, prefix="runtime-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.program_dir = self.root / "test app 中文"
        self.program_dir.mkdir()
        self.program = self.program_dir / EXE.name
        shutil.copy2(EXE, self.program)
        modules = self.program_dir / "lua"
        modules.mkdir()
        (modules / "main.lua").write_text(MAIN, encoding="utf-8")
        (modules / "common.lua").write_text("return 'bundled'", encoding="utf-8")
        (modules / "hosts.lua").write_text("return 'bundled hosts'", encoding="utf-8")
        (modules / "cli.lua").write_text("return 'bundled CLI'", encoding="utf-8")
        for module in ("bridge", "provider", "station", "mcp"):
            (modules / f"{module}.lua").write_text(f"return 'bundled {module}'", encoding="utf-8")
        self.other_dir = self.root / "other origin"
        (self.other_dir / "lua").mkdir(parents=True)
        (self.other_dir / "lua" / "main.lua").write_text("error('cwd_hijack',0)", encoding="utf-8")
        (self.other_dir / "common.lua").write_text("return 'external'", encoding="utf-8")
        (self.other_dir / "outside.lua").write_text("return 'external'", encoding="utf-8")
        self.home = self.root / "mailbox 中文"
        self.env = os.environ.copy()
        self.env.pop("HJPOST_HOME", None)
        self.env["CODEX_THREAD_ID"] = "example-thread"
        self.env["LUA_PATH"] = str(self.other_dir / "?.lua")
        for option in ("TEMP", "TMP", "TMPDIR"):
            self.env[option] = str(self.root)

    def invocation(self, *args, home=True):
        prefix = [str(self.program)]
        if home:
            prefix.extend(["--home", str(self.home)])
        return prefix + list(args)

    def run_cli(self, *args, home=True, code=0):
        process = subprocess.run(
            self.invocation(*args, home=home), env=self.env, cwd=self.other_dir,
            capture_output=True, timeout=15, check=False,
        )
        lines = process.stdout.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1, (process.returncode, process.stdout, process.stderr))
        result = json.loads(lines[0])
        self.assertEqual(process.returncode, code, result)
        self.assertEqual(result["ok"], code == 0, result)
        return result

    def test_path_and_sandbox(self):
        result = self.run_cli("help")
        self.assertEqual(result["source"], "explicit")
        self.assertFalse(self.home.exists())
        self.run_cli("path", code=1)
        self.assertFalse(self.home.exists())
        self.env["HJPOST_HOME"] = str(self.root / "environment")
        self.run_cli("init")
        result = self.run_cli("path", "合成值 空格")
        self.assertEqual(result["home"], str(self.home))
        self.assertEqual(result["title"], "合成值 空格")
        self.assertEqual(result["thread"], "example-thread")
        self.assertFalse(Path(self.env["HJPOST_HOME"]).exists())
        environment_home = Path(self.env["HJPOST_HOME"])
        env_result = self.run_cli("init", home=False)
        self.assertEqual(env_result["source"], "environment")
        self.assertTrue((environment_home / "post.sqlite3").is_file())
        self.env["HJPOST_HOME"] = "relative-invalid"
        self.assertEqual(self.run_cli("help", home=False, code=1)["error"], "invalid_home")
        self.env.pop("HJPOST_HOME")
        self.assertEqual(self.run_cli("--version", home=False)["source"], "default")
        self.assertFalse((self.program_dir / "data").exists())
        result = self.run_cli("sandbox")
        self.assertTrue(result["blocked"])
        self.assertEqual(result["seal"], "bundled")
        self.assertEqual(result["hosts"], "bundled hosts")
        self.assertEqual(result["cli"], "bundled CLI")
        for module in ("bridge", "provider", "station", "mcp"):
            self.assertEqual(result[module], f"bundled {module}")
        self.assertRegex(result["random"], "^[0-9a-f]{32}$")
        self.assertGreater(result["now"], 1_700_000_000_000)

    def test_schema_preview_uses_literal_home_path(self):
        self.home = self.root / "mailbox #%2F 中文"
        self.run_cli("init")
        self.assertEqual(self.run_cli("read")["rows"], [])
        self.assertTrue((self.home / "post.sqlite3").is_file())
    def test_transactions_errors_and_json(self):
        self.run_cli("init")
        first = self.run_cli("insert", "first", "quote ' here")
        self.assertEqual(first["changed"], 1)
        self.assertEqual(first["rows"], [])
        self.assertEqual(self.run_cli("forget-commit", code=1)["error"], "transaction_open")
        self.assertEqual(self.run_cli("sql-two", code=1)["error"], "sql_multiple_statements")
        self.assertEqual(self.run_cli("sql-named", code=1)["error"], "sql_parameters")
        self.assertEqual(self.run_cli("sql-bad", code=1)["error"], "sql_error")
        outside = self.root / "outside.sqlite3"
        self.assertEqual(self.run_cli("sql-attach", str(outside), code=1)["error"], "sql_denied")
        self.assertFalse(outside.exists())
        self.assertEqual(self.run_cli("script-bad", code=1)["error"], "test_failure")
        self.assertEqual(self.run_cli("read")["rows"], [{"key": "first", "value": "quote ' here"}])
        sample = {"empty": [], "nulls": [None, None], "text": "🎯\x00", "max": 9223372036854775807}
        result = self.run_cli("json", json.dumps(sample))
        self.assertEqual(result["value"], sample)
        self.assertEqual(result["empty"], [])
        invalid = ('[1,]', 'nullx', '1e+', '{"x":1,"x":2}', '"\\ud800"', '01')
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertEqual(self.run_cli("json", payload, code=1)["error"], "invalid_json")

    def test_json_edge_cases(self):
        self.run_cli("init")
        output = self.run_cli("json-stress")
        self.assertEqual(output["cases"], 480)
        self.assertEqual(output["large"], "合成" * 8000)
        self.assertEqual(output["array"], [])
        self.assertEqual(output["null"], None)

    def seed_legacy_database(self, journal_mode="delete", *, version=2):
        self.home.mkdir()
        source = self.home / "post.sqlite3"
        with closing(sqlite3.connect(source)) as database, database:
            database.execute(f"PRAGMA journal_mode={journal_mode}")
            database.execute("CREATE TABLE sample(key TEXT PRIMARY KEY, value TEXT)")
            database.execute("INSERT INTO sample VALUES ('legacy', 'committed')")
            database.execute(f"PRAGMA user_version={version}")
        return source

    def test_legacy_requires_explicit_upgrade(self):
        for version in (2, 3):
            with self.subTest(version=version):
                self.home = self.root / f"legacy {version}"
                source = self.seed_legacy_database(version=version)
                before = source.read_bytes()
                files_before = {file.name for file in self.home.iterdir()}
                for command in ("read", "init", "try-lock"):
                    with self.subTest(command=command):
                        self.assertEqual(self.run_cli(command, code=1)["error"], "upgrade_required")
                self.assertEqual(self.run_cli("--operator", "read", code=1)["error"], "upgrade_required")
                self.assertEqual(self.run_cli("upgrade", code=1)["error"], "operator_required")
                self.assertEqual(source.read_bytes(), before)
                self.assertEqual({file.name for file in self.home.iterdir()}, files_before)

    def test_closed_legacy_wal_is_rejected_without_sidecars(self):
        source = self.seed_legacy_database("wal")
        before = {file.name: file.read_bytes() for file in self.home.iterdir()}
        self.assertEqual(set(before), {source.name})
        self.assertEqual(self.run_cli("read", code=1)["error"], "upgrade_required")
        self.assertEqual({file.name for file in self.home.iterdir()}, set(before))
        self.assertEqual(source.read_bytes(), before[source.name])
    def test_live_version_is_read_from_wal(self):
        source = self.seed_legacy_database("wal")
        before = source.read_bytes()
        with closing(sqlite3.connect(source)) as live:
            live.execute("PRAGMA wal_autocheckpoint=0")
            live.execute("INSERT INTO sample VALUES ('recent', 'committed in WAL')")
            live.execute("PRAGMA user_version=4")
            live.commit()
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(self.run_cli("read")["rows"], [
                {"key": "legacy", "value": "committed"},
                {"key": "recent", "value": "committed in WAL"},
            ])

    def test_legacy_upgrade_persistence_and_idempotency(self):
        for version in (2, 3):
            with self.subTest(version=version):
                self.home = self.root / f"legacy {version}"
                source = self.seed_legacy_database(version=version)
                before = source.read_bytes()
                self.assertEqual(self.run_cli("--operator", "upgrade", "reject", code=1)["error"],
                                 "operator_mismatch")
                self.assertEqual(source.read_bytes(), before)
                self.assertEqual(self.run_cli("--operator", "upgrade", "rollback", code=1)["error"],
                                 "upgrade_failed")
                self.assertEqual(source.read_bytes(), before)
                self.assertEqual(self.run_cli("--operator", "upgrade", "noop", code=1)["error"],
                                 "upgrade_incomplete")
                self.assertEqual(source.read_bytes(), before)
                self.assertFalse((self.home / "post.sqlite3-wal").exists())
                self.assertEqual(self.run_cli("--operator", "upgrade"), {"ok": True, "schema": 4, "changed": True})
                after = source.read_bytes()
                self.assertEqual(self.run_cli("--operator", "upgrade"), {"ok": True, "schema": 4, "changed": False})
                self.assertEqual(source.read_bytes(), after)
                self.assertEqual(self.run_cli("read")["rows"], [{"key": "legacy", "value": "committed"}])

    def test_platforms_can_list_without_creating_a_database(self):
        self.assertEqual(self.run_cli("platforms", code=1)["error"], "operator_required")
        self.assertIs(self.run_cli("--operator", "platforms")["database_open"], False)
        self.assertFalse(self.home.exists())
        self.home.mkdir()
        self.assertIs(self.run_cli("--operator", "platforms")["database_open"], False)
        self.assertEqual(list(self.home.iterdir()), [])
        stale_wal = self.home / "post.sqlite3-wal"
        stale_wal.write_bytes(b"synthetic orphan WAL")
        self.assertEqual(self.run_cli("--operator", "platforms", code=1)["error"], "database_unavailable")
        self.assertEqual(list(self.home.iterdir()), [stale_wal])

    def test_platforms_reads_existing_configuration_without_writing(self):
        source = self.seed_legacy_database(version=4)
        before = {file.name: file.read_bytes() for file in self.home.iterdir()}
        info = self.run_cli("--operator", "platforms")
        self.assertIs(info.get("database_open"), True)
        self.assertEqual(info["rows"], [{"key": "legacy", "value": "committed"}])
        self.assertEqual(self.run_cli("--operator", "platforms", "try-write", code=1)["error"], "sql_error")
        self.assertEqual({file.name: file.read_bytes() for file in self.home.iterdir()}, before)
        with closing(sqlite3.connect(source)) as database:
            self.assertEqual(database.execute("PRAGMA journal_mode").fetchone(), ("delete",))

    def test_platforms_refuses_malformed_and_old_configuration(self):
        for version in (2, 3):
            with self.subTest(version=version):
                self.home = self.root / f"platforms legacy {version}"
                source = self.seed_legacy_database(version=version)
                before = source.read_bytes()
                self.assertEqual(self.run_cli("--operator", "platforms", code=1)["error"], "upgrade_required")
                self.assertEqual({file.name for file in self.home.iterdir()}, {source.name})
                self.assertEqual(source.read_bytes(), before)
        self.home = self.root / "empty configuration file"
        self.home.mkdir()
        source = self.home / "post.sqlite3"
        source.touch()
        self.assertEqual(self.run_cli("--operator", "platforms", code=1)["error"], "schema_incompatible")
        self.assertEqual(source.read_bytes(), b"")

    def test_adapter_registration(self):
        self.run_cli("init")
        self.assertTrue(self.run_cli("adapter-surface")["available"])

    def run_protocol(self, *args, code=0, error=None):
        process = subprocess.run(
            self.invocation(*args), env=self.env, cwd=self.other_dir,
            capture_output=True, timeout=15, check=False,
        )
        self.assertEqual(process.returncode, code, (process.stdout, process.stderr))
        if error is None:
            self.assertEqual(process.stderr, b"")
        else:
            self.assertTrue(process.stderr, (process.stdout, process.stderr))
            self.assertEqual(json.loads(process.stderr), {"ok": False, "error": error})
        return [json.loads(line) for line in process.stdout.splitlines()]

    def test_mcp_stdout_contains_only_emitted_protocol(self):
        self.run_cli("init")
        expected = [{"jsonrpc": "2.0", "id": 1, "result": {"ready": True}}]
        self.assertEqual(self.run_protocol("--operator", "mcp"), expected)
        self.assertEqual(
            self.run_protocol("--operator", "mcp", "fail-after", code=1, error="fixture_after"), expected,
        )
        self.assertEqual(self.run_protocol(
            "--operator", "mcp", "transaction", code=1, error="transaction_open",
        ), [])
        self.assertEqual(self.run_cli("read")["rows"], [])

    def test_mcp_startup_and_opt_in_errors_are_protocol_clean(self):
        self.assertEqual(
            self.run_protocol("--operator", "mcp", code=1, error="database_unavailable"), [],
        )
        self.run_cli("init")
        self.assertEqual(self.run_cli("mcp", code=1)["error"], "operator_required")
        self.assertEqual(self.run_protocol(
            "--operator", "mcp", "fail-before", code=1, error="fixture_before",
        ), [])
        self.assertEqual(self.run_protocol(
            "--operator", "mcp", "no-mode", code=1, error="mcp_mode_required",
        ), [])
        self.assertEqual(self.run_cli("mcp-denied", code=1)["error"], "mcp_mode_denied")

    def test_session_registration(self):
        self.run_cli("init")
        self.assertTrue(self.run_cli("session-surface")["available"])

    def test_incompatible_database_is_not_changed(self):
        self.home.mkdir()
        source = self.home / "post.sqlite3"
        with closing(sqlite3.connect(source)) as existing, existing:
            existing.execute("CREATE TABLE baseline(n INTEGER)")
            existing.execute("INSERT INTO baseline VALUES (7)")
            existing.execute("PRAGMA user_version=99")
        before = source.read_bytes()
        self.assertEqual(self.run_cli("init", code=1)["error"], "schema_incompatible")
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse((self.home / "post.sqlite3-wal").exists())
    def test_crash_recovery_and_process_lock(self):
        self.run_cli("init")
        child = subprocess.Popen(
            self.invocation("lock"), cwd=self.other_dir, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            with closing(sqlite3.connect(self.home / "post.sqlite3", timeout=1)) as database:
                deadline = time.monotonic() + 10
                while not database.execute("SELECT 1 FROM sample WHERE key='lock-ready'").fetchone():
                    self.assertIsNone(child.poll())
                    self.assertLess(time.monotonic(), deadline, "lock holder readiness")
                    time.sleep(0.05)
            self.assertEqual(self.run_cli("try-lock", code=1)["error"], "already_running")
            self.assertEqual(self.run_cli("--operator", "upgrade", code=1)["error"], "already_running")
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=5)
        self.assertTrue(self.run_cli("try-lock")["acquired"])
        self.assertEqual(self.run_cli("read")["rows"], [{"key": "lock-ready", "value": "committed"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
