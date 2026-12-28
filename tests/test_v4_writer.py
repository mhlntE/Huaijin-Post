"""Exercise the packaged C runtime with isolated Lua and SQLite fixtures."""

from contextlib import ExitStack, closing, contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import sqlite3
import subprocess
import tempfile
from threading import Thread
import unittest


MAIN = r'''
return function(args)
    if args[1] == "--operator" then table.remove(args, 1) end
    local command, key = args[1], args[2]
    if command == "version" then
        return { schema = hj.schema_version }
    elseif command == "platforms" then
        return { opened = hj.database_open }
    elseif command == "read" then
        hj.sql("BEGIN DEFERRED")
        local rows = hj.sql("SELECT key, value FROM sample ORDER BY key")
        hj.sql("COMMIT")
        return { rows = rows }
    elseif command == "snapshot" then
        hj.sql("BEGIN DEFERRED TRANSACTION")
        hj.sql("SELECT * FROM sample")
        local ok, reason = pcall(hj.sql, "INSERT INTO sample VALUES (?, 'wrong')", key)
        hj.sql("ROLLBACK")
        return { accepted = ok, reason = reason }
    elseif command == "snapshot-held" then
        hj.sql("BEGIN")
        local before = hj.sql("SELECT count(*) AS n FROM sample")[1].n
        hj.emit(hj.json({barrier = "snapshot"}))
        hj.sleep(1200)
        local after = hj.sql("SELECT count(*) AS n FROM sample")[1].n
        hj.sql("COMMIT")
        return { before = before, after = after }
    elseif command == "write" then
        hj.emit(hj.json({barrier = "started"}))
        local _, changed = hj.sql("INSERT INTO sample VALUES (?, 'written')", key)
        return { changed = changed }
    elseif command == "hold" then
        hj.sql("BEGIN /* write admission */ IMMEDIATE TRANSACTION")
        hj.sql("INSERT INTO sample VALUES (?, 'uncommitted')", key)
        hj.emit(hj.json({barrier = "holding"}))
        hj.sleep(20000)
        hj.sql("ROLLBACK")
        return {}
    elseif command == "rollback" or command == "automatic-rollback" then
        hj.sql("BEGIN IMMEDIATE")
        hj.sql("INSERT INTO sample VALUES (?, 'uncommitted')", key)
        if command == "automatic-rollback" then
            assert(not pcall(hj.sql, "INSERT OR ROLLBACK INTO sample VALUES ('seed', 'duplicate')"))
        else
            hj.sql("ROLLBACK")
        end
        hj.emit(hj.json({barrier = "released"}))
        hj.sleep(20000)
        return {}
    elseif command == "binding-failure" then
        assert(not pcall(hj.sql, "INSERT INTO sample VALUES (?, ?)"))
        return {}
    elseif command == "guarded" then
        hj.sql("BEGIN IMMEDIATE")
        local ok, reason = pcall(hj.rpc, "deliberately-relative", "thread/list", {})
        hj.sql("ROLLBACK")
        return { accepted = ok, reason = reason }
    end
    error("unexpected_fixture_command", 0)
end
'''


@contextmanager
def file_lock(path):
    with path.open("a+b") as file:
        file.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.lockf(file, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0, os.SEEK_SET)
            try:
                yield
            finally:
                fcntl.lockf(file, fcntl.LOCK_UN, 1, 0, os.SEEK_SET)


