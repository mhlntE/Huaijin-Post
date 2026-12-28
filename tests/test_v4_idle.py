"""Synthetic Windows station and receipt regressions against SQLite WAL."""

from contextlib import closing, contextmanager
import json
import os
import shutil
import sqlite3
import subprocess
import time
import unittest

import test_v4_bridge as bridge_fixture
from test_v4_station import StationProcess
from v2_fixture import ROOT, V2Case, thread_id as fixture_thread


MAIN = (
    'local fixture = (function()\n' + bridge_fixture.HARNESS + '\nend)()\n' + r'''
local B = require("bridge")
local C = require("common")
local S = require("station")
local function pause()
    hj.emit(hj.json({event = "observe_ready"}))
    local deadline = hj.now() + 10000
    while hj.terminal_read() ~= "go" do
        C.need(hj.now() < deadline, "fixture_timeout")
        hj.sleep(10)
    end
end

return function(args)
    if args[1] == "fixture_station" then
        return S.run({}, "antigravity", args[2], args[3])
    elseif args[1] == "fixture_resume" then
        return S.resume({}, args[2], args[3])
    elseif args[1] == "observe" then
        pause()
        local ctx = hj.decode(args[2])
        return {renewed = B.maintain(ctx), notice = B.next(ctx),
            proof = B.prove(ctx.thread_id, args[3], args[4], tonumber(args[5])) ~= nil}
    elseif args[1] == "maintain" then
        return {renewed = B.maintain(hj.decode(args[2]))}
    elseif args[1] == "defer_claim" then
        pause()
        return {notice = B.next(hj.decode(args[2]), true)}
    elseif args[1] == "commit_busy" then
        local sql, attempts = hj.sql, 0
        hj.sql = function(statement, ...)
            if statement == "BEGIN IMMEDIATE" then attempts = attempts + 1 end
            if statement == "COMMIT" then error("database_busy", 0) end
            return sql(statement, ...)
        end
        local ok, failure = pcall(B.record, hj.decode(args[2]), args[3], args[4])
        hj.sql = sql
        return {recorded = ok, error = failure, attempts = attempts}
    end
    return fixture(args)
end
'''
)

PROVIDER = r'''
local C = require("common")
return {exchange = function(_, _, entry, _, native_id, text)
    local request = hj.decode(text:match("\n(.+)$"))
    local answer = request.expected_final
    if request.operation ~= "ready" then
        hj.emit(hj.json({event = "fixture_exchange", operation = request.operation,
            request = request, native = native_id, prompt = request.operation == "recheck" and text or nil}))
        local deadline = hj.now() + 10000
        while true do
            local line = hj.terminal_read()
            if line == "return proof" then break end
            if line == "fail proof" then error("client_output_invalid", 0) end
            local foreign = line and line:match("^foreign fixture reply (.+)$")
            if foreign then
                native_id = "example-unrelated-native"
                answer = foreign
                break
            end
            local supplied = line and line:match("^fixture reply (.+)$")
            if supplied then
                answer = supplied
                break
            end
            C.need(hj.now() < deadline, "fixture_timeout")
            hj.sleep(10)
        end
        hj.emit(hj.json({event = "fixture_returned"}))
    end
    return {native_id = native_id or entry, text = answer}
end}
'''


