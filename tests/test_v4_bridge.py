"""Local, synthetic checks of the V4 bridge against the production Lua registry/mail."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import json
from queue import Empty, Queue
import shutil
import sqlite3
import subprocess
from threading import Thread
import time

from v2_fixture import V2Case, thread_id


HARNESS = '''
local C = require("common")
local R = require("registry")
local M = require("mail")
local H = require("hosts")
local B
if hj.schema_version >= 4 then
    B = require("bridge")
else
    -- The V3 runtime allows cli.lua but has no bridge module on its allowlist.
    local ok, candidate = pcall(require, "cli")
    if ok and candidate.attach then B = candidate end
end

local function config(args)
    return hj.decode(args[2])
end

local function jobs(final)
    local module = final:find("HJPOST/1 BOUND ", 1, true) == 1 and R or M
    return module, module.proofs()
end

return function(args)
    local cmd = args[1]
    if cmd == "init" then
        return C.tx(function()
            C.install()
            R.install()
            M.install()
            M.install_v3()
            H.install()
            if B then B.install() end
            hj.sql("PRAGMA user_version = " .. hj.schema_version)
            return {}
        end)
    elseif cmd == "attach" then
        if not B then
            local fixture_id = hj.random():gsub("^(........)(....)(....)(....)(............)$", "%1-%2-%3-%4-%5")
            H.record(fixture_id, args[2], args[3], args[4])
        end
        return B.attach(args[2], args[3], args[4], args[6], args[5])
    elseif cmd == "info" then
        return {value = B.info(args[2])}
    elseif cmd == "list" then
        return {rows = hj.array(B.list(args[2] and hj.decode(args[2]) or {}))}
    elseif cmd == "lookup" then
        return B.lookup(args[2])
    elseif cmd == "reopen" then
        return B.reopen(config(args))
    elseif cmd == "check" then
        B.check(config(args))
        return {}
    elseif cmd == "beat" then
        B.beat(config(args))
        return {}
    elseif cmd == "close" then
        return {closed = B.close(config(args))}
    elseif cmd == "appoint" then
        C.tx(function() R.replace(B.list({})) end)
        return R.appoint(args[2], args[3], args[4])
    elseif cmd == "revoke" then
        return R.revoke(args[2], args[3])
    elseif cmd == "queue" then
        local disposition, queue_id = B.queue(args[2], args[3])
        return {disposition = disposition, queue_id = queue_id}
    elseif cmd == "next" then
        return {notice = B.next(config(args))}
    elseif cmd == "paused" then
        hj.emit(hj.json({event = "ready"}))
        local deadline = hj.now() + 10000
        while true do
            local loaded, signal = pcall(require, "service")
            if loaded then
                C.need(signal == "fixture_go", "test_start_signal_invalid")
                break
            end
            C.need(signal == "lua_module_missing", signal)
            C.need(hj.now() < deadline, "test_start_timeout")
            hj.sleep(10)
        end
        if args[3] == "beat" then
            B.beat(config(args))
            return {}
        end
        return {notice = B.next(config(args))}
    elseif cmd == "confirm" then
        return C.with_caller(config(args).thread_id, function() return R.confirm(args[3]) end)
    elseif cmd == "send" then
        return C.with_caller(config(args).thread_id, function() return M.send(args[3], args[4], args[5]) end)
    elseif cmd == "pickup" then
        return C.with_caller(config(args).thread_id, function() return M.pickup(args[3]) end)
    elseif cmd == "collect_ack" then
        return C.with_caller(config(args).thread_id, function()
            local data = M.collect(args[3], args[4])
            return M.pickup_ack(args[3], args[4], data.receipt_code)
        end)
    elseif cmd == "receive_ack" then
        return C.with_caller(config(args).thread_id, function()
            local data = M.receive(args[3])
            return M.ack(args[3], data.receipt_code)
        end)
    elseif cmd == "status" then
        return M.status(args[2], true)
    elseif cmd == "record" then
        return {recorded = B.record(config(args), args[3], args[4])}
    elseif cmd == "prove" or cmd == "commit" then
        local module, requests = jobs(args[3])
        local issued_kinds = { binding = "binding_proof_requested", send = "mail_authorizing",
                               ack = "mail_ack_pending", pickup = "mail_pickup_pending" }
        for _, proof in ipairs(requests) do
            if proof.thread_id == args[2] and proof.final == args[3] then
                local issue = C.one("SELECT at FROM audit WHERE kind = ? AND ref = ? ORDER BY id DESC LIMIT 1",
                    issued_kinds[proof.kind], proof.ref)
                local evidence = B.prove(args[2], args[3], args[4], issue.at + (tonumber(args[5]) or 0))
                if cmd == "commit" then return {committed = evidence and module.commit(proof, evidence)} end
                return {evidence = evidence}
            end
        end
        return {}
    elseif cmd == "raw_prove" then
        return {evidence = B.prove(args[2], args[3], args[4], tonumber(args[5]))}
    end
    error("unknown_test_command", 0)
end
'''


class BridgeTests(V2Case):
    fixture_epoch = "v4"
    fixture_dir = "mail"

    def setUp(self):
        super().setUp()
        original = self.exe.parent / "lua"
        install = self.base / "installation"
        modules = install / "lua"
        modules.mkdir(parents=True)
        for name in ("common.lua", "registry.lua", "mail.lua", "hosts.lua"):
            shutil.copy2(original / name, modules)
        if (original / "bridge.lua").is_file():
            shutil.copy2(original / "bridge.lua", modules / "bridge.lua")
            shutil.copy2(original / "bridge.lua", modules / "cli.lua")
        (modules / "main.lua").write_text(HARNESS, encoding="utf-8")
        program = install / self.exe.name
        shutil.copy2(self.exe, program)
        self.exe = program
        self.run_post("init")

    def db(self, query, *parameters):
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database, database:
            return database.execute(query, parameters).fetchall()

    def endpoint(self, platform="antigravity", kind="station", native="session-1", title="Project Same"):
        args = ("attach", platform, kind, title)
        return self.run_post(*args, native) if native else self.run_post(*args)

    def worker(self, operation, endpoint, *args, **options):
        return self.run_post(operation, json.dumps(endpoint), *args, **options)

    @contextmanager
    def paused(self, operation, endpoint):
        command = self.command("paused", json.dumps(endpoint), operation)
        with subprocess.Popen(command, cwd=self.base, env=self.child_env(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8") as process:
            lines = Queue()
            reader = Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True)
            reader.start()
            try:
                try:
                    ready = lines.get(timeout=10)
                except Empty:
                    self.fail("bridge fixture did not open the database")
                self.assertEqual(json.loads(ready), {"event": "ready"})
                yield process
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                reader.join(timeout=5)

    def release_paused(self):
        # This isolated installation publishes the unused module as a barrier for all ready processes.
        signal = self.exe.parent / "lua" / "service.lua"
        staged = signal.with_suffix(".pending")
        staged.write_text("return 'fixture_go'\n", encoding="utf-8")
        staged.replace(signal)

    def outcome(self, process, timeout=15):
        stdout, stderr = process.communicate(timeout=timeout)
        self.assertEqual(stderr, "")
        result = json.loads(stdout)
        self.assertEqual(result["ok"], process.returncode == 0)
        return result

    def test_v3_09_empty_bridge_poll_does_not_wait_for_a_writer(self):
        station = self.endpoint()
        with self.paused("next", station) as process, closing(sqlite3.connect(self.home / "post.sqlite3")) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.release_paused()
            try:
                result = self.outcome(process, timeout=2)
            except subprocess.TimeoutExpired:
                raise self.failureException("empty bridge poll waited for the held writer lock") from None
            self.assertEqual(result, {"ok": True})

    def test_v3_09_busy_poll_retries_once_without_reclaiming_or_reviving_a_lease(self):
        station = self.endpoint()
        expiring = self.endpoint(native="session-expiring")
        first = self.run_post("appoint", "dispatch", "dispatch", station["thread_id"])
        notice = self.dispatch(station, "BIND", first["ref"])
        second = self.run_post("appoint", "expiring", "expiring", expiring["thread_id"])
        self.dispatch(expiring, "BIND", second["ref"])

        with ExitStack() as stack:
            beat = stack.enter_context(self.paused("beat", station))
            polls = [stack.enter_context(self.paused("next", station)) for _ in range(2)]
            old_beat = stack.enter_context(self.paused("beat", expiring))
            old_poll = stack.enter_context(self.paused("next", expiring))
            until = int(time.time() * 1000) + 3500
            self.db("UPDATE bridge_endpoints SET leased_from = 0, lease_until = ? WHERE thread_id = ?",
                    until, expiring["thread_id"])
            writer = stack.enter_context(closing(sqlite3.connect(self.home / "post.sqlite3")))
            writer.execute("BEGIN IMMEDIATE")
            self.release_paused()
            time.sleep(5.8)
            writer.rollback()
            heartbeat = self.outcome(beat)
            self.assertTrue(heartbeat["ok"], heartbeat.get("error"))
            results = [self.outcome(process) for process in polls]
            self.assertTrue(all(result["ok"] for result in results))
            self.assertCountEqual([result.get("notice") for result in results], [notice, None])
            for process in (old_beat, old_poll):
                self.assertEqual(self.outcome(process), {"ok": False, "error": "bridge_lease_lost"})

        self.assertNotIn("notice", self.worker("next", station))
        self.assertEqual(self.db("SELECT claimed_lease FROM bridge_work WHERE ref = ?", second["ref"]), [(None,)])
        self.assertEqual(self.db("SELECT lease_until FROM bridge_endpoints WHERE thread_id = ?",
                                 expiring["thread_id"]), [(until,)])

    def test_v3_09_bridge_busy_exhaustion_leaves_the_notice_unclaimed(self):
        station = self.endpoint()
        pending = self.run_post("appoint", "dispatch", "dispatch", station["thread_id"])
        notice = self.dispatch(station, "BIND", pending["ref"])
        with self.paused("next", station) as process, closing(sqlite3.connect(self.home / "post.sqlite3")) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.release_paused()
            self.assertEqual(self.outcome(process, timeout=13), {"ok": False, "error": "database_busy"})

        self.assertEqual(self.worker("next", station).get("notice"), notice)
        self.assertNotIn("notice", self.worker("next", station))

    def dispatch(self, endpoint, verb, ref, disposition="accepted"):
        notice = f"HJPOST/1 {verb} {ref}"
        self.db("UPDATE outbox SET state = 'sending' WHERE ref = ?", ref)
        outcome = self.run_post("queue", endpoint["thread_id"], notice)
        self.assertEqual(outcome["disposition"], "accepted")
        self.assertRegex(outcome["queue_id"], r"^[0-9a-f-]{36}$")
        if disposition is not None:
            self.db("UPDATE outbox SET state = ?, queue_id = ? WHERE ref = ?", disposition,
                    outcome["queue_id"] if disposition == "accepted" else None, ref)
        return notice

    def bind(self, endpoint, role):
        pending = self.run_post("appoint", role, role, endpoint["thread_id"])
        notice = self.dispatch(endpoint, "BIND", pending["ref"])
        self.assertEqual(self.worker("next", endpoint)["notice"], notice)
        final = self.worker("confirm", endpoint, pending["ref"])["final"]
        self.worker("record", endpoint, final, notice)
        self.assertTrue(self.run_post("commit", endpoint["thread_id"], final, notice)["committed"])
        return pending

    def start_mail(self, sender, receiver, role="collector"):
        self.bind(sender, "dispatch")
        self.bind(receiver, role)
        mail = self.worker("send", sender, role, "key-1", "synthetic fixture text")
        final = mail["final"]
        self.worker("record", receiver, final, ok=False)
        self.assertTrue(self.worker("record", sender, final)["recorded"])
        self.assertTrue(self.run_post("commit", sender["thread_id"], final)["committed"])
        delivery_ref = self.db("SELECT delivery_ref FROM mail WHERE ref = ?", mail["ref"])[0][0]
        return mail["ref"], delivery_ref

    def test_v3_07_endpoints_are_distinct_and_preserve_offline_origin(self):
        station = self.endpoint()
        other_platform = self.endpoint("dsh")
        mcp = self.endpoint("workbuddy", "mcp", native=None)
        ids = {endpoint["thread_id"] for endpoint in (station, other_platform, mcp)}
        self.assertEqual(len(ids), 3)
        self.assertEqual({entry["thread_id"] for entry in self.run_post("list")["rows"]}, ids)
        self.assertEqual(self.run_post("info", mcp["thread_id"])["value"],
                         {"platform": "workbuddy", "kind": "mcp", "online": True})
        self.run_post("lookup", mcp["thread_id"], ok=False)
        self.run_post("attach", "antigravity", "station", "Project duplicate", "session-1", ok=False)
        foreign = [{"thread_id": station["thread_id"], "title": "Project Same", "source": "cli"}]
        self.run_post("list", json.dumps(foreign), ok=False)
        self.assertNotIn("value", self.run_post("info", thread_id(99)))
        self.assertTrue(self.worker("close", station)["closed"])
        self.assertFalse(self.run_post("info", station["thread_id"])["value"]["online"])
        self.assertNotIn(station["thread_id"], {row["thread_id"] for row in self.run_post("list")["rows"]})

    def test_v3_04_worker_lease_prevents_overlap_and_fences_old_epoch(self):
        station = self.endpoint()
        historical = self.run_post("lookup", station["thread_id"])
        self.assertNotIn("epoch", historical)
        self.worker("reopen", historical, ok=False)
        self.worker("beat", station)
        self.db("UPDATE bridge_endpoints SET leased_from = 0, lease_until = 1 WHERE thread_id = ?",
                station["thread_id"])
        self.worker("check", station, ok=False)
        wrong = dict(historical, native_id=station["native_id"] + "-other")
        self.worker("reopen", wrong, ok=False)
        new = self.worker("reopen", historical)
        self.assertEqual(new["thread_id"], station["thread_id"])
        self.assertNotEqual(new["epoch"], station["epoch"])
        self.worker("check", new)
        self.worker("beat", station, ok=False)
        self.assertFalse(self.worker("close", station)["closed"])
        self.assertTrue(self.run_post("info", new["thread_id"])["value"]["online"])

    def test_v3_09_queue_claim_and_evidence_are_separate_and_one_time(self):
        station = self.endpoint()
        other = self.endpoint("workbuddy", "mcp", native=None)
        pending = self.run_post("appoint", "dispatch", "dispatch", station["thread_id"])
        notice = self.dispatch(station, "BIND", pending["ref"], disposition=None)
        self.assertNotIn("notice", self.worker("next", station))
        self.db("UPDATE outbox SET state = 'unknown' WHERE ref = ?", pending["ref"])
        self.assertNotIn("notice", self.worker("next", other))
        final = self.worker("confirm", station, pending["ref"])["final"]
        self.worker("record", station, final, notice, ok=False)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.worker, "next", station)
            second = executor.submit(self.worker, "next", station)
            values = (first.result().get("notice"), second.result().get("notice"))
        self.assertEqual(values.count(notice), 1)
        self.assertEqual(values.count(None), 1)
        self.assertNotIn("evidence", self.run_post("prove", station["thread_id"], final, notice))
        self.worker("record", other, final, notice, ok=False)
        self.worker("record", station, final, notice + " extra", ok=False)
        self.worker("record", station, final[:-32] + "f" * 32, notice, ok=False)
        self.assertTrue(self.worker("record", station, final, notice)["recorded"])
        self.worker("record", station, final, notice)
        evidence = self.run_post("prove", station["thread_id"], final, notice)["evidence"]
        self.assertEqual(evidence["source"], "station")
        self.assertNotIn("evidence", self.run_post("prove", station["thread_id"], final, notice, "1"))
        self.assertNotIn("evidence", self.run_post("raw_prove", other["thread_id"], final, notice, "1"))
        self.assertTrue(self.run_post("commit", station["thread_id"], final, notice)["committed"])
        self.assertNotIn("notice", self.worker("next", station))
        self.assertNotIn("evidence", self.run_post("raw_prove", station["thread_id"], final, notice, "1"))
        self.assertEqual(self.db("SELECT state FROM outbox WHERE ref = ?", pending["ref"]), [("confirmed",)])

    def test_v3_03_v3_05_pickup_blocks_late_notification_and_requires_two_proofs(self):
        sender = self.endpoint()
        receiver = self.endpoint("workbuddy", "mcp", native=None)
        ref, delivery = self.start_mail(sender, receiver)
        notice = self.dispatch(receiver, "MAIL", delivery)
        challenge = self.worker("pickup", receiver, ref)["final"]
        pickup_notice = f"HJPOST/1 PICKUP {ref}"
        self.worker("record", receiver, challenge, notice, ok=False)
        self.worker("record", receiver, challenge, pickup_notice)
        witness = self.run_post("prove", receiver["thread_id"], challenge, pickup_notice)
        self.assertEqual(witness["evidence"]["source"], "mcp")
        self.assertTrue(self.run_post("commit", receiver["thread_id"], challenge, pickup_notice)["committed"])
        self.assertNotIn("notice", self.worker("next", receiver))
        collected = self.worker("collect_ack", receiver, ref, challenge.rsplit(" ", 1)[-1])
        self.assertEqual(self.run_post("status", ref)["state"], "ack_pending")
        collect_notice = f"HJPOST/1 COLLECT {ref}"
        self.worker("record", receiver, collected["final"], notice, ok=False)
        self.worker("record", receiver, collected["final"], collect_notice)
        self.assertTrue(self.run_post("commit", receiver["thread_id"], collected["final"], collect_notice)["committed"])
        status = self.run_post("status", ref)
        self.assertEqual((status["state"], status["wake"], status["via"]),
                         ("acknowledged", "accepted", "pickup"))

    def test_v3_09_accepted_queue_id_matches_durable_adapter_queue(self):
        station = self.endpoint()
        pending = self.run_post("appoint", "dispatch", "dispatch", station["thread_id"])
        ref = pending["ref"]
        notice = self.dispatch(station, "BIND", ref)
        queue_id = self.db("SELECT queue_id FROM outbox WHERE ref = ?", ref)[0][0]

        self.db("UPDATE outbox SET queue_id = ? WHERE ref = ?", thread_id(99), ref)
        self.assertNotIn("notice", self.worker("next", station))
        self.db("UPDATE outbox SET queue_id = ? WHERE ref = ?", queue_id, ref)
        self.assertEqual(self.worker("next", station)["notice"], notice)

        final = self.worker("confirm", station, ref)["final"]
        self.db("UPDATE outbox SET queue_id = ? WHERE ref = ?", thread_id(99), ref)
        self.worker("record", station, final, notice, ok=False)
        self.db("UPDATE outbox SET queue_id = ? WHERE ref = ?", queue_id, ref)
        self.assertTrue(self.worker("record", station, final, notice)["recorded"])
        self.db("UPDATE outbox SET queue_id = ? WHERE ref = ?", thread_id(99), ref)
        self.assertNotIn("evidence", self.run_post("prove", station["thread_id"], final, notice))
        self.db("UPDATE outbox SET queue_id = ? WHERE ref = ?", queue_id, ref)
        self.assertTrue(self.run_post("commit", station["thread_id"], final, notice)["committed"])

    def test_v3_09_metadata_mismatch_cannot_fall_back_to_codex(self):
        station = self.endpoint()
        self.db("UPDATE managed_hosts SET platform = 'codex' WHERE thread_id = ?", station["thread_id"])
        self.run_post("info", station["thread_id"], ok=False)
        self.run_post("list", ok=False)

    def test_v3_07_station_preserves_provider_model_identifier(self):
        station = self.run_post("attach", "grok-build", "station", "Project model",
                                "session-model", "vendor/model:latest")
        self.assertEqual(station["model"], "vendor/model:latest")
        self.assertTrue(self.worker("close", station)["closed"])
        resumable = self.run_post("lookup", station["thread_id"])
        self.assertEqual(resumable["model"], "vendor/model:latest")
        self.assertEqual(self.worker("reopen", resumable)["model"], "vendor/model:latest")

    def test_v3_04_revocation_fences_a_prepared_adapter_ack(self):
        sender = self.endpoint()
        receiver = self.endpoint("workbuddy", "mcp", native=None)
        ref, delivery = self.start_mail(sender, receiver)
        notice = self.dispatch(receiver, "MAIL", delivery)
        self.assertEqual(self.worker("next", receiver)["notice"], notice)
        final = self.worker("receive_ack", receiver, delivery)["final"]
        issue = self.db("SELECT at FROM audit WHERE ref = ? AND kind = 'mail_ack_pending'", ref)[0][0]
        self.run_post("revoke", "collector", "1")
        self.worker("record", receiver, final, notice, ok=False)
        self.assertNotIn("evidence", self.run_post("raw_prove", receiver["thread_id"], final, notice, issue))
        self.assertEqual(self.run_post("status", ref)["state"], "stale")