class WriterTests(unittest.TestCase):
    def setUp(self):
        project = Path(__file__).resolve().parents[1]
        configured = os.environ.get("HJPOST_TEST_EXE")
        if not configured:
            self.skipTest("provide HJPOST_TEST_EXE")
        work = project / ".local" / "v4" / "health"
        work.mkdir(parents=True, exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=work, prefix="writer-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        source = Path(configured).resolve(strict=True)
        self.program = self.root / source.name
        shutil.copy2(source, self.program)
        modules = self.root / "lua"
        modules.mkdir()
        (modules / "main.lua").write_text(MAIN, encoding="utf-8")
        self.env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR", "PATH") if name in os.environ}
        self.env.update({name: str(self.root) for name in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE")})
        self.home = self.root / "mailbox with spaces"
        self.version = self.run_cli("version")["schema"]
        self.make_home(self.home)

    def make_home(self, home):
        home.mkdir()
        with closing(sqlite3.connect(home / "post.sqlite3")) as db:
            db.executescript(f"""
                PRAGMA journal_mode=WAL;
                PRAGMA user_version={self.version};
                CREATE TABLE sample(key TEXT PRIMARY KEY, value TEXT);
                INSERT INTO sample VALUES ('seed', 'original');
            """)

    def invocation(self, args, home):
        return [str(self.program), "--home", str(home or self.home), *args]

    def run_cli(self, *args, home=None, timeout=9):
        completed = subprocess.run(self.invocation(args, home), cwd=self.root, env=self.env,
                                   capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        return json.loads(completed.stdout.splitlines()[-1])

    @contextmanager
    def running(self, *args, started):
        with subprocess.Popen(self.invocation(args, None), cwd=self.root, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8") as process:
            first = Queue()
            thread = Thread(target=lambda: first.put(process.stdout.readline().strip()), daemon=True)
            thread.start()
            try:
                try:
                    observed = first.get(timeout=8)
                except Empty:
                    self.fail(f"child did not reach {started!r}")
                self.assertEqual(json.loads(observed), {"barrier": started})
                yield process
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)
                thread.join(timeout=5)

    def keys(self):
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as db:
            return [row[0] for row in db.execute("SELECT key FROM sample ORDER BY key")]

    def test_os_lock_applies_to_implicit_write_only_in_this_home(self):
        other = self.root / "independent home"
        self.make_home(other)
        with file_lock(self.home / "writer.lock"):
            self.assertEqual(self.run_cli("read", timeout=3)["rows"], [{"key": "seed", "value": "original"}])
            self.assertEqual(self.run_cli("write", "other", home=other, timeout=3)["changed"], 1)
            self.assertEqual(self.run_cli("write", "timeout"), {"ok": False, "error": "database_busy"})
        self.assertEqual(self.keys(), ["seed"])
        self.assertEqual(self.run_cli("write", "later")["changed"], 1)

    def test_explicit_write_holds_lock_and_crash_releases_uncommitted_write(self):
        writer_path = self.home / "writer.lock"
        with self.running("hold", "crashed", started="holding"):
            with self.assertRaises(OSError):
                with file_lock(writer_path):
                    pass
            self.assertEqual(self.keys(), ["seed"])
        with file_lock(writer_path):
            pass
        self.assertEqual(self.run_cli("write", "after")["changed"], 1)
        self.assertEqual(self.keys(), ["after", "seed"])

    def test_writer_waits_for_release_and_commits_once(self):
        with ExitStack() as stack:
            with file_lock(self.home / "writer.lock"):
                waiter = stack.enter_context(self.running("write", "resumed", started="started"))
                with self.assertRaises(subprocess.TimeoutExpired):
                    waiter.wait(timeout=0.2)
                self.assertEqual(self.keys(), ["seed"])
            output, _ = waiter.communicate(timeout=5)
            self.assertEqual(json.loads(output), {"ok": True, "changed": 1})
        self.assertEqual(self.keys(), ["resumed", "seed"])

    def test_rollback_and_automatic_rollback_release_before_process_exit(self):
        for command in ("rollback", "automatic-rollback"):
            with self.subTest(command=command):
                with self.running(command, command, started="released"):
                    with file_lock(self.home / "writer.lock"):
                        self.assertNotIn(command, self.keys())

    def test_snapshot_never_promotes_and_read_has_no_lock_artifact(self):
        self.assertEqual(self.run_cli("--operator", "platforms"), {"ok": True, "opened": True})
        self.assertTrue(self.run_cli("read")["ok"])
        self.assertFalse((self.home / "writer.lock").exists())
        result = self.run_cli("snapshot", "no-promotion")
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "sql_read_transaction")
        self.assertEqual(self.keys(), ["seed"])
        self.assertFalse((self.home / "writer.lock").exists())

    def test_failed_binding_does_not_create_a_writer_lock(self):
        self.assertTrue(self.run_cli("binding-failure")["ok"])
        self.assertFalse((self.home / "writer.lock").exists())
        self.assertEqual(self.run_cli("write", "still-usable")["changed"], 1)

    def test_read_snapshot_remains_stable_while_another_process_commits(self):
        with self.running("snapshot-held", started="snapshot") as reader:
            self.assertEqual(self.run_cli("write", "newer", timeout=4)["changed"], 1)
            output, _ = reader.communicate(timeout=4)
            self.assertEqual(json.loads(output), {"ok": True, "before": 1, "after": 1})
        self.assertEqual(self.keys(), ["newer", "seed"])

    def test_unavailable_lock_fails_without_writing_and_recovers(self):
        path = self.home / "writer.lock"
        path.mkdir()
        self.assertEqual(self.run_cli("write", "never"), {"ok": False, "error": "database_writer_lock"})
        self.assertEqual(self.keys(), ["seed"])
        path.rmdir()
        self.assertEqual(self.run_cli("write", "recovered")["changed"], 1)

    def test_external_call_rejected_before_it_leaves_transaction(self):
        result = self.run_cli("guarded")
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "database_write_in_progress")


if __name__ == "__main__":
    unittest.main(verbosity=2)
