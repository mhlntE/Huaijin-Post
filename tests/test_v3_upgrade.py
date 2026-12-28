"""V3-06: migration of a published V2 database through the normal CLI."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from v2_fixture import ROOT, V2Case, final_turn, thread_id, thread_row


class UpgradeTest(V2Case):
    fixture_epoch = "v4"
    fixture_dir = "hub"
    operator = thread_id(9)

    def setUp(self):
        super().setUp()
        filename = "hjpost.exe" if os.name == "nt" else "hjpost"
        self.old_exe = Path(os.environ.get("HJPOST_TEST_V2_EXE") or ROOT / "dist" / "0.2.0" / filename).resolve()
        if not self.old_exe.is_file():
            self.skipTest(f"published V2 binary missing: {self.old_exe}")
        self.old("--operator", "init", self.workspace, "Project", "isolated", self.host, thread=self.operator)
        self.database = self.home / "post.sqlite3"

    def old(self, *args, **kwargs):
        return self.run_post(*args, executable=self.old_exe, **kwargs)

    def upgrade(self, **kwargs):
        return self.run_post("--operator", "upgrade", **kwargs)

    def sql(self, statement):
        with closing(sqlite3.connect(self.database)) as database, database:
            return database.execute(statement).fetchall()

    def seed_mail(self):
        self.set_threads([thread_row(number, self.workspace) for number in (1, 2)])
        self.old("discover")
        for number, role in ((1, "sender"), (2, "receiver")):
            thread = thread_id(number)
            bound = self.old("appoint", role, f"synthetic-{role}", thread)["ref"]
            self.old("tick")
            final = self.old("confirm", bound, thread=thread)["final"]
            self.set_turns(thread, [final_turn(number, final, f"HJPOST/1 BIND {bound}")])
            self.old("tick")

        for number, body in ((3, "合成已签"), (4, "合成待领")):
            sent = self.old("send", "receiver", f"key-{number}", body, thread=thread_id(1))
            self.set_turns(thread_id(1), [final_turn(number, sent["final"])])
            self.old("tick")
            if number == 4:
                return sent["ref"]
            delivery, = self.sql("SELECT delivery_ref FROM mail")[0]
            received = self.old("receive", delivery, thread=thread_id(2))
            receipt = self.old("ack", delivery, received["receipt_code"], thread=thread_id(2))
            self.set_turns(thread_id(2), [final_turn(number, receipt["final"], f"HJPOST/1 MAIL {delivery}")])
            self.old("tick")

    def test_v3_06_migrates_committed_identity_mail_and_receipts(self):
        pending = self.seed_mail()
        self.assertEqual(self.sql("SELECT state FROM mail ORDER BY created"), [("acknowledged",), ("ready",)])
        application_tables = ("config", "registry_appointments", "registry_roles", "mail", "outbox")
        before = {table: self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in application_tables}

        self.assertEqual(self.run_post("inbox", thread=thread_id(2), ok=False)["error"], "upgrade_required")
        self.assertEqual(self.run_post("upgrade", ok=False)["error"], "operator_required")
        self.assertEqual(self.upgrade(thread=thread_id(8), ok=False)["error"], "operator_mismatch")
        self.assertEqual(self.sql("PRAGMA user_version"), [(2,)])
        self.assertEqual(self.upgrade(thread=self.operator)["schema"], 4)
        self.assertEqual(self.sql("PRAGMA user_version"), [(4,)])
        self.assertEqual({table: self.sql(f"SELECT * FROM {table} ORDER BY rowid")
                          for table in application_tables}, before)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM mail_pickups"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM managed_hosts"), [(0,)])
        self.assertFalse(self.upgrade(thread=self.operator)["changed"])
        self.assertEqual(self.run_post("whoami", thread=thread_id(2))["generation"], 1)
        messages = self.run_post("inbox", thread=thread_id(2))["messages"]
        self.assertEqual([message["ref"] for message in messages if message["state"] == "ready"], [pending])
        self.assertEqual([message["state"] for message in messages], ["acknowledged", "ready"])

    def test_v3_06_ddl_failure_rolls_back_prior_schema_writes(self):
        self.sql("CREATE TABLE managed_hosts(collision TEXT)")
        self.sql("INSERT INTO managed_hosts VALUES ('synthetic schema conflict')")
        before = self.database.read_bytes()
        self.assertEqual(self.upgrade(ok=False)["error"], "upgrade_failed")
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self.sql("PRAGMA user_version"), [(2,)])
        self.assertEqual(self.sql("SELECT collision FROM managed_hosts"), [("synthetic schema conflict",)])
        self.assertEqual(self.sql("SELECT name FROM sqlite_schema WHERE name = 'mail_pickups'"), [])
        self.assertFalse(self.old("health")["running"])
        self.sql("DROP TABLE managed_hosts")
        self.assertTrue(self.upgrade()["changed"])

    def test_v3_06_refuses_migration_while_v2_service_holds_lock(self):
        process = subprocess.Popen(self.command("serve", executable=self.old_exe), cwd=self.base,
                                   env=self.child_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   encoding="utf-8")
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not self.old("health")["running"]:
                time.sleep(0.1)
            self.assertTrue(self.old("health")["running"])
            self.assertEqual(self.upgrade(ok=False)["error"], "already_running")
            self.assertEqual(self.sql("PRAGMA user_version"), [(2,)])
        finally:
            try:
                if process.poll() is None:
                    stopped = subprocess.run(self.command("stop", executable=self.old_exe), cwd=self.base,
                                             env=self.child_env(), capture_output=True, timeout=10)
                    if stopped.returncode != 0 and process.poll() is None:
                        process.kill()
                process.communicate(timeout=12)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0)
        self.assertTrue(self.upgrade()["changed"])

    def test_v3_06_rejects_incoherent_foreign_keys_before_installing(self):
        self.sql("CREATE TABLE child_probe(role TEXT REFERENCES registry_roles(role))")
        self.sql("INSERT INTO child_probe VALUES ('synthetic-missing')")
        self.assertEqual(self.upgrade(ok=False)["error"], "upgrade_integrity_failed")
        self.assertEqual(self.sql("PRAGMA user_version"), [(2,)])
        self.assertEqual(self.sql("SELECT role FROM child_probe"), [("synthetic-missing",)])
        self.assertEqual(self.sql("SELECT name FROM sqlite_schema WHERE name IN ('managed_hosts', 'mail_pickups')"), [])
