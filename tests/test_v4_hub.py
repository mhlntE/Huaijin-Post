"""V3-06 and V3-07/09 through the supported V4 CLI."""

from contextlib import closing
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import sqlite3
import subprocess
from threading import Thread
import time

from v2_fixture import ROOT, V2Case, final_turn, thread_id, thread_row


class HubTest(V2Case):
    fixture_epoch = "v4"
    fixture_dir = "hub"

    def sql(self, statement):
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            return database.execute(statement).fetchall()

    def mcp_error(self, *args, thread=None, executable=None):
        completed = subprocess.run(self.command("--operator", "mcp", *args, executable=executable), cwd=self.base,
                                   env=self.child_env(thread), input="", encoding="utf-8",
                                   capture_output=True, timeout=15)
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, "")
        return json.loads(completed.stderr)["error"]

    def legacy_v3(self):
        filename = "hjpost.exe" if os.name == "nt" else "hjpost"
        legacy = Path(os.environ.get("HJPOST_TEST_V3_EXE") or ROOT / "dist" / "0.3.0" / filename).resolve()
        if not legacy.is_file() or not (legacy.parent / "lua" / "main.lua").is_file():
            self.skipTest("published V3 runtime not available")
        return legacy

    def synthetic_stdio_install(self):
        installation = self.base / "stdio entry fixture"
        lua = installation / "lua"
        lua.mkdir(parents=True)
        binary = installation / self.exe.name
        shutil.copy2(self.exe, binary)
        modules = ("mcp", "gui", "gui_app", "gui_status", "cage_gui")
        for module in modules:
            (lua / f"{module}.lua").write_text(f"return '{module}'", encoding="utf-8")
        (lua / "main.lua").write_text('''
return function(args)
    local command, scenario = args[2], args[3]
    if command == "gui-status" then
        if scenario == "try-protocol" then hj.mcp_mode() end
        local items = hj.database_open and hj.sql("SELECT value FROM settings") or hj.array()
        return {module = require("gui_status"), opened = hj.database_open, items = items}
    end
    if command == "gui-cage" then
        if scenario == "try-protocol" then hj.mcp_mode() end
        return {module = require("cage_gui"), opened = hj.database_open}
    end
    if scenario == "before" then error("synthetic_before", 0) end
    hj.mcp_mode()
    local module = command == "gui-app" and "gui_app" or command
    hj.emit(hj.json({jsonrpc = "2.0", id = 1, result = require(module)}))
    if scenario == "after" then error("synthetic_after", 0) end
end
''', encoding="utf-8")
        return binary

    def seed_stdio_database(self):
        self.home.mkdir()
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            database.execute("CREATE TABLE settings(value TEXT NOT NULL)")
            database.execute("INSERT INTO settings VALUES ('synthetic')")
            database.execute("PRAGMA user_version=4")

    def test_V5_gui_stdio_commands_use_the_existing_mcp_stream_boundary(self):
        executable = self.synthetic_stdio_install()

        def stdio(command, *args):
            return subprocess.run(self.command("--operator", command, *args, executable=executable),
                                  cwd=self.base, env=self.child_env(), input="", encoding="utf-8",
                                  capture_output=True, timeout=12)

        for command in ("mcp", "gui", "gui-app"):
            with self.subTest(command=command, state="missing database"):
                self.assertEqual(self.run_post(command, executable=executable, ok=False)["error"],
                                 "operator_required")
                result = stdio(command)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(json.loads(result.stderr)["error"], "database_unavailable")
        self.assertFalse(self.home.exists())
        self.seed_stdio_database()
        for command in ("mcp", "gui", "gui-app"):
            with self.subTest(command=command, state="running"):
                name = command.replace("-", "_")
                expected_frame = {"jsonrpc": "2.0", "id": 1, "result": name}

                ok = stdio(command)
                self.assertEqual(ok.returncode, 0, ok.stderr)
                self.assertEqual(ok.stderr, "")
                self.assertEqual([json.loads(line) for line in ok.stdout.splitlines()], [expected_frame])

                for state in ("before", "after"):
                    bad = stdio(command, state)
                    self.assertEqual(bad.returncode, 1)
                    self.assertEqual(json.loads(bad.stderr)["error"], f"synthetic_{state}")
                    expected = [expected_frame] if state == "after" else []
                    self.assertEqual([json.loads(line) for line in bad.stdout.splitlines()], expected)

    def test_V5_gui_status_is_an_operator_only_read_only_cli(self):
        executable = self.synthetic_stdio_install()
        self.assertEqual(self.run_post("gui-status", executable=executable, ok=False)["error"],
                         "operator_required")
        self.assertEqual(self.run_post("--operator", "gui-status", executable=executable), {
            "ok": True, "module": "gui_status", "opened": False, "items": [],
        })
        self.assertFalse(self.home.exists())
        self.seed_stdio_database()
        before = {file.name: file.read_bytes() for file in self.home.iterdir()}
        self.assertEqual(self.run_post("--operator", "gui-status", executable=executable), {
            "ok": True, "module": "gui_status", "opened": True, "items": [{"value": "synthetic"}],
        })
        self.assertEqual(self.run_post("--operator", "gui-status", "try-protocol",
                                       executable=executable, ok=False)["error"], "mcp_mode_denied")
        self.assertEqual({file.name: file.read_bytes() for file in self.home.iterdir()}, before)

    def test_V5_gui_cage_uses_the_operator_database_and_ordinary_json(self):
        executable = self.synthetic_stdio_install()
        self.assertEqual(self.run_post("gui-cage", executable=executable, ok=False)["error"],
                         "operator_required")
        self.assertEqual(self.run_post("--operator", "gui-cage", executable=executable, ok=False)["error"],
                         "database_unavailable")
        self.assertFalse(self.home.exists())
        self.seed_stdio_database()
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            database.execute("PRAGMA user_version=3")
        self.assertEqual(self.run_post("--operator", "gui-cage", executable=executable, ok=False)["error"],
                         "upgrade_required")
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            database.execute("PRAGMA user_version=4")
        self.assertEqual(self.run_post("--operator", "gui-cage", executable=executable), {
            "ok": True, "module": "cage_gui", "opened": True,
        })
        self.assertEqual(self.run_post("--operator", "gui-cage", "try-protocol",
                                       executable=executable, ok=False)["error"], "mcp_mode_denied")

    def test_V5_gui_cage_requires_the_bound_operator_and_explicit_authorization(self):
        operator = thread_id(9)
        self.run_post("--operator", "init", self.workspace, "Project", "isolated", "--local-only",
                      thread=operator)
        absent_client = self.base / "absent Cage fixture.exe"
        command = ("--operator", "gui-cage", absent_client, self.workspace,
                   "fixture-native", "fixture-terminal", "fixture-request")
        for test_thread, permission, error in (
            (thread_id(10), "--authorize", "operator_mismatch"),
            (operator, "--approve", "cage_authorization_required"),
        ):
            with self.subTest(error=error):
                result = self.run_post(*command, permission, thread=test_thread, ok=False)
                self.assertEqual(result["error"], error)
        self.assertFalse(absent_client.exists())
        self.assertEqual(self.calls(), [])

    def test_V3_07_local_only_initializes_and_ticks_without_codex(self):
        self.assertEqual(self.run_post("--version"), {"ok": True, "version": "0.5.0", "schema": 4})
        home_args = ("init", self.workspace, "Project", "isolated")
        missing_codex = {"HJPOST_CODEX": str(self.base / "absent codex.exe")}
        self.assertEqual(self.run_post(*home_args, "--local-only", env=missing_codex)["schema"], 4)
        self.assertEqual(self.sql("SELECT cli FROM config"), [("",)])
        self.assertFalse(self.run_post(*home_args, env=missing_codex)["created"])
        self.assertEqual(self.run_post("discover")["count"], 0)
        self.assertEqual(self.run_post("tick")["wake_attempts"], 0)
        self.assertEqual(self.run_post("roster")["threads"], [])
        self.assertEqual(self.run_post("--operator", "cli", "Project synthetic", "fixture", ok=False)["error"],
                         "codex_disabled")
        self.assertEqual(self.run_post(*home_args, self.host, ok=False)["error"], "config_conflict")
        self.assertEqual(self.calls(), [])

    def test_V3_07_station_and_mcp_preflight_require_the_operator(self):
        operator = thread_id(9)
        self.init(thread=operator)
        endpoints = (
            ("station", "dsh", "Project synthetic", self.host),
            ("station-resume", thread_id(1), self.host),
        )
        for args in endpoints:
            with self.subTest(command=args[0]):
                self.assertEqual(self.run_post(*args, ok=False)["error"], "operator_required")
                self.assertEqual(self.run_post("--operator", *args, thread=thread_id(8), ok=False)["error"],
                                 "operator_mismatch")
        self.assertEqual(self.run_post("--operator", "station", "unknown", "Project synthetic", self.host,
                                       thread=operator, ok=False)["error"], "unsupported_provider")
        self.assertEqual(self.run_post("mcp", "workbuddy", "Project synthetic", ok=False)["error"],
                         "operator_required")
        self.assertEqual(self.mcp_error("workbuddy", "Project synthetic", thread=thread_id(8)), "operator_mismatch")
        self.assertEqual(self.mcp_error("workbuddy", "wrong scope", thread=operator), "invalid_host_title")
        self.assertEqual(self.calls(), [])

    def test_V4_05_vendor_stations_with_fixed_client_refuse_model_overrides(self):
        operator = thread_id(9)
        self.init(thread=operator)
        install = self.base / "station forwarding fixture"
        shutil.copytree(self.exe.parent / "lua", install / "lua")
        program = install / self.exe.name
        shutil.copy2(self.exe, program)
        (install / "lua" / "station.lua").write_text('''
return {run = function(_, provider, title, entry, model)
    return {provider = provider, title = title, entry = entry, model = model}
end}
''', encoding="utf-8")

        for provider, desktop in (("claude-cage-code", "claude-cage"), ("zcode-cli", "zcode")):
            with self.subTest(provider=provider):
                args = ("station", provider, "Project synthetic", self.host)
                self.assertEqual(self.run_post("--operator", *args, executable=program, thread=operator), {
                    "ok": True, "provider": provider, "title": "Project synthetic", "entry": str(self.host),
                })
                for model in ("example-model", ""):
                    self.assertEqual(self.run_post("--operator", *args, model, thread=operator,
                                                   executable=program, ok=False)["error"], "invalid_model")
                self.assertEqual(self.run_post("--operator", "station", desktop, "Project synthetic", self.host,
                                               thread=operator, executable=program, ok=False)["error"],
                                 "unsupported_provider")
                self.assertEqual(self.run_post("--operator", *args, executable=program, thread=thread_id(8),
                                               ok=False)["error"], "operator_mismatch")
        self.assertEqual(self.calls(), [])

    def test_V3_07_only_cage_accepts_an_absolute_shared_folder(self):
        self.init()
        folder = self.base / "合成 Cage 项目"
        install = self.base / "mcp forwarding fixture"
        shutil.copytree(self.exe.parent / "lua", install / "lua")
        program = install / self.exe.name
        shutil.copy2(self.exe, program)
        (install / "lua" / "mcp.lua").write_text('''
return {run = function(_, platform, title, folder)
    hj.mcp_mode()
    hj.emit(hj.json({provider = platform, title = title, folder = folder}))
end}
''', encoding="utf-8")
        self.assertEqual(self.mcp_error("workbuddy", "Project synthetic", folder, executable=program),
                         "mcp_folder_not_allowed")
        self.assertEqual(self.mcp_error("claude-cage", "Project synthetic", "relative folder", executable=program),
                         "invalid_cage_folder")
        for mode, expected in (((folder,), str(folder)), ((), None)):
            output = subprocess.run(self.command("--operator", "mcp", "claude-cage", "Project synthetic", *mode,
                                                 executable=program), cwd=self.base, env=self.child_env(),
                                    input="", encoding="utf-8", capture_output=True, timeout=15)
            self.assertEqual(output.returncode, 0, (output.stdout, output.stderr))
            self.assertEqual(output.stderr, "")
            event = json.loads(output.stdout)
            self.assertEqual((event["provider"], event["title"], event.get("folder")),
                             ("claude-cage", "Project synthetic", expected))
            self.assertEqual(set(event), {"provider", "title", "folder"} if mode else {"provider", "title"})
        self.assertFalse(folder.exists())
        self.assertEqual(self.calls(), [])

    def test_V3_07_platform_discovery_is_read_only_and_operator_gated(self):
        install = self.base / "platform listing fixture"
        modules = install / "lua"
        shutil.copytree(self.exe.parent / "lua", modules)
        program = install / self.exe.name
        shutil.copy2(self.exe, program)
        entry = modules / "main.lua"
        original = entry.read_text(encoding="utf-8")
        entry.write_text('''
hj.platforms = function()
    return hj.array({{platform = "dsh", kind = "cli", found = false, source = "invalid_override"}})
end
''' + original, encoding="utf-8")
        expected = {"ok": True, "platforms": [
            {"platform": "dsh", "kind": "cli", "found": False, "source": "invalid_override"},
        ]}
        self.assertEqual(self.run_post("platforms", executable=program, ok=False)["error"], "operator_required")
        self.assertEqual(self.run_post("--operator", "platforms", executable=program), expected)
        self.assertFalse(self.home.exists())

        operator = thread_id(9)
        self.init(thread=operator)
        before = (self.home / "post.sqlite3").read_bytes()
        self.assertEqual(self.run_post("--operator", "platforms", executable=program, thread=thread_id(8),
                                       ok=False)["error"], "operator_mismatch")
        self.assertEqual(self.run_post("--operator", "platforms", executable=program, thread=operator), expected)
        self.assertEqual((self.home / "post.sqlite3").read_bytes(), before)
        self.assertEqual(self.calls(), [])

    def test_V3_06_upgrade_preserves_v3_pickup_and_native_host_origin(self):
        legacy = self.legacy_v3()

        def old(*args, **kwargs):
            return self.run_post(*args, executable=legacy, **kwargs)

        old("init", self.workspace, "Project", "isolated", self.host)
        self.set_threads([thread_row(1, self.workspace), thread_row(2, self.workspace)])
        old("discover")
        for number, role in ((1, "sender"), (2, "receiver")):
            caller = thread_id(number)
            ref = old("appoint", role, f"fixture-{role}", caller)["ref"]
            old("tick")
            final = old("confirm", ref, thread=caller)["final"]
            self.set_turns(caller, [final_turn(number, final, f"HJPOST/1 BIND {ref}")])
            old("tick")

        sender, receiver = thread_id(1), thread_id(2)
        sent = old("send", "receiver", "fixture-pickup", "合成正文", thread=sender)
        self.set_turns(sender, [final_turn(3, sent["final"])])
        old("tick")
        ref = sent["ref"]
        requested = old("pickup", ref, thread=receiver)
        self.set_turns(receiver, [final_turn(4, requested["final"], f"HJPOST/1 PICKUP {ref}")])
        old("tick")
        self.assertEqual(old("status", ref, thread=receiver)["pickup_state"], "verified")
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            database.execute("INSERT INTO managed_hosts VALUES (?, 'codex', 'cli', 'Project native fixture', ?)",
                             (sender, 1))
        tables = ("mail", "mail_pickups", "managed_hosts", "registry_roles", "registry_appointments", "outbox", "audit")
        before = {table: self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in tables}
        self.assertEqual(self.run_post("inbox", thread=receiver, ok=False)["error"], "upgrade_required")
        self.assertEqual(self.run_post("--operator", "upgrade")["schema"], 4)
        self.assertEqual(self.sql("PRAGMA user_version"), [(4,)])
        self.assertEqual({table: self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in tables}, before)
        self.assertFalse(self.run_post("--operator", "upgrade")["changed"])
        self.assertEqual(self.run_post("status", ref, thread=receiver)["pickup_state"], "verified")
        item = next(row for row in self.run_post("roster")["threads"] if row["thread_id"] == sender)
        self.assertEqual((item["platform"], item["kind"]), ("codex", "cli"))

    def test_V3_06_bridge_migration_failure_rolls_back_v3_schema(self):
        legacy = self.legacy_v3()
        self.run_post("init", self.workspace, "Project", "isolated", self.host, executable=legacy)
        self.sql("CREATE TABLE bridge_work(collision TEXT)")
        self.sql("INSERT INTO bridge_work VALUES ('synthetic schema conflict')")
        before = (self.home / "post.sqlite3").read_bytes()
        self.assertEqual(self.run_post("--operator", "upgrade", ok=False)["error"], "upgrade_failed")
        self.assertEqual((self.home / "post.sqlite3").read_bytes(), before)
        self.assertEqual(self.sql("PRAGMA user_version"), [(3,)])
        self.assertEqual(self.sql("SELECT name FROM sqlite_schema WHERE name = 'bridge_endpoints'"), [])
        self.assertEqual(self.sql("SELECT collision FROM bridge_work"), [("synthetic schema conflict",)])
        self.sql("DROP TABLE bridge_work")
        self.assertTrue(self.run_post("--operator", "upgrade")["changed"])

    def fake_station(self):
        # Simulate only the isolated station worker. Bridge, service, registry and mail run unchanged.
        install = self.base / "adapter fixture"
        shutil.copytree(self.exe.parent / "lua", install / "lua")
        shutil.copy2(self.exe, install / self.exe.name)
        (install / "lua" / "station.lua").write_text(r'''
local B = require("bridge")
local C = require("common")
local M = require("mail")
local R = require("registry")
return {run = function(_, platform, title, _, model)
    local random = hj.random()
    local native = random:sub(1, 8) .. "-" .. random:sub(9, 12) .. "-4" .. random:sub(14, 16)
        .. "-8" .. random:sub(18, 20) .. "-" .. random:sub(21)
    local ctx = B.attach(platform, "station", title, model, native)
    local ready = {event = "ready"}
    ready["thread_id"] = ctx.thread_id
    hj.emit(hj.json(ready))
    local last = hj.now()
    local deferred
    while not hj.stopping() do
        local input = hj.terminal_read()
        if input == "/exit" then break end
        if input == "/record" and deferred then
            B.record(ctx, deferred.final, deferred.notice)
            hj.emit(hj.json({event = "recorded", action = deferred.action}))
            deferred = nil
        end
        if hj.now() - last >= 5000 then B.beat(ctx); last = hj.now() end
        local notice = B.next(ctx)
        if notice then
            local action, ref = notice:match("^HJPOST/1 ([A-Z]+) ([0-9a-f]+)$")
            local final = C.with_caller(ctx.thread_id, function()
                if action == "BIND" then return R.confirm(ref).final end
                assert(action == "MAIL", "unexpected_fixture_notice")
                local item = M.receive(ref)
                assert(item.untrusted and item.body == "synthetic mixed mail", "wrong_fixture_mail")
                return M.ack(ref, item.receipt_code).final
            end)
            if model == "deferred-proof" then
                deferred = {final = final, notice = notice, action = action}
                hj.emit(hj.json({event = "awaiting_record", action = action}))
            else
                B.record(ctx, final, notice)
                hj.emit(hj.json({event = "recorded", action = action}))
            end
        end
        hj.sleep(30)
    end
    B.close(ctx)
    return {closed = true}
end}
''', encoding="utf-8")
        return install / self.exe.name

    def test_V3_07_mixed_service_routes_queue_and_proof_to_exact_host(self):
        self.init()
        native = thread_id(1)
        self.set_threads([thread_row(1, self.workspace)])
        worker = subprocess.Popen(self.command("--operator", "station", "antigravity", "Project adapter fixture",
                                               self.host, executable=self.fake_station()),
                                  cwd=self.base, env=self.child_env(), stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        events = Queue()

        def read_events():
            for line in worker.stdout:
                events.put(json.loads(line))
            events.put(None)

        reader = Thread(target=read_events, daemon=True)
        reader.start()
        try:
            event = events.get(timeout=15)
            self.assertIsNotNone(event)
            self.assertEqual(event.get("event"), "ready", event)
            adapter = event["thread_id"]
            self.assertEqual(self.run_post("discover")["count"], 2)
            rows = {row["thread_id"]: row for row in self.run_post("roster")["threads"]}
            self.assertEqual((rows[adapter]["platform"], rows[adapter]["kind"]), ("antigravity", "station"))
            bridge = self.run_post("appoint", "receiver", "fixture-receiver", adapter)["ref"]
            direct = self.run_post("appoint", "sender", "fixture-sender", native)["ref"]
            self.run_post("tick")
            self.assertEqual(events.get(timeout=15), {"event": "recorded", "action": "BIND"})
            native_final = self.run_post("confirm", direct, thread=native)["final"]
            self.set_turns(native, [final_turn(1, native_final, f"HJPOST/1 BIND {direct}")])
            self.run_post("tick")
            self.assertEqual(self.sql("SELECT state FROM outbox ORDER BY ref"), [("confirmed",), ("confirmed",)])
            self.assertEqual(self.run_post("whoami", thread=adapter, ok=False)["error"], "managed_caller_required")
            sent = self.run_post("send", "receiver", "mixed-fixture-key", "synthetic mixed mail", thread=native)
            self.set_turns(native, [final_turn(2, sent["final"])])
            # Bridge dispatch is independent of native roster RPC failure.
            self.state["failed_methods"] = ["thread/list"]
            self.write_state()
            self.run_post("tick")
            self.assertEqual(events.get(timeout=15), {"event": "recorded", "action": "MAIL"})
            pending = self.run_post("status", sent["ref"], thread=native)
            self.assertEqual((pending["state"], pending["wake"], pending["wake_source"]),
                             ("ack_pending", "accepted", "station_queue"))
            self.assertNotIn("receipt_source", pending)
            self.run_post("tick")
            status = self.run_post("status", sent["ref"], thread=native)
            self.assertEqual((status["state"], status["wake_source"], status["receipt_source"]),
                             ("acknowledged", "station_queue", "station_client"))
            self.assertEqual([(call["thread"], call["message"]) for call in self.queue_calls()],
                             [(native, f"HJPOST/1 BIND {direct}")])
            proof_targets = {call["params"]["threadId"] for call in self.calls()
                             if call.get("method") == "thread/turns/list"}
            self.assertEqual(proof_targets, {native})
            self.assertIn((bridge,), self.sql("SELECT ref FROM outbox WHERE state = 'confirmed'"))
            worker.stdin.write("/exit\n")
            worker.stdin.flush()
            self.assertEqual(worker.wait(timeout=15), 0)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=10)
            reader.join(timeout=5)
            worker.stdin.close()
            worker.stdout.close()
            worker.stderr.close()

    def test_V3_07_late_bridge_receipt_is_ready_on_the_next_service_tick(self):
        self.run_post("init", self.workspace, "Project", "isolated", "--local-only")
        worker = subprocess.Popen(self.command("--operator", "station", "antigravity", "Project deferred proof",
                                               self.host, "deferred-proof", executable=self.fake_station()),
                                  cwd=self.base, env=self.child_env(), stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        events = Queue()

        def read_events():
            for line in worker.stdout:
                events.put(json.loads(line))

        def wait_for(predicate, timeout):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if predicate():
                    return True
                time.sleep(0.05)
            return False

        reader = Thread(target=read_events, daemon=True)
        reader.start()
        service = None
        try:
            adapter = events.get(timeout=15)["thread_id"]
            self.run_post("discover")
            ref = self.run_post("appoint", "receiver", "fixture-receiver", adapter)["ref"]
            self.run_post("tick")
            self.assertEqual(events.get(timeout=15), {"event": "awaiting_record", "action": "BIND"})
            baseline = self.run_post("health")
            service = subprocess.Popen(self.command("serve", 100), cwd=self.base, env=self.child_env(),
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
            self.assertTrue(wait_for(lambda: self.run_post("health")["ticks"] > baseline["ticks"], 8))
            time.sleep(0.35)
            no_receipt_checks = self.run_post("health")["proof_checks"]
            self.assertEqual(self.sql("SELECT state FROM outbox"), [("accepted",)])

            worker.stdin.write("/record\n")
            worker.stdin.flush()
            self.assertEqual(events.get(timeout=15), {"event": "recorded", "action": "BIND"})
            self.assertTrue(wait_for(lambda: self.sql("SELECT state FROM outbox") == [("confirmed",)], 2.5),
                            "recorded adapter receipt remained in retry backoff")
            self.assertEqual(no_receipt_checks, baseline["proof_checks"], "empty adapter receipt used the proof batch")
            self.assertEqual(self.run_post("health")["proof_checks"], baseline["proof_checks"] + 1)
            self.run_post("stop")
            self.assertEqual(service.wait(timeout=15), 0)
            self.run_post("tick")
            self.assertEqual(self.run_post("health")["proof_checks"], baseline["proof_checks"] + 1)
            self.assertEqual(self.sql("SELECT ref FROM outbox WHERE state = 'confirmed'"), [(ref,)])
            worker.stdin.write("/exit\n")
            worker.stdin.flush()
            self.assertEqual(worker.wait(timeout=15), 0)
        finally:
            if service is not None:
                if service.poll() is None:
                    service.kill()
                service.communicate(timeout=10)
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=10)
            reader.join(timeout=5)
            worker.stdin.close()
            worker.stdout.close()
            worker.stderr.close()
