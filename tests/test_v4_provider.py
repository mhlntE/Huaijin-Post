"""Synthetic CLI protocol contract for BDD V3-07 through V3-10."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
AREA = ROOT / ".local" / "v4" / "core"
MAIN = r'''
local loaded, P = pcall(require, "provider")

return function(args)
    assert(loaded, "provider_not_available")
    local workspace = "/fixture/隔离 workspace"
    local cfg = {workspace = workspace}
    local uuid = string.rep("a", 8) .. "-bbbb-4ccc-8ddd-" .. string.rep("e", 12)
    local other = string.rep("f", 8) .. uuid:sub(9)
    local prompt = "惰性明信片：首行\n第二行"
    local answer = "  example confirmation \nsecond line"
    local model = "example-model/preview"
    local mcp = '{"mcpServers":{}}'
    local paths = {
        antigravity = "/fixture/agy.exe", ["claude-code"] = "/fixture/claude.exe",
        dsh = "/fixture/dsh.cmd", ["workbuddy-code"] = "/fixture/bin/codebuddy",
        ["claude-cage-code"] = "/fixture/" .. "resources/" .. "cage.exe",
        ["grok-build"] = "/fixture/grok.exe",
        ["zcode-cli"] = "/fixture/zcode.cjs",
    }

    local function native(platform, id)
        if platform == "dsh" then return "session-" .. id end
        if platform == "zcode-cli" then return "sess_" .. id end
        return id
    end

    local function lines(...)
        local output = {}
        for _, frame in ipairs({...}) do output[#output + 1] = hj.json(frame) end
        return table.concat(output, "\r\n") .. "\r\n"
    end

    local function result(platform, id)
        if platform == "antigravity" then
            return lines({event = "init"}, {event = "step_update"},
                         {event = "result", result = {status = "SUCCESS", conversation_id = id, response = answer}})
        elseif platform == "dsh" then
            return lines({type = "session", sessionId = id, cwd = workspace},
                         {type = "text", text = answer, sessionId = id},
                         {type = "final", sessionId = id, reason = {kind = "completed"}, text = answer})
        elseif platform == "grok-build" then
            return hj.json({stopReason = "end_turn", text = answer, sessionId = id, requestId = "fixture-run"})
        elseif platform == "zcode-cli" then
            return hj.json({sessionId = id, traceId = "example-trace", turnId = "example-turn", response = answer,
                            projection = {status = "idle", turnCount = 1}})
        else
            return hj.json({type = "result", subtype = "success", is_error = false, result = answer, session_id = id})
        end
    end

    local prefixes = {
        antigravity = {"--no-server", "--sandbox", "--mode", "plan", "--print-timeout", "120s",
                       "--input-format", "stream-json", "--output-format", "stream-json"},
        ["claude-code"] = {"--bare", "--tools", "", "--strict-mcp-config", "--mcp-config", mcp,
                            "--setting-sources", "", "--print", "--output-format", "json"},
        ["claude-cage-code"] = {"claude", "--print", "--tools", "", "--strict-mcp-config", "--mcp-config", mcp,
                                 "--setting-sources", "", "--output-format", "json"},
        dsh = {"--profile", "headless", "--json", "--permission-mode", "read-only", "--approval-policy", "never"},
        ["workbuddy-code"] = {"-p", "--tools", "", "--strict-mcp-config", "--mcp-config", mcp,
                              "--setting-sources", "", "--output-format", "json"},
        ["grok-build"] = {"-p", "--output-format", "json", "--no-memory", "--no-subagents", "--tools", "",
                           "--disable-web-search", "--verbatim", "--sandbox", "enabled", "--deny", "*"},
        ["zcode-cli"] = {"--mode", "guarded", "--workflow-mode", "disabled", "--json", "--no-color",
                         "--disallowed-tools", "Bash,Read,Edit,Write,Agent,WebSearch,WebFetch,Task,Glob,Grep,TodoWrite,AskUserQuestion"},
    }

    local function verify_command(platform, chosen, previous)
        local expected = {table.unpack(prefixes[platform])}
        if chosen then
            expected[#expected + 1] = "--model"
            expected[#expected + 1] = chosen
        end
        if previous then
            local resume = platform == "antigravity" and "--conversation" or platform == "dsh" and "--session-id" or "--resume"
            expected[#expected + 1] = resume
            expected[#expected + 1] = previous
        end
        if platform == "dsh" then expected[#expected + 1] = "-" end
        hj.client_run = function(host, entry, argv, input, cwd, received_model, timeout)
            assert(host == platform and entry == paths[platform] and cwd == workspace, "wrong_client_scope")
            assert(received_model == chosen and timeout == 150000, "wrong_model_or_timeout")
            assert(#argv == #expected, "wrong_argv_count")
            for i, argument in ipairs(expected) do assert(argv[i] == argument, "wrong_argv") end
            if platform == "antigravity" then
                assert(input:sub(-1) == "\n" and not input:sub(1, -2):find("\n", 1, true), "bad_stream_input")
                local frame = hj.decode(input:sub(1, -2))
                assert(frame.event == "user" and frame.message.content == prompt, "wrong_stream_prompt")
            else
                assert(input == prompt, "plain_input_modified")
            end
            return 0, result(platform, native(platform, uuid))
        end
    end

    if args[2] == "round_trip" then
        for _, platform in ipairs({"antigravity", "claude-code", "dsh", "workbuddy-code", "grok-build", "claude-cage-code", "zcode-cli"}) do
            local chosen = platform ~= "dsh" and platform ~= "claude-cage-code" and platform ~= "zcode-cli" and model or nil
            verify_command(platform, chosen, nil)
            local first = P.exchange(cfg, platform, paths[platform], chosen, nil, prompt)
            assert(first.text == answer and first.native_id == native(platform, uuid), "first_result")
            verify_command(platform, chosen, first.native_id)
            local later = P.exchange(cfg, platform, paths[platform], chosen, first.native_id, prompt)
            assert(later.text == answer and later.native_id == first.native_id, "resumed_result")
        end
    elseif args[2] == "cage_boundaries" then
        local platform = "claude-cage-code"
        local path = paths[platform]
        local called = false
        hj.client_run = function() called = true; return 0, result(platform, uuid) end
        local ok, code = pcall(P.exchange, cfg, platform, path, model, nil, prompt)
        assert(not ok and code == "client_invalid" and not called, "cage_model_must_not_start")

        local function deny(stdout, previous, expected)
            hj.client_run = function() return 0, stdout end
            local accepted, failure = pcall(P.exchange, cfg, platform, path, nil, previous, prompt)
            assert(not accepted and failure == expected, "cage_response_guard")
        end
        deny(result(platform, other), uuid, "client_session_mismatch")
        deny(result(platform, uuid) .. result(platform, uuid), nil, "client_output_invalid")
        deny(hj.json(hj.array({hj.decode(result(platform, uuid))})), nil, "client_output_invalid")
        deny(hj.json({type = "result", subtype = "success", is_error = true, result = answer,
                      session_id = uuid}), nil, "client_failed")
        deny(hj.json({type = "result", subtype = "success", is_error = false, result = answer,
                      session_id = uuid, error = "fixture cage error"}), nil, "client_failed")
    elseif args[2] == "zcode_boundaries" then
        local platform = "zcode-cli"
        local path = paths[platform]
        local original = native(platform, uuid)
        local calls = 0
        hj.client_run = function() calls = calls + 1; return 0, result(platform, original) end
        local function exchange(chosen, previous)
            return pcall(P.exchange, cfg, platform, path, chosen, previous, prompt)
        end
        for _, model_override in ipairs({model, ""}) do
            local accepted, code = exchange(model_override)
            assert(not accepted and code == "client_invalid", "zcode_model_guard")
        end
        for _, invalid in ipairs({uuid, "--continue", original:upper(), original .. "x"}) do
            local accepted, code = exchange(nil, invalid)
            assert(not accepted and code == "client_invalid", "zcode_resume_id_guard")
        end
        assert(calls == 0, "zcode_no_spawn_for_invalid_request")

        local good = result(platform, original)
        local function deny(stdout, previous, expected)
            hj.client_run = function() return 0, stdout end
            local accepted, code = exchange(nil, previous)
            assert(not accepted and code == expected, "zcode_response_guard")
        end
        local function alter(key, value)
            local object = hj.decode(good)
            object[key] = value
            return hj.json(object)
        end
        deny(good .. good, original, "client_output_invalid")
        deny(good:sub(1, -2) .. ',"sessionId":"example-other"}', original, "client_output_invalid")
        deny(hj.json(hj.array({hj.decode(good)})), original, "client_output_invalid")
        deny(result(platform, native(platform, other)), original, "client_session_mismatch")
        deny(result(platform, original:upper()), nil, "client_output_invalid")
        deny(alter("type", "error"), nil, "client_failed")
        deny(alter("error", "example denied"), nil, "client_failed")
        deny(alter("is_error", true), nil, "client_failed")
        deny(alter("projection", {status = "running", turnCount = 1}), nil, "client_failed")
        deny(alter("projection", {status = "idle", turnCount = 1, error = "example model error"}), nil, "client_failed")
        for _, invalid in ipairs({hj.null, hj.array(), {}}) do
            deny(alter("projection", invalid), nil, "client_output_invalid")
        end
        for _, invalid in ipairs({0, -1, 0.5, "1"}) do
            deny(alter("projection", {status = "idle", turnCount = invalid}), nil, "client_output_invalid")
        end
        for _, key in ipairs({"traceId", "turnId"}) do
            for _, invalid in ipairs({"", "   ", string.rep("x", 257), "bad\nlabel", false}) do
                deny(alter(key, invalid), nil, "client_output_invalid")
            end
        end
        deny(alter("response", hj.null), nil, "client_output_invalid")
        deny(alter("response", ""), nil, "client_output_invalid")
    elseif args[2] == "antigravity_line_ending" then
        local marker = "HJPOST/1 READY " .. string.rep("7", 32)
        assert(#marker == 47 and #(marker .. "\n") == 48)
        local cases = {
            {marker .. "\n", marker},
            {marker .. "\r\n", marker},
            {marker, marker},
            {marker .. " \n", marker .. " "},
            {"prefix " .. marker .. "\n", "prefix " .. marker},
            {marker .. "\n\n", marker .. "\n\n"},
            {marker .. "\r\n\n", marker .. "\r\n\n"},
            {"prefix\n" .. marker .. "\n", "prefix\n" .. marker .. "\n"},
            {marker .. "\r", marker .. "\r"},
        }
        for _, pair in ipairs(cases) do
            hj.client_run = function()
                return 0, lines({event = "init"}, {event = "result", result = {
                    status = "SUCCESS", conversation_id = uuid, response = pair[1],
                }})
            end
            local actual = P.exchange(cfg, "antigravity", paths.antigravity, nil, uuid, prompt)
            assert(actual.text == pair[2], "antigravity_line_ending_contract")
        end
        for _, platform in ipairs({"claude-code", "dsh", "workbuddy-code", "grok-build"}) do
            local id = native(platform, uuid)
            if platform == "dsh" then
                hj.client_run = function()
                    return 0, lines({type = "session", sessionId = id, cwd = workspace},
                                    {type = "final", sessionId = id, reason = {kind = "completed"}, text = marker .. "\n"})
                end
            elseif platform == "grok-build" then
                hj.client_run = function()
                    return 0, hj.json({stopReason = "end_turn", text = marker .. "\n", sessionId = id})
                end
            else
                hj.client_run = function()
                    return 0, hj.json({type = "result", subtype = "success", is_error = false,
                                      result = marker .. "\n", session_id = id})
                end
            end
            local chosen = platform == "claude-code" and model or nil
            assert(P.exchange(cfg, platform, paths[platform], chosen, id, prompt).text == marker .. "\n",
                   "unrelated_provider_line_ending_changed")
        end
    elseif args[2] == "workbuddy_arrays" then
        local platform = "workbuddy-code"
        local first = {{
            type = "message", message = {content = "fixture non-final content", session_id = other},
        }, {type = "file-history-snapshot"}, {type = "reasoning"}, {type = "message"}}
        local terminal = hj.decode(result(platform, uuid))
        local function exchange(previous, frames)
            hj.client_run = function(host, entry, argv)
                assert(host == platform and entry == paths[platform], "workbuddy_wrong_route")
                if previous then
                    assert(argv[#argv - 1] == "--resume" and argv[#argv] == previous, "workbuddy_wrong_resume")
                end
                return 0, hj.json(hj.array(frames))
            end
            return P.exchange(cfg, platform, paths[platform], model, previous, prompt)
        end

        local opening = {table.unpack(first)}
        opening[#opening + 1] = terminal
        local started = exchange(nil, opening)
        assert(started.native_id == uuid and started.text == answer, "workbuddy_did_not_read_unique_final")
        local resumed = {table.unpack(first)}
        for _, event in ipairs(first) do resumed[#resumed + 1] = event end
        resumed[#resumed + 1] = terminal
        local later = exchange(uuid, resumed)
        assert(later.native_id == uuid and later.text == answer, "workbuddy_did_not_resume_unique_final")
        local concise = exchange(uuid, {{type = "message"}, terminal})
        assert(concise.native_id == uuid and concise.text == answer, "workbuddy_reasoning_was_required")
    elseif args[2] == "workbuddy_array_rejections" then
        local platform = "workbuddy-code"
        local terminal = hj.decode(result(platform, uuid))
        local foreign = hj.decode(result(platform, other))
        local message = {type = "message"}
        local function deny(frames, expected, previous, provider)
            provider = provider or platform
            hj.client_run = function() return 0, hj.json(hj.array(frames)) end
            local ok, code = pcall(P.exchange, cfg, provider, paths[provider], model, previous, prompt)
            assert(not ok and code == expected, "workbuddy_array_guard")
        end

        deny({}, "client_output_invalid")
        deny({message}, "client_output_invalid")
        deny({terminal, message}, "client_output_invalid")
        deny({terminal, terminal}, "client_output_invalid")
        deny({message, terminal, message, terminal}, "client_output_invalid")
        deny({hj.null, terminal}, "client_output_invalid")
        deny({hj.array(), terminal}, "client_output_invalid")
        deny({{type = "tool_result"}, terminal}, "client_output_invalid")
        deny({{type = "system"}, terminal}, "client_output_invalid")
        deny({{type = "message", result = "fixture pseudo-result"}, terminal}, "client_output_invalid")
        deny({{type = "message", session_id = other}, terminal}, "client_session_mismatch")
        deny({{type = "reasoning", sessionId = other}, terminal}, "client_session_mismatch")
        deny({{type = "message", session_id = false}, terminal}, "client_output_invalid")
        deny({message, foreign}, "client_session_mismatch", uuid)
        deny({{type = "error"}, terminal}, "client_failed")
        deny({{type = "message", error = "fixture failure"}, terminal}, "client_failed")
        deny({{type = "message", is_error = true}, terminal}, "client_failed")
        deny({message, {type = "result", subtype = "error", is_error = true,
                       session_id = uuid, result = answer}}, "client_failed")
        deny({message, {type = "result", subtype = "success", is_error = false,
                       session_id = uuid, result = answer, error = "fixture failure"}}, "client_failed")
        deny({message, terminal}, "client_output_invalid", uuid, "claude-code")
        deny({message, terminal}, "client_output_invalid", uuid, "grok-build")

        local too_many = {}
        for i = 1, 8192 do too_many[i] = message end
        too_many[#too_many + 1] = terminal
        deny(too_many, "client_output_invalid")
        hj.client_run = function() return 0, string.rep("x", 8388609) end
        local ok, code = pcall(P.exchange, cfg, platform, paths[platform], model, uuid, prompt)
        assert(not ok and code == "client_output_too_large", "workbuddy_array_bytes_unbounded")
    elseif args[2] == "invalid_input" then
        local function deny(platform, entry, chosen, id, text, expected)
            local called = false
            hj.client_run = function() called = true error("unexpected_client") end
            local ok, current = pcall(P.exchange, cfg, platform, entry, chosen, id, text)
            assert(not ok and current == expected and not called, "unsafe_input_invoked_client")
        end
        deny("unknown", paths.dsh, nil, nil, prompt, "client_unsupported")
        deny("dsh", paths.dsh, model, nil, prompt, "client_invalid")
        deny("claude-code", paths["claude-code"], nil, nil, prompt, "client_invalid")
        deny("antigravity", "relative/agy.exe", nil, nil, prompt, "client_invalid")
        deny("grok-build", paths["grok-build"], "--unexpected", nil, prompt, "client_invalid")
        deny("dsh", paths.dsh, nil, uuid, prompt, "client_invalid")
        deny("workbuddy-code", paths["workbuddy-code"], nil, "arbitrary-title", prompt, "client_invalid")
        deny("grok-build", paths["grok-build"], nil, nil, "/shell-like shortcut", "client_invalid")
    elseif args[2] == "bad_results" then
        local function deny(platform, expected_id, status, output, expected)
            local calls = 0
            hj.client_run = function()
                calls = calls + 1
                return status, output
            end
            local ok, current = pcall(P.exchange, cfg, platform, paths[platform],
                                      platform == "claude-code" and model or nil, expected_id, prompt)
            assert(not ok and current == expected and calls == 1, "malformed_output_accepted")
        end
        deny("antigravity", nil, 0, lines({event = "init"}, {event = "result", result = {
            status = "FAILURE", conversation_id = uuid, response = answer,
        }}), "client_failed")
        deny("antigravity", nil, 0, result("antigravity", uuid) .. hj.json({event = "step_update"}),
            "client_output_invalid")
        deny("antigravity", nil, 0, lines({event = "step_update"}), "client_output_invalid")
        deny("dsh", nil, 0, lines({type = "session", sessionId = native("dsh", uuid), cwd = workspace},
                                  {type = "final", sessionId = native("dsh", other),
                                   reason = {kind = "completed"}, text = answer}), "client_session_mismatch")
        deny("dsh", nil, 0, lines({type = "session", sessionId = native("dsh", uuid), cwd = workspace},
                                  {type = "final", sessionId = native("dsh", uuid),
                                   reason = {kind = "error"}, text = answer}), "client_failed")
        deny("dsh", nil, 0, lines({type = "session", sessionId = native("dsh", uuid), cwd = workspace .. "/outside"},
                                  {type = "final", sessionId = native("dsh", uuid),
                                   reason = {kind = "completed"}, text = answer}), "client_session_mismatch")
        deny("claude-code", nil, 0, hj.json({type = "result", subtype = "success",
            is_error = true, session_id = uuid, result = answer}), "client_failed")
        deny("workbuddy-code", uuid, 0, result("workbuddy-code", other), "client_session_mismatch")
        deny("grok-build", nil, 0, hj.json({stopReason = "max_tokens", sessionId = uuid,
            text = answer}), "client_failed")
        deny("grok-build", nil, 7, result("grok-build", uuid), "client_failed")
        deny("grok-build", nil, 0, "fixture-not-json", "client_output_invalid")

        hj.client_run = function() error("fixture-account-secret", 0) end
        local ok, code = pcall(P.exchange, cfg, "grok-build", paths["grok-build"], nil, nil, prompt)
        assert(not ok and code == "client_failed", "upstream_error_leaked")
        hj.client_run = function() error("client_auth_required", 0) end
        ok, code = pcall(P.exchange, cfg, "claude-code", paths["claude-code"], model, nil, prompt)
        assert(not ok and code == "client_auth_required", "auth_failure_not_preserved")
        hj.client_run = function() error("client_login_required", 0) end
        for _, platform in ipairs({"workbuddy-code", "grok-build"}) do
            ok, code = pcall(P.exchange, cfg, platform, paths[platform], nil, nil, prompt)
            assert(not ok and code == "client_login_required", "login_required_code_not_preserved")
        end
    else
        error("unknown_fixture_case", 0)
    end
    return {case = args[2]}
end
'''
STANDALONE = r'''
package.path = "lua/?.lua"
local values, next_frame = {}, 0
hj = {
    null = {},
    array = function(value) return setmetatable(value or {}, {__metatable = false}) end,
    json = function(value)
        next_frame = next_frame + 1
        local frame = "synthetic-frame-" .. next_frame
        values[frame] = value
        return frame
    end,
    decode = function(frame)
        frame = frame:match("^%s*(.-)%s*$")
        assert(values[frame], "invalid_fixture_json")
        return values[frame]
    end,
}
local run = assert(loadfile("lua/main.lua"))()
local result = run({"help", arg[1]})
print('{"ok":true,"case":"' .. result.case .. '"}')
'''


class ProviderTest(unittest.TestCase):
    def run_provider(self, scenario):
        filename = "hjpost.exe" if os.name == "nt" else "hjpost"
        native = Path(os.environ.get("HJPOST_TEST_EXE", ROOT / ".local" / "v4" / "build" / filename))
        standalone = os.environ.get("HJPOST_TEST_LUA")
        if not standalone and not native.is_file():
            self.skipTest("V4 runtime is not built")
        if not AREA.resolve().is_relative_to(ROOT):
            raise RuntimeError("Provider fixture directory must remain inside the project")
        AREA.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=AREA) as directory:
            path = Path(directory)
            layout = path / "lua"
            layout.mkdir()
            (layout / "main.lua").write_text(MAIN, encoding="utf-8")
            source = ROOT / "lua" / "provider.lua"
            if source.is_file():
                shutil.copyfile(source, layout / source.name)
            if standalone:
                (path / "fixture.lua").write_text(STANDALONE, encoding="utf-8")
                command = [standalone, "fixture.lua", scenario]
            else:
                binary = path / filename
                shutil.copyfile(native, binary)
                command = [str(binary), "--home", str(path / "data"), "help", scenario]
            variables = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR") if key in os.environ}
            variables.update({"TMP": str(path), "TEMP": str(path), "TMPDIR": str(path)})
            run = subprocess.run(command, cwd=path, env=variables, encoding="utf-8",
                                 capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        self.assertEqual(json.loads(run.stdout), {"case": scenario, "ok": True})

    def test_v3_07_official_routes_start_and_resume(self):
        self.run_provider("round_trip")

    def test_v3_09_cage_rejects_model_overrides_and_unverified_results(self):
        self.run_provider("cage_boundaries")

    def test_v4_05_zcode_rejects_model_overrides_and_unverified_results(self):
        self.run_provider("zcode_boundaries")

    def test_v3_07_antigravity_removes_only_a_single_line_terminator(self):
        self.run_provider("antigravity_line_ending")

    def test_v3_07_workbuddy_array_reads_one_final_on_start_and_resume(self):
        self.run_provider("workbuddy_arrays")

    def test_v3_09_v3_10_workbuddy_array_rejects_unverified_or_excess_events(self):
        self.run_provider("workbuddy_array_rejections")

    def test_v3_08_v3_09_invalid_inputs_do_not_start_clients(self):
        self.run_provider("invalid_input")

    def test_v3_09_v3_10_only_completed_verified_results_are_returned(self):
        self.run_provider("bad_results")


if __name__ == "__main__":
    unittest.main(verbosity=2)
