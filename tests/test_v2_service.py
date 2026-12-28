"""Production CLI cases for SVC-01–04, GUI-05, CDX-01/04 and SAFE-01/02."""

from contextlib import closing
import json
from queue import Queue
import shutil
import sqlite3
import subprocess
from threading import Thread
import time

from v2_fixture import V2Case, final_turn, thread_id, thread_row


class ServiceTest(V2Case):
    fixture_epoch = "v4"

    def outbox(self, ref):
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database:
            return database.execute("SELECT state, queue_id FROM outbox WHERE ref = ?", (ref,)).fetchone()

    def start_service(self):
        process = subprocess.Popen(self.command("serve", 100), cwd=self.base,
                                   env=self.child_env(), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, encoding="utf-8")

        def clean():
            try:
                if process.poll() is None:
                    subprocess.run(self.command("stop"), cwd=self.base, env=self.child_env(),
                                   capture_output=True, timeout=10)
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=10)

        self.addCleanup(clean)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and process.poll() is None:
            if self.run_post("health")["running"]:
                return process
            time.sleep(0.05)
        self.fail("service did not become healthy")

    def appoint(self, slot, number):
        return self.run_post("appoint", slot, f"operator-{number}", thread_id(number))["ref"]

    def prepare_roster(self):
        self.init()
        self.set_threads([thread_row(number, self.workspace) for number in (1, 2, 3)])
        self.run_post("discover")

    def method_calls(self, method, thread=None):
        return [call for call in self.calls() if call.get("method") == method
                and (thread is None or call.get("params", {}).get("threadId") == thread)]

    def wait_for(self, check, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.05)
        self.fail("expected service activity did not occur")

    def test_SVC_01_script_entry_and_invalid_inputs(self):
        self.assertTrue(self.run_post("--help")["commands"])
        self.assertEqual(self.run_post("--version"), {"ok": True, "schema": 4, "version": "0.5.0"})
        self.assertFalse(self.home.exists())
        self.init()
        self.assertEqual(self.run_post("policy-test", "mail", 0, 0)["decision"], "notify")
        self.assertEqual(self.run_post("policy-test", "binding")["decision"], "notify")
        for args, expected in (
            (("unknown",), "unknown_command"), (("roster", "unexpected"), "usage"),
            (("policy-test", "./untrusted.lua"), "policy_invalid_arguments"),
            (("policy-test", "binding", -1), "policy_invalid_arguments"),
            (("policy-test", "mail", "1e9"), "policy_invalid_arguments"),
            (("policy-test", "mail", "9223372036854775808"), "policy_invalid_arguments"),
            (("policy-test", "mail", 0, 0, "extra"), "usage"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.run_post(*args, ok=False), {"ok": False, "error": expected})
        self.assertEqual(self.calls(), [])

    def test_SVC_02_RECOVER_sending_after_process_loss(self):
        self.prepare_roster()
        ref = self.appoint("first", 1)
        self.state["queue"] = "block"
        self.write_state()
        service = self.start_service()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not self.queue_calls():
            time.sleep(0.05)
        self.assertEqual(len(self.queue_calls()), 1)
        self.assertEqual(self.outbox(ref)[0], "sending")
        service.kill()
        service.communicate(timeout=10)

        self.state["queue"] = "accepted"
        self.write_state()
        self.assertFalse(self.run_post("health")["running"])
        self.run_post("tick")
        self.run_post("tick")
        self.assertEqual(self.outbox(ref), ("unknown", None))
        self.assertEqual(len(self.queue_calls()), 1)

    def test_SVC_03_04_single_instance_and_stop(self):
        self.init()
        service = self.start_service()
        self.assertEqual(self.run_post("serve", 100, ok=False)["error"], "already_running")
        self.assertEqual(self.run_post("tick", ok=False)["error"], "already_running")
        self.assertTrue(self.run_post("stop")["requested"])
        stdout, stderr = service.communicate(timeout=10)
        self.assertEqual(service.returncode, 0, (stdout, stderr))
        self.assertFalse(self.run_post("health")["running"])
        self.assertFalse(self.run_post("stop")["requested"])

        resumed = self.start_service()
        self.run_post("stop")
        resumed.communicate(timeout=10)
        self.assertEqual(resumed.returncode, 0)
        self.assertFalse(any(call.get("method") == "thread/turns/list" for call in self.calls()))

    def test_SAFE_01_invalid_receipt_never_retries(self):
        self.prepare_roster()
        ref = self.appoint("first", 1)
        self.state["queue"] = "wrong_target"
        self.write_state()
        self.run_post("tick")
        self.assertEqual(self.outbox(ref), ("unknown", None))
        self.assertEqual([call["thread"] for call in self.queue_calls()], [thread_id(1)])
        self.assertEqual(self.queue_calls()[0]["message"], f"HJPOST/1 BIND {ref}")

        final = self.run_post("confirm", ref, thread=thread_id(1))["final"]
        self.set_turns(thread_id(1), [final_turn(1, final, "unrelated notice")])
        self.state["queue"] = "accepted"
        self.write_state()
        second = self.appoint("second", 2)
        self.run_post("tick")
        self.run_post("tick")
        self.assertEqual(self.outbox(ref), ("unknown", None))
        self.assertEqual(self.outbox(second)[0], "accepted")
        self.assertEqual([call["thread"] for call in self.queue_calls()], [thread_id(1), thread_id(2)])
        self.assertFalse(self.run_post("whoami", thread=thread_id(1), ok=False)["ok"])

        self.set_turns(thread_id(1), [final_turn(2, final, f"HJPOST/1 BIND {ref}")])
        self.run_post("tick")
        self.assertEqual(self.outbox(ref)[0], "confirmed")
        self.assertEqual(self.run_post("whoami", thread=thread_id(1))["role"], "first")
        self.assertEqual(len(self.queue_calls()), 2)

    def test_CDX_01_fresh_roster_failure_and_absence_hold(self):
        self.prepare_roster()
        ref = self.appoint("first", 1)
        self.state["failed_methods"] = ["thread/list"]
        self.write_state()
        failed = self.run_post("tick", ok=False)
        self.assertRegex(failed["error"], r"^[a-z][a-z0-9_]*$")
        self.assertEqual(self.run_post("health")["last_error"], failed["error"])
        self.assertEqual(self.queue_calls(), [])
        self.assertEqual(self.outbox(ref), ("queued_local", None))

        self.state["failed_methods"] = []
        self.set_threads([thread_row(2, self.workspace)])
        self.run_post("tick")
        self.assertEqual(self.outbox(ref), ("held", None))
        self.assertEqual(self.queue_calls(), [])
        self.set_threads([thread_row(1, self.workspace), thread_row(2, self.workspace)])
        self.run_post("tick")
        self.assertEqual(self.outbox(ref)[0], "accepted")
        self.assertEqual(len(self.queue_calls()), 1)

    def test_CDX_01_daemon_checks_absent_batch_once(self):
        self.prepare_roster()
        refs = [self.appoint(f"role-{number}", number) for number in (1, 2, 3)]
        self.set_threads([])
        before = len(self.method_calls("thread/list"))
        self.start_service()
        self.wait_for(lambda: all(self.outbox(ref)[0] == "held" for ref in refs))
        time.sleep(0.45)
        self.assertEqual(len(self.method_calls("thread/list")) - before, 1)
        self.assertEqual(self.queue_calls(), [])

        # An unrelated new seat should wake while the absent seats cool down.
        self.set_threads([thread_row(1, self.workspace), thread_row(4, self.workspace)])
        self.run_post("discover")
        new_ref = self.appoint("next", 4)
        self.wait_for(lambda: self.outbox(new_ref)[0] == "accepted", timeout=3)
        self.assertEqual([call["thread"] for call in self.queue_calls()], [thread_id(4)])

    def test_GUI_04_daemon_backs_off_roster_failure(self):
        self.init()
        self.state["failed_methods"] = ["thread/list"]
        self.write_state()
        service = self.start_service()
        self.wait_for(lambda: len(self.method_calls("thread/list")) == 1)
        time.sleep(1.2)
        self.assertEqual(len(self.method_calls("thread/list")), 1)
        self.run_post("stop")
        service.communicate(timeout=10)
        self.assertFalse(self.run_post("tick", ok=False)["ok"])
        self.assertEqual(len(self.method_calls("thread/list")), 2)

    def test_CDX_03_new_proof_is_prompt_during_older_proof_backoff(self):
        self.prepare_roster()
        first = self.appoint("first", 1)
        second = self.appoint("second", 2)
        self.run_post("tick")
        self.run_post("confirm", first, thread=thread_id(1))
        self.start_service()
        self.wait_for(lambda: len(self.method_calls("thread/turns/list", thread_id(1))) == 2)
        final = self.run_post("confirm", second, thread=thread_id(2))["final"]
        self.set_turns(thread_id(2), [final_turn(2, final, f"HJPOST/1 BIND {second}")])
        self.wait_for(lambda: self.outbox(second)[0] == "confirmed", timeout=1.8)
        self.assertEqual(len(self.method_calls("thread/turns/list", thread_id(1))), 2)

    def test_CDX_03_old_proof_before_issue_is_rejected(self):
        self.prepare_roster()
        ref = self.appoint("first", 1)
        self.run_post("tick")
        final = self.run_post("confirm", ref, thread=thread_id(1))["final"]
        notice = f"HJPOST/1 BIND {ref}"
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database:
            issued, = database.execute("SELECT at FROM audit WHERE ref = ? AND kind = 'binding_proof_requested'",
                                       (ref,)).fetchone()
        self.set_turns(thread_id(1), [final_turn(1, final, notice, completed_at=issued // 1000 - 1)])
        self.run_post("tick")
        self.assertEqual(self.outbox(ref)[0], "accepted")
        without_time = final_turn(2, final, notice)
        del without_time["completedAt"]
        self.set_turns(thread_id(1), [without_time])
        self.assertEqual(self.run_post("tick", ok=False)["error"], "codex_proof_timestamps_unavailable")
        self.assertEqual(self.run_post("health")["last_error"], "codex_proof_timestamps_unavailable")
        self.assertEqual(self.outbox(ref)[0], "accepted")
        self.set_turns(thread_id(1), [final_turn(3, final, notice, completed_at=issued // 1000)])
        self.run_post("tick")
        self.assertEqual(self.outbox(ref)[0], "confirmed")

    def test_SVC_04_proof_recovers_beyond_first_page(self):
        self.prepare_roster()
        ref = self.appoint("first", 1)
        self.run_post("tick")
        final = self.run_post("confirm", ref, thread=thread_id(1))["final"]
        recent = [final_turn(number, "unrelated synthetic reply") for number in range(1, 7)]
        unchanged = final_turn(7, final, f"HJPOST/1 BIND {ref}")
        self.set_turns(thread_id(1), [*recent, unchanged])
        self.run_post("tick")
        self.assertEqual(self.outbox(ref)[0], "confirmed")
        self.assertEqual(len(self.queue_calls()), 1)
        requests = self.method_calls("thread/turns/list", thread_id(1))
        self.assertEqual([request["params"].get("cursor") for request in requests], [None, "6"])

    def test_SAFE_02_rejects_incompatible_schema_without_changes(self):
        self.home.mkdir()
        path = self.home / "post.sqlite3"
        with closing(sqlite3.connect(path)) as database, database:
            database.execute("CREATE TABLE keep_me(value TEXT)")
            database.execute("INSERT INTO keep_me VALUES ('synthetic preserve')")
            database.execute("PRAGMA user_version = 99")
        before = path.read_bytes()
        self.assertEqual(self.run_post("init", self.workspace, "Project", "isolated", self.host,
                                       ok=False)["error"], "schema_incompatible")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.calls(), [])

    def test_REG_02_operator_binding_is_explicit(self):
        operator, intruder = thread_id(8), thread_id(9)
        self.assertEqual(self.run_post("init", self.workspace, "Project", "isolated", self.host,
                                       thread=operator, ok=False)["error"], "operator_required")
        self.init(thread=operator)
        self.set_threads([thread_row(1, self.workspace)])
        self.assertEqual(self.run_post("discover", thread=operator, ok=False)["error"],
                         "operator_required")
        self.assertEqual(self.run_post("--operator", "discover", thread=intruder, ok=False)["error"],
                         "operator_mismatch")
        self.assertEqual(self.run_post("--operator", "discover", thread=operator)["count"], 1)
        self.assertEqual(self.run_post("discover")["count"], 1)
        self.assertEqual(self.run_post("init", self.workspace, "Different", "isolated", self.host,
                                       ok=False)["error"], "config_conflict")

    def test_REG_02_agent_guide_is_operator_only_and_quotes_paths(self):
        install = self.base / "安装 '合成' 目录"
        install.mkdir()
        shipped_name = "hjpost.exe" if self.exe.suffix == ".exe" else "hjpost"
        shutil.copytree(self.exe.parent / "lua", install / "lua")
        shutil.copy2(self.exe, install / shipped_name)
        self.exe = install / shipped_name
        self.home = self.base / "数据 '合成' 目录"
        operator = thread_id(7)
        config_file = self.workspace / "AGENTS.md"
        original = "合成既有指令\n".encode()
        config_file.write_bytes(original)
        self.init(prefix="synthetic-private-prefix", profile="synthetic-private-profile", thread=operator)

        self.assertIn("agent-guide", self.run_post("help")["commands"])
        self.assertEqual(self.run_post("agent-guide", thread=operator, ok=False)["error"], "operator_required")
        self.assertEqual(self.run_post("--operator", "agent-guide", thread=thread_id(8), ok=False)["error"],
                         "operator_mismatch")
        reply = self.run_post("--operator", "agent-guide", thread=operator)
        self.assertEqual(set(reply), {"ok", "guide"})
        guide = reply["guide"]
        quoted_exe = str(self.exe).replace("'", "''")
        quoted_home = str(self.home).replace("'", "''")
        command = f"& '{quoted_exe}' --home '{quoted_home}'"
        self.assertIn(f"{command} confirm '<ref>'", guide)
        self.assertIn(f"{command} receive '<ref>'", guide)
        self.assertIn(f"{command} ack '<ref>' '<receipt_code>'", guide)
        self.assertIn(f"{command} send '<role>' '<idempotency_key>' $body", guide)
        self.assertIn(f"{command} status '<mail_ref>'", guide)
        self.assertIn(f"{command} pickup '<mail_ref>'", guide)
        self.assertIn(f"{command} collect '<mail_ref>' '<nonce>'", guide)
        self.assertIn(f"{command} pickup-ack '<mail_ref>' '<nonce>' '<receipt_code>'", guide)
        self.assertIn(r"\AHJPOST/1 (BIND|MAIL|PICKUP|COLLECT) ([0-9a-f]{32})\z", guide)
        self.assertIn("本节只约束邮局通知和邮局工具", guide)
        self.assertIn("照常执行工作区原有规则和用户普通任务", guide)
        self.assertIn("其他内容不触发自动取信", guide)
        for secret in ("synthetic-private-prefix", "synthetic-private-profile", operator, "合成既有指令"):
            self.assertNotIn(secret, guide)
        self.assertEqual(self.run_post("agent-guide")["guide"], guide)
        self.assertEqual(list(self.workspace.iterdir()), [config_file])
        self.assertEqual(config_file.read_bytes(), original)

    def test_REG_02_agent_guide_rejects_markdown_metacharacter_path(self):
        self.home = self.base / "数据 ``` 合成"
        self.init()
        self.assertEqual(self.run_post("agent-guide", ok=False)["error"], "unsafe_guide_path")

    def test_V3_04_cli_callback_scopes_identity_and_rejects_unlisted_operations(self):
        operator, session = thread_id(9), thread_id(1)
        self.init(thread=operator)
        self.set_threads([thread_row(1, self.workspace), thread_row(9, self.workspace)])
        self.run_post("discover")
        for number, role in ((1, "session"), (9, "operator")):
            bound = self.appoint(role, number)
            self.run_post("tick")
            final = self.run_post("confirm", bound, thread=thread_id(number))["final"]
            self.set_turns(thread_id(number), [final_turn(number, final, f"HJPOST/1 BIND {bound}")])
            self.run_post("tick")

        # Exercise the normal CLI command and real registry. The session adapter is
        # replaced only inside this installation copy to inject callback requests.
        install = self.base / "callback fixture"
        shutil.copytree(self.exe.parent / "lua", install / "lua")
        shutil.copy2(self.exe, install / self.exe.name)
        (install / "lua" / "cli.lua").write_text(r'''
local C = require("common")
return {run = function(cfg, title, model, session, callback)
    local function denial(thread, operation, args)
        local ok, err = pcall(callback, thread, operation, args)
        assert(not ok, "synthetic_callback_unexpected_success")
        assert(C.caller() == hj.thread_id, "synthetic_callback_scope_leak")
        return err
    end
    local identity = callback(session, "whoami", hj.array())
    assert(C.caller() == hj.thread_id, "synthetic_callback_scope_leak")
    return {
        role = identity.role,
        admin_denial = denial(session, "appoint", hj.array({"role", "identity", session})),
        object_denial = denial(session, "whoami", {}),
        drift_denial = denial(hj.thread_id, "whoami", hj.array()),
        lookup_denial = denial(session, "status", hj.array({string.rep("e", 32)})),
    }
end}
''', encoding="utf-8")
        target = install / self.exe.name
        self.assertEqual(self.run_post("cli", "Project test", "synthetic", session, executable=target,
                                       ok=False)["error"], "operator_required")
        result = self.run_post("--operator", "cli", "Project test", "synthetic", session,
                               thread=operator, executable=target)
        self.assertEqual(result, {"ok": True, "role": "session", "admin_denial": "cli_tool_invalid_arguments",
                                  "object_denial": "cli_tool_invalid_arguments", "drift_denial": "cli_tool_thread",
                                  "lookup_denial": "mail_unavailable"})

    def test_V3_01_native_cli_binding_uses_same_proof_as_gui(self):
        self.prepare_roster()
        target = thread_id(1)
        self.state["standalone"] = target
        self.write_state()
        bound = self.appoint("session", 1)
        self.run_post("tick")
        self.assertEqual(self.outbox(bound)[0], "accepted")
        notice = f"HJPOST/1 BIND {bound}"
        process = subprocess.Popen(self.command("--operator", "cli", "Project new CLI", "synthetic-model", notice),
                                   cwd=self.base, env=self.child_env(), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        events = Queue()

        def read_events():
            for line in process.stdout:
                events.put(line)
            events.put(None)

        reader = Thread(target=read_events, daemon=True)
        reader.start()
        observed = []
        try:
            completed = False
            while not completed:
                line = events.get(timeout=20)
                self.assertIsNotNone(line, observed)
                event = json.loads(line)
                observed.append(event)
                completed = event.get("event") == "turn_completed"
            self.assertEqual(observed[-1]["status"], "completed")
            process.stdin.write("/exit\n")
            process.stdin.flush()
            self.assertEqual(process.wait(timeout=15), 0)
            reader.join(timeout=5)
            self.assertFalse(reader.is_alive())
            while not events.empty():
                remaining = events.get_nowait()
                if remaining is not None:
                    observed.append(json.loads(remaining))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            reader.join(timeout=5)
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()

        ready = observed[0]
        self.assertEqual(set(ready), {"event", "thread_id"})
        self.assertEqual(ready["event"], "ready")
        self.assertEqual(ready["thread_id"], target)
        closed = observed[-1]
        self.assertEqual(set(closed), {"ok", "state", "thread_id"})
        self.assertIs(closed["ok"], True)
        self.assertEqual(closed["state"], "closed")
        self.assertEqual(closed["thread_id"], target)
        self.assertFalse(any("final" in event or event.get("event") == "final" for event in observed))
        self.assertEqual([call["thread"] for call in self.queue_calls()], [target])
        self.assertEqual(self.outbox(bound)[0], "accepted")
        self.run_post("tick")
        self.assertEqual(self.outbox(bound)[0], "confirmed")
        self.assertEqual(self.run_post("whoami", thread=target)["role"], "session")
        roster = self.run_post("roster")["threads"]
        self.assertEqual(next(row["kind"] for row in roster if row["thread_id"] == target), "cli")
