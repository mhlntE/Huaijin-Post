"""Exercise the Cage GUI adapter with synthetic replies and an unsigned fixture."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".local" / "v5" / "claude-cage"
ARG = os.environ.get("HJPOST_TEST_EXE")
if __name__ == "__main__" and not ARG and len(sys.argv) == 2:
    ARG = sys.argv.pop()
EXE = Path(ARG).resolve(strict=True) if ARG else None

LUA = r"""
local function uuid(n)
    return ("aa00000%1x" .. "-abcd-4b39-96d2-927f80714f87"):format(n)
end

local function policy_case(entry, workspace, scenario)
    local shared = uuid(1)
    local get = "/api/cli/sessions/" .. shared
    local post = "/api/mobile/cli/sessions/" .. shared .. "/messages"
    local argv = {"agent", "request", "GET", get, "--scope", "local"}
    local body = ""
    if scenario == "post" or scenario == "bad-json" or scenario == "duplicate-json"
        or scenario == "null-json" or scenario == "bad-request-id" then
        argv = {"agent", "request", "POST", post, "--scope", "local", "--input", "-"}
        body = hj.json({request_id = uuid(2), text = "HJPOST/1 BIND " .. string.rep("0", 32)})
    end
    if scenario == "other-scope" then argv[6] = "desktop" end
    if scenario == "other-path" then argv[4] = "/api/cli/sessions" end
    if scenario == "wrong-uuid" then argv[4] = get:upper() end
    if scenario == "read-with-body" then body = "{}" end
    if scenario == "bad-json" then body = hj.json({request_id=uuid(2), text="HJPOST/1 BIND " .. string.rep("0", 32), action="other"}) end
    if scenario == "duplicate-json" then
        body = '{"request_id":"' .. uuid(2) .. '","text":"a","text":"b"}'
    end
    if scenario == "null-json" then body = '{"request_id":"' .. uuid(2) .. '","text":"a' .. string.char(92) .. 'u0000b"}' end
    if scenario == "bad-request-id" then body = hj.json({request_id="unsafe", text="x"}) end
    local applied, error = pcall(hj.client_run, "claude-cage-gui", entry, argv, body, workspace, nil, 1000)
    return {applied = applied, error = error}
end