@unittest.skipUnless(os.name == "nt", "station terminal transport is Windows")
class IdleTests(V2Case):
    fixture_epoch = "v4"
    fixture_dir = "roster"
    db = bridge_fixture.BridgeTests.db
    endpoint = bridge_fixture.BridgeTests.endpoint
    worker = bridge_fixture.BridgeTests.worker
    dispatch = bridge_fixture.BridgeTests.dispatch
    bind = bridge_fixture.BridgeTests.bind

    def setUp(self):
        super().setUp()
        installation = self.base / "installation"
        shutil.copytree(ROOT / "lua", installation / "lua")
        shutil.copy2(self.exe, installation)
        self.exe = installation / self.exe.name
        (installation / "lua" / "main.lua").write_text(MAIN, encoding="utf-8")
        (installation / "lua" / "provider.lua").write_text(PROVIDER, encoding="utf-8")
        self.run_post("init")

    @contextmanager
    def process(self, *args):
        with subprocess.Popen(self.command(*args), cwd=self.base, env=self.child_env(),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8") as process:
            station = StationProcess(self, process)
            try:
                yield station
            finally:
                station.close()

    def expiry(self, thread_id):
        return self.db("SELECT lease_until FROM bridge_endpoints WHERE thread_id = ?", thread_id)[0][0]

    def expire_in(self, thread_id, milliseconds):
        expiry = time.time_ns() // 1_000_000 + milliseconds
        self.db("UPDATE bridge_endpoints SET leased_from = 0, lease_until = ? WHERE thread_id = ?",
                expiry, thread_id)
        return expiry

    def queue_binding(self, ctx):
        pending = self.run_post("appoint", "example-role", "example-identity", ctx["thread_id"])
        return pending["ref"], self.dispatch(ctx, "BIND", pending["ref"])

    def test_v4_05_cage_station_and_mcp_require_their_own_platform(self):
        native = fixture_thread(42)
        mcp = self.endpoint("claude-cage", "mcp", native=None, title="Example Cage MCP")
        self.assertEqual((mcp["platform"], mcp["kind"]), ("claude-cage", "mcp"))
        self.assertEqual(self.run_post("attach", "claude-cage", "station", "Example Wrong Cage", native,
                                       ok=False)["error"], "bridge_unsupported_platform")
        self.assertEqual(self.run_post("attach", "claude-cage-code", "mcp", "Example Wrong Cage",
                                       ok=False)["error"], "bridge_unsupported_platform")
        station = self.endpoint("claude-cage-code", native=native, title="Example Cage CLI")
        self.assertEqual((station["platform"], station["kind"], station["native_id"]),
                         ("claude-cage-code", "station", native))
        self.assertNotEqual(station["thread_id"], mcp["thread_id"])
        self.assertEqual(self.run_post("lookup", station["thread_id"])["native_id"], native)

    def test_v4_05_zcode_station_and_mcp_require_their_own_platform(self):
        native = "sess_" + fixture_thread(43)
        mcp = self.endpoint("zcode", "mcp", native=None, title="Example ZCode MCP")
        self.assertEqual((mcp["platform"], mcp["kind"]), ("zcode", "mcp"))
        self.assertEqual(self.run_post("attach", "zcode", "station", "Example Wrong ZCode", native,
                                       ok=False)["error"], "bridge_unsupported_platform")
        self.assertEqual(self.run_post("attach", "zcode-cli", "mcp", "Example Wrong ZCode",
                                       ok=False)["error"], "bridge_unsupported_platform")
        station = self.endpoint("zcode-cli", native=native, title="Example ZCode CLI")
        self.assertEqual((station["platform"], station["kind"], station["native_id"]),
                         ("zcode-cli", "station", native))
        self.assertNotEqual(station["thread_id"], mcp["thread_id"])
        self.assertEqual(self.run_post("lookup", station["thread_id"])["native_id"], native)
        self.assertEqual(self.run_post("attach", "zcode-cli", "station", "Example ZCode Model", native,
                                       "example-model", ok=False)["error"], "bridge_invalid_model")

    def test_v3_04_fresh_lease_and_existing_proof_are_read_only_during_a_writer(self):
        ctx = self.endpoint()
        thread_id = ctx["thread_id"]
        ref, notice = self.queue_binding(ctx)
        self.assertEqual(self.worker("next", ctx)["notice"], notice)
        final = self.worker("confirm", ctx, ref)["final"]
        self.worker("record", ctx, final, notice)
        issued = self.db("SELECT at FROM audit WHERE kind = 'binding_proof_requested' AND ref = ?", ref)[0][0]
        expiry = self.expiry(thread_id)
        with self.process("observe", json.dumps(ctx), final, notice, issued) as observer:
            observer.event("observe_ready")
            with closing(sqlite3.connect(self.home / "post.sqlite3")) as writer:
                writer.execute("BEGIN IMMEDIATE")
                observer.input("go")
                result = observer.event(None, timeout=2)
                self.assertEqual(result, {"ok": True, "renewed": False, "proof": True})
                self.assertEqual(self.expiry(thread_id), expiry)

    def test_v3_04_only_near_expiry_renews_and_expired_lease_is_fenced(self):
        ctx = self.endpoint()
        thread_id = ctx["thread_id"]
        before = self.expire_in(thread_id, 90_000)
        self.assertIs(self.worker("maintain", ctx)["renewed"], False)
        self.assertEqual(self.expiry(thread_id), before)
        self.worker("beat", ctx)
        self.assertGreater(self.expiry(thread_id), before + 100_000)
        before = self.expire_in(thread_id, 55_000)
        self.assertIs(self.worker("maintain", ctx)["renewed"], True)
        self.assertGreater(self.expiry(thread_id), before + 150_000)
        expired = self.expire_in(thread_id, -1000)
        self.assertEqual(self.worker("maintain", ctx, ok=False)["error"], "bridge_lease_lost")
        self.assertEqual(self.expiry(thread_id), expired)

    def test_v3_09_busy_station_poll_leaves_notice_available_for_next_poll(self):
        ctx = self.endpoint()
        ref, notice = self.queue_binding(ctx)
        with self.process("defer_claim", json.dumps(ctx)) as observer:
            observer.event("observe_ready")
            with closing(sqlite3.connect(self.home / "post.sqlite3")) as writer:
                writer.execute("BEGIN IMMEDIATE")
                observer.input("go")
                self.assertEqual(observer.event(None, timeout=8), {"ok": True})
                self.assertEqual(self.db("SELECT claimed_lease FROM bridge_work WHERE ref = ?", ref), [(None,)])
        self.assertEqual(self.worker("next", ctx)["notice"], notice)
        self.assertNotIn("notice", self.worker("next", ctx))

    def test_v3_09_receipt_busy_after_begin_does_not_retry_transaction(self):
        ctx = self.endpoint()
        ref, notice = self.queue_binding(ctx)
        self.assertEqual(self.worker("next", ctx)["notice"], notice)
        final = self.worker("confirm", ctx, ref)["final"]
        self.assertEqual(self.worker("commit_busy", ctx, final, notice),
                         {"ok": True, "recorded": False, "error": "database_busy", "attempts": 1})
        self.assertEqual(self.db("SELECT count(*) FROM bridge_receipts WHERE thread_id = ?", ctx["thread_id"]),
                         [(0,)])

    def ready_mail(self, station):
        ready = station.event("ready")
        ref, notice = self.queue_binding(ready)
        bound = station.event("fixture_exchange")["request"]["expected_final"]
        station.input("return proof")
        self.assertEqual(station.event("evidence_recorded")["ref"], ref)
        self.assertTrue(self.run_post("commit", ready["thread_id"], bound, notice)["committed"])

        sender = self.endpoint(native="example-sender-native")
        self.bind(sender, "example-sender")
        body = "example inert private mail body"
        mail = self.worker("send", sender, "example-role", "example-recheck-key", body)
        self.worker("record", sender, mail["final"])
        self.assertTrue(self.run_post("commit", sender["thread_id"], mail["final"])["committed"])
        delivery = self.db("SELECT delivery_ref FROM mail WHERE ref = ?", mail["ref"])[0][0]
        return ready, mail["ref"], delivery, body

    def failed_normal_delivery(self, station):
        ready, ref, delivery, body = self.ready_mail(station)
        notice = self.dispatch(ready, "MAIL", delivery)
        previous = station.event("fixture_exchange")
        self.assertEqual(previous["request"]["mail"]["body"], body)
        station.input("fail proof")
        self.assertEqual(station.event("unverified")["error"], "client_output_invalid")
        claimed = self.db("SELECT claimed_lease FROM bridge_work WHERE ref = ?", delivery)[0][0]
        return ready["thread_id"], ref, notice, previous, claimed

    def test_v4_06_manual_recheck_recovers_prior_ack_across_leases_once(self):
        with self.process("fixture_station", "Example Receiver", "example-receiver-native") as prior:
            target, ref, notice, previous, claimed = self.failed_normal_delivery(prior)
            prior.input("/exit")
            self.assertTrue(prior.event(None)["ok"])

        expected = previous["request"]["expected_final"]
        command = "HJPOST/1 RECHECK " + ref
        with self.process("fixture_resume", target, "example-receiver-native") as station:
            self.assertEqual(station.event("ready")["thread_id"], target)
            self.assertGreater(self.db("SELECT lease_generation FROM bridge_endpoints WHERE thread_id = ?",
                                       target)[0][0], claimed)
            station.input(command)
            recalled = station.event("fixture_exchange")
            self.assertEqual(recalled["request"], {"operation": "recheck", "ref": ref, "notice": notice})
            self.assertEqual(recalled["native"], previous["native"])
            self.assertNotIn(expected, recalled["prompt"])
            self.assertNotIn(previous["request"]["mail"]["body"], recalled["prompt"])
            station.input("fixture reply " + expected + " wrong")
            self.assertEqual(station.event("unverified")["error"], "bridge_recheck_mismatch")
            self.assertEqual(self.db("SELECT state FROM mail WHERE ref = ?", ref), [("ack_pending",)])

            station.input(command)
            station.event("fixture_exchange")
            station.input("foreign fixture reply " + expected)
            self.assertEqual(station.event("unverified")["error"], "station_native_mismatch")

            station.input(command)
            station.event("fixture_exchange")
            station.input("fixture reply " + expected)
            self.assertEqual(station.event("evidence_recorded")["ref"], ref)
            station.input(command)
            self.assertEqual(station.event("operation_rejected")["error"], "bridge_recheck_unavailable")
            self.assertTrue(self.run_post("commit", target, expected, notice)["committed"])
            station.input(command)
            self.assertEqual(station.event("operation_rejected")["error"], "bridge_recheck_unavailable")
            self.assertEqual([event["operation"] for event in station.seen
                              if event.get("event") == "fixture_exchange"], ["recheck", "recheck", "recheck"])

        self.assertEqual(self.db("SELECT state FROM mail WHERE ref = ?", ref), [("acknowledged",)])
        self.assertEqual(self.db("SELECT count(*) FROM audit WHERE ref = ? AND kind = 'mail_ack_rechecked'", ref),
                         [(1,)])
        self.assertEqual(self.db("SELECT claimed_lease FROM bridge_work WHERE thread_id = ? AND ref = ?",
                                 target, notice.split()[-1]), [(claimed,)])

    def test_v4_05_manual_recheck_rejects_ack_expiring_during_exchange(self):
        with self.process("fixture_station", "Example Receiver", "example-receiver-native") as station:
            target, ref, _, previous, _ = self.failed_normal_delivery(station)
            station.input("HJPOST/1 RECHECK " + ref)
            station.event("fixture_exchange")
            self.db("UPDATE mail SET proof_expires = ? WHERE ref = ?", time.time_ns() // 1_000_000 - 1, ref)
            station.input("fixture reply " + previous["request"]["expected_final"])
            self.assertEqual(station.event("unverified")["error"], "bridge_recheck_unavailable")
        self.assertEqual(self.db("SELECT count(*) FROM bridge_receipts WHERE thread_id = ? AND issued_event IN "
                                 "(SELECT id FROM audit WHERE ref = ?)", target, ref), [(0,)])

    def test_v4_05_manual_recheck_rejects_revoked_seat_before_exchange(self):
        with self.process("fixture_station", "Example Receiver", "example-receiver-native") as station:
            _, ref, _, _, _ = self.failed_normal_delivery(station)
            self.run_post("revoke", "example-role", "1")
            station.input("HJPOST/1 RECHECK " + ref)
            self.assertEqual(station.event("operation_rejected")["error"], "bridge_recheck_unavailable")
            self.assertEqual([event["operation"] for event in station.seen
                              if event.get("event") == "fixture_exchange"], ["bind", "mail"])

    def test_v4_06_manual_recheck_rejects_pickup_ack(self):
        with self.process("fixture_station", "Example Receiver", "example-receiver-native") as station:
            ready, ref, _, _ = self.ready_mail(station)
            pickup = "HJPOST/1 PICKUP " + ref
            station.input(pickup)
            challenge = station.event("fixture_exchange")["request"]["expected_final"]
            station.input("return proof")
            self.assertEqual(station.event("evidence_recorded")["operation"], "pickup")
            self.assertTrue(self.run_post("commit", ready["thread_id"], challenge, pickup)["committed"])
            station.input("HJPOST/1 COLLECT " + ref)
            self.assertEqual(station.event("fixture_exchange")["operation"], "collect")
            station.input("fail proof")
            self.assertEqual(station.event("unverified")["error"], "client_output_invalid")
            self.assertEqual(self.db("SELECT state FROM mail_pickups WHERE ref = ?", ref), [("ack_pending",)])
            station.input("HJPOST/1 RECHECK " + ref)
            self.assertEqual(station.event("operation_rejected")["error"], "bridge_recheck_unavailable")
            self.assertEqual([event["operation"] for event in station.seen
                              if event.get("event") == "fixture_exchange"], ["bind", "pickup", "collect"])

    def test_v3_09_station_stays_online_and_keeps_a_single_receipt_across_long_writer_lock(self):
        with self.process("fixture_station", "Example Idle", "example-idle-native") as idle:
            idle_id = idle.event("ready")["thread_id"]
            idle_expiry = self.expire_in(idle_id, 49_000)
            with self.process("fixture_station", "Example Work", "example-work-native") as station:
                ready = station.event("ready")
                work_id = ready["thread_id"]
                prior = self.expire_in(work_id, 120_000)
                ref, _ = self.queue_binding(ready)
                self.assertEqual(station.event("fixture_exchange")["operation"], "bind")
                self.assertGreater(self.expiry(work_id), prior + 100_000)
                with closing(sqlite3.connect(self.home / "post.sqlite3")) as writer:
                    writer.execute("BEGIN IMMEDIATE")
                    station.input("return proof")
                    station.event("fixture_returned")
                    time.sleep(20.2)
                    self.assertEqual(self.expiry(idle_id), idle_expiry)
                    self.assertIsNone(idle.process.poll())
                    idle.input("HJPOST/1 WHOAMI")
                    writer.rollback()
                self.assertEqual(idle.event("operation_rejected", timeout=8)["error"], "binding_required")
                evidence = station.event("evidence_recorded", timeout=8)
                self.assertEqual((evidence["operation"], evidence["ref"]), ("bind", ref))
                deadline = time.monotonic() + 8
                while self.expiry(idle_id) <= idle_expiry and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertGreater(self.expiry(idle_id), idle_expiry + 100_000)
                station.input("/exit")
                self.assertTrue(station.event(None)["ok"])
                self.assertEqual([event["operation"] for event in station.seen
                                  if event.get("event") == "fixture_exchange"], ["bind"])
                self.assertEqual(self.db("SELECT count(*) FROM bridge_receipts WHERE thread_id = ?", work_id),
                                 [(1,)])
