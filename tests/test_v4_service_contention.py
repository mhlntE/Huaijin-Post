"""V4 service recovery against an independent WAL writer connection."""

from contextlib import closing, contextmanager
import json
import sqlite3
import subprocess
import time

from v2_fixture import ROOT, V2Case, thread_id, thread_row


class ServiceContentionTest(V2Case):
    fixture_epoch = "v4"

    @property
    def database(self):
        return self.home / "post.sqlite3"

    def query(self, statement, parameters=()):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute(statement, parameters).fetchall()

    @contextmanager
    def external_writer(self):
        with closing(sqlite3.connect(self.database, timeout=6)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            finally:
                connection.rollback()

    def await_state(self, predicate, *, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        self.fail("service did not reach the expected state")

    @contextmanager
    def running_service(self, env=None):
        process = subprocess.Popen(self.command("serve", 100), cwd=self.base,
                                   env=self.child_env(overrides=env), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, encoding="utf-8")
        try:
            self.await_state(lambda: process.poll() is not None or bool(self.query(
                "SELECT 1 FROM service_state WHERE mode = 'serve' AND instance IS NOT NULL")))
            self.assertIsNone(process.poll())
            yield process
        finally:
            if process.poll() is None:
                try:
                    subprocess.run(self.command("stop"), cwd=self.base, env=self.child_env(),
                                   capture_output=True, timeout=8)
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
            process.communicate(timeout=10)

    def test_duplicate_service_is_rejected_before_needing_the_writer(self):
        self.run_post("init", self.workspace, "Project", "isolated", "--local-only")
        with self.running_service(), self.external_writer():
            for args in (("serve", 100), ("tick",)):
                with self.subTest(command=args[0]):
                    try:
                        process = subprocess.run(self.command(*args), cwd=self.base, env=self.child_env(),
                                                 capture_output=True, encoding="utf-8", timeout=3)
                    except subprocess.TimeoutExpired:
                        self.fail("duplicate service waited for the SQLite writer before checking the instance lock")
                    self.assertNotEqual(process.returncode, 0)
                    self.assertEqual(json.loads(process.stdout), {"ok": False, "error": "already_running"})

    def test_service_keeps_running_through_real_16_second_writer_contention(self):
        self.run_post("init", self.workspace, "Project", "isolated", "--local-only")
        with self.running_service() as process:
            self.await_state(lambda: self.query("SELECT ticks FROM service_state")[0][0] > 0)
            with self.external_writer():
                time.sleep(16)
                self.assertIsNone(process.poll(), "write contention terminated serve before the writer released")
            baseline = self.query("SELECT ticks FROM service_state")[0][0]
            self.await_state(lambda: process.poll() is not None or self.query(
                "SELECT ticks FROM service_state")[0][0] > baseline)
            self.assertIsNone(process.poll(), "write contention terminated serve after the writer released")
            self.assertTrue(self.run_post("stop")["requested"])
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, (stdout, stderr))
            self.assertTrue(json.loads(stdout)["stopped"])
        self.assertEqual(self.query("SELECT instance, mode, stop_requested FROM service_state"), [(None, None, 0)])
        self.assertFalse(self.run_post("stop")["requested"])

    def test_wake_result_contended_after_external_call_recovers_as_unknown(self):
        self.init()
        adapter = thread_id(1)
        self.set_threads([thread_row(1, self.workspace)])
        self.run_post("discover")
        ref = self.run_post("appoint", "receiver", "contention-fixture", adapter)["ref"]
        marker = self.base / "queue-observations.txt"
        proceed = self.base / "queue-reply.flag"
        hook = self.base / "contention_fake_host.py"
        hook.write_text('''
import os
from pathlib import Path
import sys
import time
from uuid import NAMESPACE_OID, uuid5

sys.path.insert(0, os.environ["TEST_FIXTURE_DIRECTORY"])
from v2_fixture import fake_codex

args = sys.argv[1:]
if args and args[0] == "queue":
    with Path(os.environ["TEST_QUEUE_MARKER"]).open("a", encoding="utf-8") as marker:
        marker.write("attempt\\n")
    flag = Path(os.environ["TEST_QUEUE_REPLY"])
    deadline = time.monotonic() + 5
    while not flag.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    if not flag.exists():
        sys.exit(4)
    identifier = uuid5(NAMESPACE_OID, "fixture lock contention")
    print(f"Queued message {identifier} for thread {args[2]}.", flush=True)
else:
    sys.exit(fake_codex(args))
''', encoding="utf-8")
        env = {"HJPOST_FIXTURE_SCRIPT": str(hook), "TEST_FIXTURE_DIRECTORY": str(ROOT / "tests"),
               "TEST_QUEUE_MARKER": str(marker), "TEST_QUEUE_REPLY": str(proceed)}
        with self.running_service(env=env) as process:
            self.await_state(marker.exists)
            self.assertEqual(self.query("SELECT state FROM outbox"), [("sending",)])
            with self.external_writer():
                proceed.touch()
                time.sleep(14)
            self.await_state(lambda: process.poll() is not None or self.query(
                "SELECT state FROM outbox") == [("unknown",)])
            self.assertIsNone(process.poll(), "service exited instead of settling the interrupted dispatch")
            self.assertEqual(self.query("SELECT state, queue_id FROM outbox WHERE ref = ?", (ref,)),
                             [("unknown", None)])
            self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["attempt"])
            self.assertTrue(self.run_post("stop")["requested"])
            self.assertEqual(process.wait(timeout=10), 0)
        self.run_post("tick", env=env)
        self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["attempt"])
        self.assertEqual(self.query("SELECT wake_attempts FROM service_state"), [(1,)])