return function(args)
    if args[2] == "policy" then
        return policy_case(args[3], hj.home, args[4])
    end

    if args[1] == "init" then hj.sql("PRAGMA user_version = " .. hj.schema_version) end
    if args[2] == "init-db" then return {initialized = true} end
    local M = require "cage_gui"
    local sid, other, request = uuid(1), uuid(2), uuid(3)
    local terminal = "synthetic-pty"
    local text = "HJPOST/1 MAIL " .. string.rep("a", 32)
    local final = "HJPOST/1 ACK " .. string.rep("b", 32) .. " " .. string.rep("c", 32)
    local view = {
        id = sid, workspace = hj.home, generation = "original",
        terminal_available = true, desktop_terminal_id = terminal,
        running = true, active = false, can_send = true, turns = hj.array({})
    }
    local seen = {}
    local ledger_test = args[2] == "ledger"
    local function fake_host(provider, entry, argv, stdin, workspace, model, timeout)
        assert(provider == "claude-cage-gui" and entry == args[3])
        assert(workspace == hj.home and model == nil and timeout == 5000)
        assert(argv[1] == "agent" and argv[2] == "request" and argv[5] == "--scope" and argv[6] == "local")
        seen[#seen + 1] = argv[3]
        if argv[3] == "GET" then
            assert(argv[4] == "/api/cli/sessions/" .. sid and #argv == 6 and stdin == "")
            return 0, hj.json({protocol = 1, version = "0.2.8", status = "completed",
                data = {http_status = 200, body = view}})
        end
        assert(argv[3] == "POST" and argv[4] == "/api/mobile/cli/sessions/" .. sid .. "/messages")
        assert(argv[7] == "--input" and argv[8] == "-" and #argv == 8)
        local input = hj.decode(stdin)
        if ledger_test then error("synthetic_transport_lost", 0) end
        assert(input.request_id == request and input.text == text)
        return 0, hj.json({protocol = 1, version = "0.2.8", status = "completed",
            data = {http_status = 200, body = {id = sid, workspace = workspace, generation = "original",
                terminal_available = true, desktop_terminal_id = terminal, acknowledged_request_id = request}}})
    end
    local adapter = assert(M.connect({
        executable = args[3], workspace = hj.home, native_id = sid,
        terminal_id = terminal, visible_confirmed = true, timeout = 5000,
    }, fake_host))
    local function auth(tgt, prompt)
        return {native_id = tgt, request_id = request, prompt = prompt, expected_final = final}
    end

    if ledger_test then
        local chosen = args[4] == "same" and request or uuid(5)
        local outcome, reason = adapter.send_once({
            native_id = sid, request_id = chosen, prompt = text, expected_final = final,
        })
        return {attempted = seen[2] == "POST", reason = reason, accepted = outcome ~= nil}
    end
    assert(not adapter.send_once(auth(other, text)))
    assert(#seen == 0)
    view.active = true
    assert(not adapter.send_once(auth(sid, text)))
    assert(#seen == 1 and seen[1] == "GET")
    view.active = false
    local accepted = assert(adapter.send_once(auth(sid, text)))
    assert(accepted.state == "accepted" and #seen == 3 and seen[3] == "POST")
    assert(not adapter.send_once(auth(sid, text)) and #seen == 3)
    local candidate = {id = uuid(4), prompt = text, status = "queued", text = final}
    view.turns[1] = candidate
    assert(not adapter.observe())
    candidate.status = "completed"
    view.desktop_terminal_id = "other-pty"
    assert(not adapter.observe())
    view.desktop_terminal_id = terminal
    view.generation = "new-generation"
    assert(not adapter.observe())
    view.generation = "original"
    candidate.text = "wrong"
    assert(not adapter.observe())
    candidate.text = final
    view.turns[2] = candidate
    assert(not adapter.observe())
    view.turns[2] = nil
    local proof = assert(adapter.observe())
    assert(proof.state == "turn_observed" and proof.turn_id == uuid(4))
    assert(proof.item_id == nil and proof.record_eligible == false)
    return {observed = true, sends = 1}
end
"""


@unittest.skipUnless(os.name == "nt" and EXE is not None, "requires a Windows hjpost build")
class CageGuiTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=WORK, prefix="fixture-")
        self.addCleanup(directory.cleanup)
        case = Path(directory.name)
        lua = case / "lua"
        lua.mkdir()
        (lua / "main.lua").write_text(LUA, encoding="utf-8")
        for name in ("cage_gui.lua", "common.lua"):
            module = ROOT / "lua" / name
            if module.exists():
                shutil.copyfile(module, lua / module.name)
        self.app = case / "hjpost.exe"
        shutil.copyfile(EXE, self.app)
        self.home = case / "isolated-home"
        self.home.mkdir()
        resources = case / "resources"
        resources.mkdir()
        self.unsigned = resources / "cage.exe"
        self.unsigned.write_bytes(b"synthetic unsigned fixture")
        self.env = {key: str(case) for key in ("TEMP", "TMP", "TMPDIR", "USERPROFILE")}
        for key in ("SystemRoot", "WINDIR", "PATH"):
            if key in os.environ:
                self.env[key] = os.environ[key]

    def invoke(self, *arguments, command="help"):
        result = subprocess.run(
            [self.app, "--home", self.home, command, *arguments],
            capture_output=True, env=self.env, cwd=self.home, timeout=10,
        )
        self.assertEqual(result.stderr, b"")
        value = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0, value)
        return value

    def test_bound_receipt_and_completed_turn_with_synthetic_host(self):
        self.assertEqual(
            self.invoke("contract", self.unsigned, command="init"),
            {"ok": True, "observed": True, "sends": 1},
        )

    def test_unknown_submission_reserves_notice_across_restarts_and_concurrent_calls(self):
        from concurrent.futures import ThreadPoolExecutor

        initial = self.invoke("ledger", self.unsigned, "same", command="init")
        self.assertEqual(initial, {
            "ok": True, "attempted": True, "accepted": False, "reason": "cage_gui_outcome_unknown",
        })
        expected = {
            "ok": True, "attempted": False, "accepted": False, "reason": "cage_gui_notice_already_seen",
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [
                pool.submit(self.invoke, "ledger", self.unsigned, variant, command="health")
                for variant in ("same", "new")
            ]
            self.assertEqual([attempt.result() for attempt in attempts], [expected, expected])
    def test_concurrent_first_attempts_reserve_only_one_submission(self):
        from concurrent.futures import ThreadPoolExecutor

        self.assertEqual(self.invoke("init-db", command="init"), {"ok": True, "initialized": True})
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [
                pool.submit(self.invoke, "ledger", self.unsigned, variant, command="health")
                for variant in ("same", "new")
            ]
            outcomes = [attempt.result() for attempt in attempts]
        self.assertEqual(sum(outcome["attempted"] for outcome in outcomes), 1)
        self.assertCountEqual(
            [outcome["reason"] for outcome in outcomes],
            ["cage_gui_notice_already_seen", "cage_gui_outcome_unknown"],
        )
    def test_native_policy_rejects_other_routes_and_bodies(self):
        for case in ("other-scope", "other-path", "wrong-uuid", "read-with-body",
                     "bad-json", "duplicate-json", "null-json", "bad-request-id"):
            with self.subTest(case=case):
                result = self.invoke("policy", self.unsigned, case)
                self.assertEqual(result, {"ok": True, "applied": False, "error": "client_invalid"})

    def test_native_policy_rejects_unsigned_binary_for_valid_get_and_post(self):
        for case in ("get", "post"):
            with self.subTest(case=case):
                result = self.invoke("policy", self.unsigned, case)
                self.assertEqual(result, {"ok": True, "applied": False, "error": "client_unavailable"})


if __name__ == "__main__":
    unittest.main()
