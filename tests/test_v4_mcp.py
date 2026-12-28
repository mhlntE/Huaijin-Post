"""Synthetic MCP stdio lifecycle, connection binding, and receipt tests."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AREA = ROOT / ".local" / "v4" / "mcp"
SEAT = "-".join(("a" * 8, "abcd", "7000", "8000", f"{1:012x}"))
BIND = "a" * 32
DELIVERY = "b" * 32
MAIL = "c" * 32
RECEIPT = "d" * 32
NONCE = "e" * 32
FIRST = f"{1:032x}"
SECOND = f"{2:032x}"
THIRD = f"{3:032x}"
CLAIM_FINAL = f"HJPOST/1 CLAIM {MAIL} {NONCE}"
BOUND_FINAL = f"HJPOST/1 BOUND {BIND} {NONCE}"
ACK_FINAL = f"HJPOST/1 ACK {MAIL} {NONCE}"
SEND_FINAL = f"HJPOST/1 SEND {MAIL} {NONCE}"


FIXTURE = r'''
local native_require = require
local common = require("common")

return function(argv)
    local platform = argv[2]
    local input = hj.decode(argv[3])
    local output, recorded = hj.array(), hj.array()
    local t, i, attached, closed, beats, mode, n = 10000, 0, 0, 0, 0, 0, 0
    local maintained, lease_expired = 0, false
    local cage_opened, stdio_used = 0, 0
    local state = {bound = false, verified = false}
    local id = argv[4]
    local bind, delivery, mail = string.rep("a", 32), string.rep("b", 32), string.rep("c", 32)
    local receipt, nonce = string.rep("d", 32), string.rep("e", 32)
    local bind_notice, mail_notice = "HJPOST/1 BIND " .. bind, "HJPOST/1 MAIL " .. delivery
    local pending_notices = {bind_notice, mail_notice}
    local ctx = {thread_id = id, epoch = "private-epoch-marker", kind = "mcp", platform = platform}
    local bridge, registry, mailbox, service = {}, {}, {}, {}
    local function caller() assert(common.caller() == id, "caller_scope_failed") end
    function bridge.attach(actual, kind, title, model, native_id)
        assert(actual == platform and kind == "mcp" and title == "Lab MCP")
        assert(model == nil and native_id == nil)
        attached = attached + 1
        return ctx
    end
    function bridge.check(actual)
        assert(actual == ctx and closed == 0)
    end
    function bridge.next(actual)
        bridge.check(actual)
        return table.remove(pending_notices, 1)
    end
    function bridge.beat(actual)
        bridge.check(actual)
        beats = beats + 1
    end
    function bridge.maintain(actual)
        bridge.check(actual)
        maintained = maintained + 1
        if lease_expired then error("bridge_lease_lost", 0) end
    end
    function bridge.close(actual)
        bridge.check(actual)
        closed = closed + 1
    end
    function bridge.record(actual, final, notice)
        bridge.check(actual)
        local verb = assert(final:match("^HJPOST/1 (%u+) "))
        if verb == "BOUND" then
            assert(notice == bind_notice and final == "HJPOST/1 BOUND " .. bind .. " " .. nonce)
            state.bound = true
        elseif verb == "CLAIM" then
            assert(notice == "HJPOST/1 PICKUP " .. mail)
            state.verified = true
        elseif verb == "ACK" then
            assert(notice == mail_notice or notice == "HJPOST/1 COLLECT " .. mail)
        elseif verb == "SEND" then
            assert(notice == nil)
        else
            error("unexpected_proof")
        end
        recorded[#recorded + 1] = verb
        return true
    end
    function registry.by_thread(actual)
        assert(actual == id)
        return state.bound and {role = "mcp-worker", identity = "Synthetic", thread_id = id, generation = 1} or nil
    end
    function registry.confirm(ref)
        caller()
        assert(ref == bind)
        return { final = "HJPOST/1 BOUND " .. bind .. " " .. nonce }
    end
    function mailbox.inbox()
        caller()
        return {messages = {{ref = mail}}}
    end
    function mailbox.status(ref)
        caller()
        assert(ref == mail)
        return {ref = ref, state = "ready"}
    end
    function mailbox.receive(ref)
        caller()
        assert(ref == delivery)
        return {ref = mail, delivery_ref = delivery, body = "合成正文", receipt_code = receipt}
    end
    function mailbox.ack(ref, code)
        caller()
        assert(ref == delivery and code == receipt)
        return {ref = mail, final = "HJPOST/1 ACK " .. mail .. " " .. nonce}
    end
    function mailbox.send(role, key, body)
        caller()
        assert(role == "peer" and key == "test-key" and body == "合成来信")
        return {ref = mail, state = "authorizing", final = "HJPOST/1 SEND " .. mail .. " " .. nonce}
    end
    function mailbox.pickup(ref)
        caller()
        assert(ref == mail)
        return {ref = ref, pickup_state = "pending", final = "HJPOST/1 CLAIM " .. ref .. " " .. nonce}
    end
    function mailbox.collect(ref, claim)
        caller()
        assert(ref == mail and claim == nonce)
        if not state.verified then error("mail_unavailable", 0) end
        return {ref = ref, body = "合成补领", receipt_code = receipt}
    end
    function mailbox.pickup_ack(ref, claim, code)
        caller()
        assert(ref == mail and claim == nonce and code == receipt)
        return {ref = ref, final = "HJPOST/1 ACK " .. mail .. " " .. nonce}
    end
    function service.mail_status(result)
        result.wake_source = "mcp_pull_queue"
        return result
    end
    function service.inbox_status(result)
        for _, entry in ipairs(result.messages) do service.mail_status(entry) end
        return result
    end
    require = function(name)
        if name == "bridge" then return bridge end
        if name == "registry" then return registry end
        if name == "mail" then return mailbox end
        if name == "service" then return service end
        return native_require(name)
    end
    hj.mcp_mode = function() mode = mode + 1 end
    local function emit(line) output[#output + 1] = hj.decode(line) end
    hj.now = function() return t end
    hj.stopping = function() return false end
    local function read(timeout)
        assert(timeout > 0 and timeout <= 5000)
        i = i + 1
        local value = input[i]
        if not value then return nil, "eof" end
        if value == "@idle" then t = t + timeout; return nil, "idle" end
        if value == "@expired" then
            t = t + 5000
            lease_expired = true
            return nil, "idle"
        end
        if value == "@bad_utf8" then error("mcp_input_invalid", 0) end
        if value == "@oversized" then error("mcp_input_too_large", 0) end
        return value
    end
    local function stdio_read(timeout)
        stdio_used = stdio_used + 1
        return read(timeout)
    end
    local function stdio_emit(line)
        stdio_used = stdio_used + 1
        emit(line)
    end
    hj.mcp_read, hj.emit = stdio_read, stdio_emit
    hj.cage_open = function(folder)
        assert(folder == argv[5] and mode == 1 and attached == 0, "unexpected_cage_open")
        cage_opened = cage_opened + 1
        return read, emit
    end
    hj.random = function()
        n = n + 1
        return string.format("%032x", n)
    end
    -- The service slot is a sandbox whitelist alias for the test bootstrap. It
    -- runs the production mcp.lua bytes, while transport and mailbox are fakes.
    local ok, mcp = pcall(native_require, "service")
    if ok then
        local running, detail = pcall(mcp.run, {}, platform, "Lab MCP", argv[5])
        assert(hj.mcp_read == stdio_read and hj.emit == stdio_emit, "transport_not_scoped")
        if not running then
            return {failure = detail, responses = output, recorded = recorded,
                    attached = attached, closed = closed, mode = mode, beats = beats, maintained = maintained,
                    cage_opened = cage_opened, stdio_used = stdio_used}
        end
    end
    return {responses = output, recorded = recorded,
            attached = attached, closed = closed, mode = mode, beats = beats, maintained = maintained,
            cage_opened = cage_opened, stdio_used = stdio_used}
end
'''


def rpc(ident, method, **parameters):
    result = {"jsonrpc": "2.0", "method": method}
    if ident is not None:
        result["id"] = ident
    if parameters:
        result["params"] = parameters
    return result


def initialize(ident=1, version="2025-11-25"):
    return rpc(ident, "initialize", protocolVersion=version, capabilities={},
               clientInfo={"name": "synthetic", "version": "1.0"})


def call(ident, name, **arguments):
    return rpc(ident, "tools/call", name="hjpost_" + name, arguments=arguments)


def binding_requests():
    return [
        initialize(), rpc(None, "notifications/initialized"), call(2, "next"),
        call(3, "confirm", ref=BIND), call(4, "commit", challenge_id=FIRST, final=BOUND_FINAL),
    ]


class McpTest(unittest.TestCase):
    def exchange(self, messages, platform="claude-desktop", folder=None):
        filename = "hjpost.exe" if os.name == "nt" else "hjpost"
        native = Path(os.environ.get("HJPOST_TEST_EXE", ROOT / ".local" / "v4" / "build" / filename))
        if not native.is_file():
            self.skipTest("HJPOST_TEST_EXE built runtime is unavailable")
        if not AREA.resolve().is_relative_to(ROOT):
            raise RuntimeError("MCP fixture directory must remain in the project")
        AREA.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="protocol-", dir=AREA) as directory:
            path = Path(directory)
            layout = path / "lua"
            layout.mkdir()
            (layout / "main.lua").write_text(FIXTURE, encoding="utf-8")
            shutil.copyfile(ROOT / "lua" / "common.lua", layout / "common.lua")
            source = ROOT / "lua" / "mcp.lua"
            if source.is_file():
                shutil.copyfile(source, layout / "service.lua")
            exe = path / filename
            shutil.copyfile(native, exe)
            if os.name != "nt":
                exe.chmod(0o700)
            inherited = {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT"}
            env = {key: value for key, value in os.environ.items() if key.upper() in inherited}
            env.update(TMP=directory, TEMP=directory, TMPDIR=directory)
            frames = [line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)
                      for line in messages]
            args = [str(exe), "--home", str(path / "data"), "help", platform,
                    json.dumps(frames, ensure_ascii=False), SEAT]
            if folder is not None:
                args.append(folder)
            run = subprocess.run(args, cwd=path, env=env, capture_output=True,
                                 encoding="utf-8", timeout=12)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        self.assertNotIn("private-epoch-marker", run.stdout)
        value = json.loads(run.stdout)
        return value, {row["id"]: row for row in value["responses"] if row["id"] is not None}

    def tool(self, result, ident, error=False):
        result = result[ident]["result"]
        self.assertEqual(result.get("isError", False), error)
        self.assertEqual(len(result["content"]), 1)
        self.assertEqual(result["content"][0]["type"], "text")
        return json.loads(result["content"][0]["text"])

    def test_v3_07_negotiates_and_exits_one_connection(self):
        messages = [
            rpc(0, "ping"), rpc(1, "tools/list"), initialize(2, "2099-01-01"),
            rpc(3, "tools/list"), rpc(None, "notifications/initialized"), rpc("list", "tools/list"),
            *(["@idle"] * 6), call(4, "whoami"), initialize(5), rpc(6, "resources/list"),
        ]
        state, replies = self.exchange(messages)
        self.assertEqual(state["attached"], 1, "expected a single negotiated MCP seat")
        self.assertEqual((state["mode"], state["closed"]), (1, 1))
        self.assertEqual((state["maintained"], state["beats"]), (1, 0))
        self.assertEqual(replies[0]["result"], {})
        self.assertEqual(replies[1]["error"]["code"], -32002)
        self.assertEqual(replies[2]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(replies[3]["error"]["code"], -32002)
        self.assertEqual(replies[5]["error"]["code"], -32600)
        self.assertEqual(replies[6]["error"]["code"], -32601)
        tools = replies["list"]["result"]["tools"]
        self.assertTrue(any(tool["name"] == "hjpost_commit" for tool in tools))
        self.assertNotIn("hjpost_send", {tool["name"] for tool in tools})
        self.assertTrue(all(tool["inputSchema"]["additionalProperties"] is False for tool in tools))
        self.assertEqual(self.tool(replies, 4)["thread_id"], SEAT)

    def test_v3_09_idle_lease_loss_closes_before_serving_more_requests(self):
        state, replies = self.exchange([
            initialize(), rpc(None, "notifications/initialized"), call(2, "whoami"),
            "@expired", call(3, "whoami"),
        ])
        self.assertEqual(state.get("failure"), "bridge_lease_lost")
        self.assertEqual((state["maintained"], state["beats"], state["closed"]), (1, 0, 1))
        self.assertEqual(self.tool(replies, 2)["thread_id"], SEAT)
        self.assertNotIn(3, replies)

    def test_v3_07_same_connection_binding_and_ack_rejects_send(self):
        messages = binding_requests() + [
            call(5, "next"), call(6, "receive", ref=DELIVERY),
            call(7, "ack", ref=DELIVERY, receipt_code=RECEIPT),
            call(8, "commit", challenge_id=SECOND, final=ACK_FINAL),
            call(9, "send", to_role="peer", key="test-key", body="合成来信"),
            call(10, "commit", challenge_id=THIRD, final=SEND_FINAL),
            call(11, "commit", challenge_id=THIRD, final=SEND_FINAL),
            call(12, "status", ref=MAIL), call(13, "inbox"),
        ]
        state, replies = self.exchange(messages)
        self.assertEqual(state["recorded"], ["BOUND", "ACK"])
        self.assertEqual(self.tool(replies, 2)["notice"], f"HJPOST/1 BIND {BIND}")
        self.assertEqual(self.tool(replies, 3)["final"], BOUND_FINAL)
        self.assertEqual(self.tool(replies, 4)["state"], "evidence_recorded")
        self.assertEqual(self.tool(replies, 5)["notice"], f"HJPOST/1 MAIL {DELIVERY}")
        self.assertEqual(self.tool(replies, 6)["body"], "合成正文")
        self.assertEqual(self.tool(replies, 7)["final"], ACK_FINAL)
        self.assertEqual(replies[9]["error"]["code"], -32602)
        self.tool(replies, 10, error=True)
        self.tool(replies, 11, error=True)
        self.assertEqual(self.tool(replies, 12).get("wake_source"), "mcp_pull_queue")
        self.assertEqual(self.tool(replies, 13)["messages"][0].get("wake_source"), "mcp_pull_queue")

    def test_v3_09_rejects_mutation_without_binding_and_same_connection_challenge(self):
        messages = [
            initialize(), rpc(None, "notifications/initialized"), call(2, "inbox"),
            call(3, "confirm", ref=BIND), call(4, "next"), call(5, "confirm", ref=BIND),
            call(6, "commit", challenge_id=FIRST, final=BOUND_FINAL + " "),
            call(7, "commit", challenge_id=FIRST, final=BOUND_FINAL, thread_id=SEAT),
            call(8, "commit", challenge_id=FIRST, final=BOUND_FINAL),
            call(9, "receive", ref=DELIVERY), call(10, "next"), call(11, "receive", ref=DELIVERY),
            call(12, "send", to_role="peer", key="test-key", body="合成来信", operator=True),
        ]
        state, replies = self.exchange(messages)
        self.assertEqual(state["recorded"], ["BOUND"])
        self.assertEqual(replies[12]["error"]["code"], -32602)
        for index in (2, 3, 6, 7, 9):
            self.tool(replies, index, error=True)
        self.assertEqual(self.tool(replies, 11)["body"], "合成正文")
        reconnect, replies = self.exchange([initialize(), rpc(None, "notifications/initialized"),
                                            call(2, "commit", challenge_id=FIRST, final=BOUND_FINAL)])
        self.assertEqual(reconnect["recorded"], [])
        self.tool(replies, 2, error=True)

    def test_v3_07_pickup_records_claim_before_collecting(self):
        messages = binding_requests() + [
            call(5, "pickup", ref=MAIL), call(6, "collect", ref=MAIL),
            call(7, "commit", challenge_id=SECOND, final=CLAIM_FINAL),
            call(8, "collect", ref=MAIL),
            call(9, "pickup_ack", ref=MAIL, receipt_code=RECEIPT),
            call(10, "commit", challenge_id=THIRD, final=ACK_FINAL),
        ]
        state, replies = self.exchange(messages)
        self.assertEqual(state["recorded"], ["BOUND", "CLAIM", "ACK"])
        self.tool(replies, 6, error=True)
        self.assertEqual(self.tool(replies, 8)["body"], "合成补领")

    def test_v3_09_bad_frames_do_not_leak_or_change_state(self):
        messages = [initialize(), rpc(None, "notifications/initialized"),
                    "{PRIVATE-RAW-MARKER", "[]", '{"jsonrpc":"2.0","id":null,"method":"ping"}',
                    rpc(None, "tools/call", name="hjpost_next"), call(2, "next"),
                    "@oversized", call(3, "confirm", ref=BIND)]
        state, replies = self.exchange(messages)
        self.assertNotIn("PRIVATE-RAW-MARKER", repr(state))
        self.assertEqual(state["recorded"], [])
        self.assertEqual(state["closed"], 1)
        self.assertNotIn(3, replies)
        self.assertEqual(self.tool(replies, 2)["notice"], f"HJPOST/1 BIND {BIND}")
        errors = [row["error"]["code"] for row in state["responses"] if row["id"] is None]
        self.assertEqual(errors, [-32700, -32600, -32600, -32700])

    def test_v3_09_denies_unknown_platform_before_attach(self):
        state, _ = self.exchange([initialize()], platform="other")
        self.assertEqual(state.get("failure"), "mcp_platform_unsupported")
        self.assertEqual(state["attached"], 0)
        self.assertEqual(state["responses"], [])

    def test_v3_07_cage_folder_uses_only_dedicated_transport(self):
        folder = "/synthetic/cage connection"
        state, replies = self.exchange(binding_requests(), platform="claude-cage", folder=folder)
        self.assertEqual(state["cage_opened"], 1, "expected dedicated Cage transport")
        self.assertEqual(state["stdio_used"], 0)
        self.assertEqual(state["closed"], 1)
        self.assertEqual(self.tool(replies, 4)["state"], "evidence_recorded")
        wrong, _ = self.exchange(binding_requests(), platform="workbuddy", folder=folder)
        self.assertEqual(wrong.get("failure"), "mcp_folder_not_allowed")
        self.assertEqual((wrong["cage_opened"], wrong["stdio_used"], wrong["attached"]), (0, 0, 0))
        standard, _ = self.exchange(binding_requests(), platform="claude-cage")
        self.assertEqual(standard["cage_opened"], 0)
        self.assertGreater(standard["stdio_used"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
