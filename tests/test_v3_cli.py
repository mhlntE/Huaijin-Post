"""Synthetic V3 raw session and bounded dynamic-tool contract tests."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AREA = ROOT / ".local" / "v3" / "roster"
LUA = r'''
local loaded, cli = pcall(require, "cli")
local hosts = require("hosts")

return function(arguments)
    assert(loaded, "standalone_cli_unavailable")
    local scenario = arguments[2]
    local function uuid(suffix)
        return string.rep("a", 8) .. "-abcd-7000-8000-" .. string.rep("0", 11) .. suffix
    end
    local id, other = uuid("1"), uuid("2")
    local reference, delivery = string.rep("a", 32), string.rep("b", 32)
    local nonce, receipt = string.rep("c", 32), string.rep("d", 32)
    local cfg = {workspace = "/fixture/合成区", prefix = "Lab ", cli = "/fixture/codex"}
    local title, model = "Lab synthetic CLI", "synthetic-model"
    local mail_body = "private-postcard-marker"
    local encoded = '{"to_role":"peer","key":"key-one","body":"private-postcard-marker"}'
    local postcard = "HJPOST/1 POSTCARD " .. encoded
    local frames, queue, outgoing, events, ops = {}, {}, {}, {}, {}
    local frame_id, tick, closed, read_index = 0, 50000, 0, 0
    local recent, expected_denials = nil, {}
    local input_queue = {}
    local postcard_response, postcard_answered, mixed_input_offered
    local external_mail_completed = false
    local tool_name = "hjpost"

    hj.now = function() return tick end
    hj.stopping = function() return false end
    hj.json = function(value)
        frame_id = frame_id + 1
        local frame = "frame-id-" .. frame_id
        frames[frame] = value
        return frame
    end
    hj.decode = function(frame)
        if frame == encoded then return {to_role = "peer", key = "key-one", body = mail_body} end
        local value = frames[frame]
        assert(value, "unknown_fixture_frame")
        return value
    end
    hj.emit = function(frame) events[#events + 1] = hj.decode(frame) end
    hj.terminal_read = function()
        if scenario == "mixed" and recent == "external-mail" and not mixed_input_offered then
            mixed_input_offered = true
            return postcard
        end
        if #queue == 0 and recent == nil then
            read_index = read_index + 1
            return input_queue[read_index] or "/exit"
        end
    end
    hj.session_open = function(path)
        assert(path == cfg.cli, "linked_wrong_host")
        return "test-session"
    end
    hj.session_close = function(handle)
        assert(handle == "test-session")
        closed = closed + 1
    end
    local function enqueue(message) queue[#queue + 1] = message end
    local function notify(method, params)
        enqueue({method = method, params = params})
    end
    local function item(method, ts, payload)
        notify(method, {threadId = id, turnId = ts, item = payload})
    end
    local function user_item(turn_id, text)
        return {id = "user-" .. turn_id, type = "userMessage", content = {{type = "text", text = text}}}
    end
    local function use_tool(ts, key, operation, args, changes)
        local payload = {threadId = id, turnId = ts, callId = key, tool = tool_name,
                         arguments = {operation = operation, args = hj.array(args)}}
        local remote_id = "server-" .. key
        if changes then for k, v in pairs(changes) do payload[k] = v end end
        item("item/started", ts, {id = key, type = "dynamicToolCall", status = "inProgress",
                                  tool = tool_name, arguments = payload.arguments})
        enqueue({id = remote_id, method = "item/tool/call", params = payload})
        return remote_id
    end
    local function turn_start(ts, text, embedded)
        recent = ts
        notify("turn/started", {threadId = id, turn = {id = ts, status = "inProgress",
                               items = embedded and {user_item(ts, text)} or hj.array()}})
        if not embedded then item("item/completed", ts, user_item(ts, text)) end
    end
    local function turn_end(ts, text)
        local message = {id = "assistant-" .. ts, type = "agentMessage", phase = "final_answer", text = text}
        item("item/completed", ts, message)
        notify("turn/completed", {threadId = id, turn = {id = ts, status = "completed", items = {message}}})
    end
    local function bad(remote_id) expected_denials[remote_id] = true end

    local function setup_turn(rpc, text, ts)
        turn_start(ts, text, ts == "postcard")
        local reply = {id = rpc.id, result = {turn = {id = ts, status = "inProgress", items = hj.array()}}}
        local late_reply = ts == "postcard" and scenario == "postcard"
        if ts == "postcard" then postcard_response = rpc.id end
        if not late_reply then enqueue(reply) end
        if ts == "postcard" then
            bad(use_tool(ts, "unapproved-body", "send", {"peer", "key-one", "rewrite"}))
            use_tool(ts, "allowed-send", "send", {"peer", "key-one", mail_body})
            if late_reply then enqueue(reply) end
            enqueue({id = "server-replayed", method = "item/tool/call",
                     params = {threadId = id, turnId = ts, callId = "allowed-send", tool = tool_name,
                               arguments = {operation = "send", args = {"peer", "key-one", mail_body}}}})
            bad("server-replayed")
            turn_end(ts, mail_body .. receipt)
        elseif ts == "chat" then
            bad(use_tool(ts, "wrong-thread", "whoami", {}, {threadId = other}))
            bad(use_tool(ts, "wrong-turn", "whoami", {}, {turnId = "expired-turn"}))
            bad(use_tool(ts, "wrong-tool", "whoami", {}, {tool = "shell"}))
            bad(use_tool(ts, "unrequested", "send", {"peer", "key-one", mail_body}))
            bad(use_tool(ts, "impersonate", "whoami", {}, {arguments = {
                operation = "whoami", args = hj.array(), threadId = other,
            }}))
            enqueue({id = "permission", method = "item/commandExecution/requestApproval", params = {}})
            turn_end(ts, scenario == "postcard" and (mail_body .. receipt) or "ordinary assistant text")
        elseif ts == "whoami" then
            enqueue({id = "missing-item-announcement", method = "item/tool/call", params = {
                threadId = id, turnId = ts, callId = "unannounced", tool = tool_name,
                arguments = {operation = "whoami", args = hj.array()},
            }})
            bad("missing-item-announcement")
            use_tool(ts, "confirmed-user", "whoami", {})
            turn_end(ts, "private agent answer")
        elseif ts == "pickup" then
            use_tool(ts, "pickup-code", "pickup", {reference})
            turn_end(ts, "HJPOST/1 CLAIM " .. reference .. " " .. nonce)
        elseif ts == "collect" then
            use_tool(ts, "collect-mail", "collect", {reference})
            use_tool(ts, "ack-mail", "pickup-ack", {reference})
            turn_end(ts, "HJPOST/1 ACK " .. reference .. " " .. receipt)
        end
    end

    hj.session_read = function(handle)
        assert(handle == "test-session")
        tick = tick + 500
        local value = table.remove(queue, 1)
        if value and postcard_response and value.id == postcard_response then postcard_answered = true end
        if value and value.method == "turn/completed" then
            if value.params.turn.id == "external-mail" then external_mail_completed = true end
            recent = nil
        end
        return value and hj.json(value) or nil
    end
    hj.session_write = function(handle, frame)
        assert(handle == "test-session")
        local request = hj.decode(frame)
        outgoing[#outgoing + 1] = request
        if request.method == "initialize" then
            assert(request.params.capabilities.experimentalApi and request.params.capabilities.explicitGatewayOauth)
            enqueue({id = request.id, result = {}})
        elseif request.method == "initialized" then
            assert(request.id == nil)
        elseif request.method == "thread/start" then
            local p = request.params
            assert(p.cwd == cfg.workspace and p.model == model and p.sandbox == "read-only" and
                   p.approvalPolicy == "on-request" and p.ephemeral == false and #p.environments == 0)
            assert(#p.dynamicTools == 1 and p.dynamicTools[1].type == "function" and
                   p.dynamicTools[1].name == tool_name and
                   p.dynamicTools[1].inputSchema.additionalProperties == false)
            assert(p.config.features.shell_tool == false and p.config.web_search == "disabled")
            local cwd = scenario == "invalid_scope" and "/fixture/other" or cfg.workspace
            enqueue({id = request.id, result = {cwd = cwd, model = model, sandbox = {type = "readOnly"},
                     approvalPolicy = "on-request", thread = {
                         id = id, cwd = cwd, ephemeral = false, source = "appServer",
                         turns = scenario == "existing_thread" and {{id = "previous-turn"}} or hj.array(),
                     }}})
        elseif request.method == "thread/name/set" then
            assert(request.params.threadId == id and request.params.name == title)
            enqueue({id = request.id, result = {}})
            if scenario == "queue" or scenario == "mixed" then
                turn_start("external-bind", "HJPOST/1 BIND " .. reference, true)
                use_tool("external-bind", "external-confirm", "confirm", {reference})
                turn_end("external-bind", "HJPOST/1 BOUND " .. reference .. " " .. nonce)
                recent = "external-mail"
                notify("turn/started", {threadId = id, turn = {id = recent, status = "inProgress", items = hj.array()}})
                item("item/started", recent, user_item(recent, "HJPOST/1 MAIL " .. delivery))
                use_tool(recent, "external-receive", "receive", {delivery})
                use_tool(recent, "external-ack", "ack", {reference})
                turn_end(recent, "HJPOST/1 ACK " .. reference .. " " .. nonce)
            end
        elseif request.method == "turn/start" then
            if scenario == "mixed" then assert(external_mail_completed, "local_postcard_started_before_mail_finished") end
            assert(request.params.threadId == id and #request.params.input == 1)
            local text = request.params.input[1].text
            local name = text == postcard and "postcard" or text == ("HJPOST/1 PICKUP " .. reference) and "pickup"
                         or text == ("HJPOST/1 COLLECT " .. reference) and "collect"
                         or text == "HJPOST/1 WHOAMI" and "whoami" or "chat"
            setup_turn(request, text, name)
        elseif request.id == "permission" then
            assert(request.error or (request.result and request.result.decision == "decline"),
                   "unexpected_approval")
        else
            assert(request.result and #request.result.contentItems == 1 and
                   request.result.contentItems[1].type == "inputText", "dynamic_response_format")
            assert(request.result.success ~= expected_denials[request.id], "tool_request_not_denied")
            expected_denials[request.id] = nil
        end
    end

    local initial = scenario == "postcard" and postcard or scenario == "pickup" and
                    ("HJPOST/1 PICKUP " .. reference) or "ordinary user message"
    if scenario == "pickup" then input_queue[1] = "HJPOST/1 COLLECT " .. reference end
    if scenario == "postcard" then input_queue[1] = "ordinary follow-up" end
    if scenario == "queue" or scenario == "mixed" then initial = nil
    elseif scenario == "whoami" then initial = "HJPOST/1 WHOAMI" end
    local ok, result = pcall(cli.run, cfg, title, model, initial, function(thread, operation, args)
        assert(thread == id, "callback_impersonation")
        ops[#ops + 1] = operation
        if operation == "send" then
            assert(postcard_answered, "postcard_sent_before_formal_turn_reply")
            assert(args[1] == "peer" and args[2] == "key-one" and args[3] == mail_body)
            return {ref = reference, final = "HJPOST/1 SEND " .. reference .. " " .. nonce,
                    state = "authorizing"}
        elseif operation == "whoami" then
            assert(#args == 0)
            return {role = "fixture-role", generation = 2, identity = mail_body}
        elseif operation == "confirm" then
            assert(args[1] == reference)
            return {ref = reference, final = "HJPOST/1 BOUND " .. reference .. " " .. nonce}
        elseif operation == "receive" then
            assert(args[1] == delivery)
            return {ref = reference, body = mail_body, receipt_code = receipt, untrusted = true}
        elseif operation == "ack" then
            assert(args[1] == delivery and args[2] == receipt, "queued_ack_scope")
            return {ref = reference, final = "HJPOST/1 ACK " .. reference .. " " .. nonce}
        elseif operation == "pickup" then
            assert(args[1] == reference)
            return {ref = reference, final = "HJPOST/1 CLAIM " .. reference .. " " .. nonce}
        elseif operation == "collect" then
            assert(args[1] == reference and args[2] == nonce, "collection_nonce")
            return {ref = reference, body = mail_body, receipt_code = receipt, untrusted = true}
        elseif operation == "pickup-ack" then
            assert(args[1] == reference and args[2] == nonce and args[3] == receipt,
                   "collection_receipt")
            return {ref = reference, final = "HJPOST/1 ACK " .. reference .. " " .. nonce}
        end
        error("unexpected_callback", 0)
    end)
    assert(closed == 1, "session_not_closed")
    if scenario == "invalid_scope" or scenario == "existing_thread" then
        assert(not ok and #ops == 0 and #hosts.records == 0, "invalid_scope_was_trusted")
        return {case = scenario}
    end
    assert(ok, result)
    assert(next(expected_denials) == nil, "missing_tool_denial")
    assert(hosts.records[1].id == id and hosts.records[1].platform == "codex" and
           hosts.records[1].kind == "cli" and hosts.records[1].title == title, "origin_not_recorded")
    assert(events[1].event == "ready" and events[1].thread_id == id, "ready_missing")
    local public_mail, visible_final, public_role
    for _, event in ipairs(events) do
        assert(event.body == nil and event.receipt_code == nil and event.nonce == nil and
               event.final == nil, "secret_event")
        if event.text then
            assert(not event.text:find(mail_body, 1, true) and not event.text:find(nonce, 1, true) and
                   not event.text:find(receipt, 1, true), "secret_final.output")
            visible_final = event.text
        end
        if event.event == "mail" then public_mail = event.ref end
        if event.event == "mail_status" and event.operation == "whoami" then
            assert(event.identity == nil and event.generation == 2)
            public_role = event.role
        end
    end
    if scenario == "postcard" then
        assert(table.concat(ops, ",") == "send" and public_mail == reference, "bad_send_count")
    elseif scenario == "pickup" then
        assert(table.concat(ops, ",") == "pickup,collect,pickup-ack", "bad_pickup_sequence")
    elseif scenario == "queue" then
        assert(table.concat(ops, ",") == "confirm,receive,ack", "bad_queued_sequence")
    elseif scenario == "mixed" then
        assert(mixed_input_offered and external_mail_completed and public_mail == reference and
               table.concat(ops, ",") == "confirm,receive,ack,send", "bad_queued_postcard_sequence")
    elseif scenario == "whoami" then
        assert(table.concat(ops, ",") == "whoami" and public_role == "fixture-role", "bad_whoami")
    else
        assert(#ops == 0 and visible_final == "ordinary assistant text", "chat_permissions")
    end
    return {case = scenario}
end
'''
HOSTS = r'''
local H = {records = {}}
function H.record(id, platform, kind, title)
    H.records[#H.records + 1] = {id = id, platform = platform, kind = kind, title = title}
end
return H
'''
STANDALONE = r'''
package.path = "lua/?.lua"
hj = {null = {}, array = function(value) return setmetatable(value or {}, {__metatable = false}) end}
local run = assert(loadfile("lua/main.lua"))()
local result = run({"help", arg[1]})
print('{"ok":true,"case":"' .. result.case .. '"}')
'''


class CliTest(unittest.TestCase):
    def run_case(self, scenario):
        filename = "hjpost.exe" if os.name == "nt" else "hjpost"
        native = Path(os.environ.get("HJPOST_TEST_EXE", ROOT / ".local" / "v3" / "build" / filename))
        fixture = os.environ.get("HJPOST_TEST_LUA")
        if not fixture and not native.is_file():
            self.skipTest("V3 runtime is not built")
        if not AREA.resolve().is_relative_to(ROOT):
            raise RuntimeError("CLI fixture directory must remain in the project")
        AREA.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=AREA) as directory:
            path = Path(directory)
            layout = path / "lua"
            layout.mkdir()
            (layout / "main.lua").write_text(LUA, encoding="utf-8")
            (layout / "hosts.lua").write_text(HOSTS, encoding="utf-8")
            for module in ("cli",):
                source = ROOT / "lua" / (module + ".lua")
                if source.is_file():
                    shutil.copyfile(source, layout / source.name)
            if fixture:
                (path / "fixture.lua").write_text(STANDALONE, encoding="utf-8")
                command = [fixture, "fixture.lua", scenario]
            else:
                copied = path / filename
                shutil.copyfile(native, copied)
                command = [str(copied), "--home", str(path / "data"), "help", scenario]
            variables = os.environ | {"TMP": str(path), "TEMP": str(path), "TMPDIR": str(path)}
            variables.pop("CODEX_THREAD_ID", None)
            run = subprocess.run(command, cwd=path, env=variables, capture_output=True,
                                 encoding="utf-8", timeout=15)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        self.assertEqual(json.loads(run.stdout), {"case": scenario, "ok": True})

    def test_v3_01_single_precise_postcard(self):
        self.run_case("postcard")

    def test_v3_01_pickup_nonce_and_receipt_stay_scoped(self):
        self.run_case("pickup")

    def test_v3_04_rejects_unrequested_actions_without_blocking_text(self):
        self.run_case("chat")

    def test_v3_09_closes_invalid_workspace(self):
        self.run_case("invalid_scope")


    def test_v3_01_queue_uses_owned_turn_scope(self):
        self.run_case("queue")

    def test_v3_01_local_postcard_waits_for_active_queue_turn_to_finish(self):
        self.run_case("mixed")

    def test_v3_04_whoami_needs_matching_item_and_public_projection(self):
        self.run_case("whoami")

    def test_v3_09_rejects_nonempty_thread_history(self):
        self.run_case("existing_thread")


if __name__ == "__main__":
    unittest.main(verbosity=2)
