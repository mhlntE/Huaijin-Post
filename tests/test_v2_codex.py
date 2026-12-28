"""Bounded Codex discovery and receipt checks for REG-01, CDX-03 and SAFE-01."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
AREA = ROOT / ".local" / "v2" / "roster"
MAIN = r'''
local adapter_loaded, adapter = pcall(require, "codex")
local workspace = "/fixture/项目 with space"
local cfg = {cli = "/fixture/codex", workspace = workspace, prefix = "Project [A] "}
local notice = "HJPOST/1 MAIL " .. string.rep("b", 32)
local proof = "HJPOST/1 ACK " .. string.rep("c", 32) .. " " .. string.rep("d", 32)

local function thread_id(n)
    return string.format("%08x-0000-7000-8000-%012x", n, n)
end

local function row(n, title)
    return {id = thread_id(n), cwd = workspace, name = title or cfg.prefix .. n,
            source = "vscode", preview = "synthetic secret"}
end

local function final(n, phase, text)
    return {type = "agentMessage", id = "fixture-final-" .. n, phase = phase, text = text}
end

local function user(n, text)
    return {type = "userMessage", id = "fixture-user-" .. n, content = {{type = "text", text = text}}}
end

local function turn(n, items, status, view)
    return {id = "fixture-turn-" .. n, status = status or "completed",
            itemsView = view or "full", items = items}
end

local function check_list(cli, method, params)
    assert(cli == cfg.cli and method == "thread/list", "roster_method")
    assert(params.cwd == workspace and params.searchTerm == cfg.prefix and
           params.currentAccountOnly == true and params.useStateDbOnly == true, "roster_scope")
    assert(#params.sourceKinds == 3 and params.sourceKinds[1] == "cli" and
           params.sourceKinds[2] == "vscode" and params.sourceKinds[3] == "appServer", "roster_source")
    assert(type(params.limit) == "number" and params.limit > 0, "roster_limit")
end

local function discover()
    local count = 0
    hj.rpc = function(cli, method, params)
        check_list(cli, method, params)
        count = count + 1
        if count == 1 then
            assert(params.cursor == nil, "roster_cursor")
            local data = {row(14, "Before " .. cfg.prefix .. "skip")}
            for n = 1, 6 do data[#data + 1] = row(n) end
            return {data = data, nextCursor = "cursor-two"}
        elseif count == 2 then
            assert(params.cursor == "cursor-two", "roster_cursor")
            local data = {}
            for n = 7, 13 do data[#data + 1] = row(n) end
            return {data = data, nextCursor = hj.null}
        end
        error("unexpected_roster_request", 0)
    end
    local rows = adapter.discover(cfg)
    assert(count == 2 and #rows == 13, "roster_completeness")
    for i, item in ipairs(rows) do
        assert(item.thread_id == thread_id(i) and item.source == "vscode" and
               item.title == cfg.prefix .. i and item.preview == nil, "roster_output")
    end
    hj.rpc = function(cli, method, params)
        check_list(cli, method, params)
        return {data = hj.array(), nextCursor = hj.null}
    end
    assert(#adapter.discover(cfg) == 0, "complete_empty_roster")
end

local function invalid_roster()
    local function run(first, second)
        local count = 0
        hj.rpc = function(cli, method, params)
            check_list(cli, method, params)
            count = count + 1
            return count == 1 and first or second
        end
        assert(not pcall(adapter.discover, cfg), "accepted_bad_roster")
    end
    local other = row(1)
    other.cwd = workspace .. " other"
    run({data = {other}, nextCursor = hj.null})
    local unsupported = row(1)
    unsupported.source = "unknown"
    run({data = {unsupported}, nextCursor = hj.null})
    run({data = {row(1)}, nextCursor = "again"}, {data = {row(1)}, nextCursor = hj.null})
    run({data = hj.array(), nextCursor = "again"}, {data = hj.array(), nextCursor = "again"})
    run({data = {row(1)}, nextCursor = true})
    run({data = hj.null, nextCursor = hj.null})
    run({data = {}, nextCursor = hj.null})
end

local function bounded_proof()
    local function verify(rows, probe_notice)
        local calls = 0
        hj.rpc = function(cli, method, params)
            calls = calls + 1
            assert(cli == cfg.cli and method == "thread/turns/list", "proof_method")
            assert(params.threadId == thread_id(1) and params.itemsView == "full" and
                   params.sortDirection == "desc" and params.deferImages == true and
                   params.cursor == nil and params.limit > 0 and params.limit <= 6, "proof_scope")
            return {data = rows, nextCursor = "not_for_proofs"}
        end
        local evidence = adapter.prove(cfg, thread_id(1), proof, probe_notice)
        assert(calls == 1, "proof_read_budget")
        return evidence
    end

    local tool = {type = "commandExecution", id = "fixture-tool", status = "completed"}
    local matching = turn(1, {user(1, notice), final(2, "commentary", proof), tool,
                              final(1, "final_answer", proof)})
    local evidence = verify({matching}, notice)
    assert(evidence and evidence.turn_id == "fixture-turn-1" and
           evidence.item_id == "fixture-final-1" and evidence.text == nil, "proof_evidence")
    local previous_output = {type = "functionCallOutput", id = "fixture-output", name = "fixture"}
    assert(verify({turn(1, {previous_output, tool, final(1, "final_answer", proof)})}, nil), "proof_send")

    local function reject(rows)
        assert(verify(rows, notice) == nil, "accepted_unproven_receipt")
    end
    reject({turn(1, {user(1, notice), user(2, proof)})})
    reject({turn(1, {user(1, notice), final(1, hj.null, proof)})})
    reject({turn(1, {user(1, notice), final(1, "partial_answer", proof)})})
    reject({turn(1, {user(1, notice), final(1, "final_answer", proof)}, "inProgress")})
    reject({turn(1, {user(1, notice), final(1, "final_answer", proof)}, "completed", "summary")})
    reject({turn(1, {user(1, notice), final(1, "final_answer", " " .. proof)})})
    reject({turn(1, {user(1, notice), final(1, "final_answer", proof), final(2, "final_answer", "different")})})
    reject({turn(1, {final(1, "final_answer", proof), user(1, notice)})})
    reject({turn(1, {final(1, "final_answer", proof)}), turn(2, {user(1, notice)})})
    reject({matching, turn(2, {user(2, notice), final(2, "final_answer", proof)})})
end

local issued_at = 1200500

local function timed(n, time, items)
    local entry = turn(n, items or {final(n, "final_answer", "different")})
    entry.startedAt = time and time - 10
    entry.completedAt = time
    return entry
end

local function verify_query(cli, method, params)
    assert(cli == cfg.cli and method == "thread/turns/list" and
           params.itemsView == "full" and params.deferImages == true and
           params.sortDirection == "desc" and params.limit == 6, "recovery_scope")
end

local function recover_older_proof()
    local expected = {thread_id(1), thread_id(1), thread_id(2), thread_id(2), thread_id(1), thread_id(1)}
    local cursors = {false, "page-two", false, "other-two", false, "page-three"}
    local calls = 0
    local first, second = {}, {}
    for i = 1, 6 do
        first[i] = timed(40 - i, 1250 - i)
        second[i] = timed(30 - i, 1240 - i)
    end
    local older = timed(17, 1200, {user(17, notice), final(17, "final_answer", proof)})
    local unrelated = timed(21, 1225, {user(21, notice), final(21, "final_answer", proof .. " other")})
    hj.rpc = function(cli, method, params)
        verify_query(cli, method, params)
        calls = calls + 1
        assert(calls <= #expected and params.threadId == expected[calls] and
               (params.cursor or false) == cursors[calls], "recovery_cursor_scope")
        if params.cursor == "page-two" then
            return {data = second, nextCursor = "page-three"}
        elseif params.cursor == "page-three" then
            return {data = {older}, nextCursor = hj.null}
        elseif params.cursor == "other-two" then
            return {data = {unrelated}, nextCursor = hj.null}
        end
        return {data = first, nextCursor = params.threadId == thread_id(1) and "page-two" or "other-two"}
    end
    assert(adapter.prove(cfg, thread_id(1), proof, notice, issued_at) == nil and calls == 2,
           "recovery_first_scan")
    local other = adapter.prove(cfg, thread_id(2), proof .. " other", notice, issued_at)
    assert(other and other.turn_id == "fixture-turn-21", "recovery_other_target")
    local evidence = adapter.prove(cfg, thread_id(1), proof, notice, issued_at)
    assert(evidence and evidence.turn_id == "fixture-turn-17" and
           evidence.item_id == "fixture-final-17" and calls == 6, "recovery_missed_older_proof")
end

local function bounded_recovery_failures()
    local function run(number, first, second, expected_calls, expected_result)
        local calls = 0
        hj.rpc = function(cli, method, params)
            calls = calls + 1
            verify_query(cli, method, params)
            assert(params.threadId == thread_id(number), "recovery_wrong_target")
            assert(calls <= expected_calls, "recovery_time_or_request_budget")
            if params.cursor == nil then return first end
            assert(params.cursor == "older", "recovery_changed_cursor")
            if second == "lost" then error("fixture_cursor_expired", 0) end
            return second
        end
        local ok, evidence = pcall(adapter.prove, cfg, thread_id(number), proof, notice, issued_at)
        assert(calls == expected_calls, "recovery_wrong_call_count")
        if type(expected_result) == "string" and expected_result:sub(1, 6) == "codex_" then
            assert(not ok and evidence == expected_result, "recovery_wrong_failure_code")
        elseif expected_result then
            assert(ok and evidence and evidence.turn_id == expected_result, "recovery_missing_hot_proof")
        else
            assert(ok and evidence == nil, "recovery_accepted_invalid_proof")
        end
    end
    local function matching(n, time)
        return timed(n, time, {user(n, notice), final(n, "final_answer", proof)})
    end
    run(11, {data = {matching(11, 1200)}, nextCursor = "older"}, nil, 1, "fixture-turn-11")
    run(12, {data = {matching(12, 1199)}, nextCursor = "older"}, nil, 1)
    run(13, {data = {timed(133, 1210)}, nextCursor = "older"},
            {data = {matching(134, 1180)}, nextCursor = "do-not-walk"}, 2)
    run(14, {data = {timed(144, 1210, {user(144, notice)})}, nextCursor = "older"},
            {data = {timed(145, 1206, {final(145, "final_answer", proof)})}, nextCursor = hj.null}, 2)
    run(15, {data = {timed(155, 1210)}, nextCursor = "older"},
            {data = {matching(156, 1206)}, nextCursor = "older"}, 2, "codex_invalid_proof_cursor")
    run(16, {data = {timed(166, 1210)}, nextCursor = "older"},
            {data = {matching(166, 1206)}, nextCursor = hj.null}, 2, "codex_invalid_proof_page")
    run(17, {data = {matching(177, nil)}, nextCursor = "older"}, nil, 1, "codex_proof_timestamps_unavailable")
    run(18, {data = {timed(188, 1220)}, nextCursor = "older"},
            "lost", 2, "codex_proof_cursor_unavailable")
    run(19, {data = {matching(199, 1210), timed(198, nil)}, nextCursor = hj.null},
            nil, 1, "codex_proof_timestamps_unavailable")
end

local function recovery_limits()
    local calls, show_proof = 0, false
    hj.rpc = function(cli, method, params)
        calls = calls + 1
        verify_query(cli, method, params)
        assert(params.threadId == thread_id(30), "recovery_limit_target")
        if params.cursor == nil then
            local head = show_proof and {user(30, notice), final(30, "final_answer", proof)} or nil
            return {data = {timed(30, 1300, head)}, nextCursor = "cursor-1"}
        end
        local page = assert(tonumber(params.cursor:match("^cursor%-(%d+)$")))
        return {data = {timed(300 + page, 1201)}, nextCursor = "cursor-" .. (page + 1)}
    end
    local function poll() return adapter.prove(cfg, thread_id(30), proof, notice, issued_at) end
    for _ = 1, 62 do
        assert(poll() == nil, "unexpected_recovery_evidence")
    end
    local ok, err = pcall(poll)
    assert(not ok and err == "codex_proof_scan_limit" and calls == 126, "recovery_max_page_limit")
    assert(poll() == nil and calls == 127, "recovery_cooldown_reads_only_the_head")
    show_proof = true
    assert(poll().turn_id == "fixture-turn-30" and calls == 128, "recovery_cooldown_does_not_block_fresh")
end

local cases = {discover = discover, invalid_roster = invalid_roster, bounded_proof = bounded_proof,
               recover_older_proof = recover_older_proof, bounded_recovery_failures = bounded_recovery_failures,
               recovery_limits = recovery_limits}
return function(args)
    assert(adapter_loaded, "codex_adapter_not_available")
    cases[args[2]]()
    return {case = args[2]}
end
'''
STANDALONE = r'''
package.path = "lua/?.lua"
local array_marker = {}
local function now() return 1251000 end
hj = {
    null = {},
    now = now,
    array = function(value) return setmetatable(value or {}, array_marker) end,
    json = function(value) return getmetatable(value) == array_marker and "[]" or "{}" end,
}
local test = assert(loadfile("lua/main.lua"))()
local report = test({"codex-unit", arg[1]})
print('{"ok":true,"case":"' .. report.case .. '"}')
'''


class CodexAdapterTest(unittest.TestCase):
    def run_case(self, scenario):
        filename = "hjpost.exe" if os.name == "nt" else "hjpost"
        native = Path(os.environ.get("HJPOST_TEST_EXE", ROOT / ".local" / "build" / filename))
        fixture = os.environ.get("HJPOST_TEST_LUA")
        if not fixture and not native.is_file():
            self.skipTest("V2 runtime is not built")
        if not AREA.resolve().is_relative_to(ROOT):
            raise RuntimeError("Codex adapter fixture path must remain in the project")
        AREA.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=AREA) as directory:
            path = Path(directory)
            layout = path / "lua"
            layout.mkdir()
            (layout / "main.lua").write_text(MAIN, encoding="utf-8")
            source = ROOT / "lua" / "codex.lua"
            if source.is_file():
                shutil.copyfile(source, layout / "codex.lua")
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

    def test_reg_01_complete_literal_prefix_roster(self):
        self.run_case("discover")

    def test_reg_01_rejects_ambiguous_snapshots(self):
        self.run_case("invalid_roster")

    def test_cdx_03_safe_01_requires_unique_completed_final_from_target(self):
        self.run_case("bounded_proof")


    def test_cdx_03_resumes_older_proof_pages_independently(self):
        self.run_case("recover_older_proof")

    def test_safe_01_recovery_rejects_wrong_windows_and_broken_cursors(self):
        self.run_case("bounded_recovery_failures")


    def test_safe_01_recovery_limits_extra_history_without_blocking_fresh_proof(self):
        self.run_case("recovery_limits")


if __name__ == "__main__":
    unittest.main(verbosity=2)
