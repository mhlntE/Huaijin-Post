local C = require("common")
local M = {}

local function uuid4(value)
    return type(value) == "string" and #value == 36
        and value:match("^[0-9a-f]+%-[0-9a-f]+%-4[0-9a-f]+%-[89ab][0-9a-f]+%-[0-9a-f]+$")
        and value:sub(9, 9) == "-" and value:sub(14, 14) == "-"
        and value:sub(19, 19) == "-" and value:sub(24, 24) == "-"
end

local function id_token(value)
    return type(value) == "string" and #value <= 128 and value:match("^[0-9A-Za-z_-]+$")
end

local function absolute(value)
    return type(value) == "string" and #value <= 32750
        and value:match("^[A-Za-z]:[/\\]") and not value:find("\0", 1, true)
end

local function same_workspace(left, right)
    return absolute(left) and absolute(right)
        and left:gsub("\\", "/"):lower() == right:gsub("\\", "/"):lower()
end

local function hex32(value)
    return value ~= nil and #value == 32 and value:match("^[0-9a-f]+$")
end

local function approved_notice(prompt, final, cli_route)
    if type(prompt) ~= "string" or #prompt ~= 46
        or type(final) ~= "string" or #final > 82 then return false end
    local verb, ref = prompt:match("^HJPOST/1 ([A-Z]+) ([a-f0-9]+)$")
    if cli_route then
        return hex32(ref) and (verb == "MAIL" or verb == "BIND") and final == "HJPOST/1 DONE " .. ref
    end
    local outcome, ref_final, token = final:match("^HJPOST/1 ([A-Z]+) ([a-f0-9]+) ([a-f0-9]+)$")
    if not hex32(ref) or not hex32(ref_final) or not hex32(token) then return false end
    return (verb == "BIND" and outcome == "BOUND" and ref == ref_final)
        or (verb == "MAIL" and outcome == "ACK")
end

local function array_length(value)
    if type(value) ~= "table" or #value > 512 then return nil end
    local count = #value
    for key in pairs(value) do
        if math.type(key) ~= "integer" or key < 1 or key > count then return nil end
    end
    for index = 1, count do
        if type(value[index]) ~= "table" then return nil end
    end
    return count
end

local function binding(view, options)
    return view.id == options.native_id
        and view.desktop_terminal_id == options.terminal_id
        and view.terminal_available == true
        and same_workspace(view.workspace, options.workspace)
        and id_token(view.generation)
        and not view.archived and not view.claude_desktop and not view.history_truncated
end

local function result(state, reason, turn_id)
    return {state = state, reason = reason, turn_id = turn_id, record_eligible = false}
end

local function reserve(native_id, request_id, notice, cli_route)
    return C.tx(function()
        if cli_route then C.need(cli_route(notice), "cage_gui_route_changed") end
        hj.sql([[
            CREATE TABLE IF NOT EXISTS cage_gui_submission (
                native_id TEXT NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                notice TEXT NOT NULL,
                PRIMARY KEY (native_id, notice)
            ) STRICT
        ]])
        return C.one([[
            INSERT INTO cage_gui_submission(native_id, request_id, notice)
            VALUES (?, ?, ?)
            ON CONFLICT DO NOTHING
            RETURNING request_id
        ]], native_id, request_id, notice) ~= nil
    end)
end
function M.connect(options, execute)
    if type(options) ~= "table" or options.visible_confirmed ~= true
        or not absolute(options.executable) or not absolute(options.workspace)
        or not uuid4(options.native_id) or not id_token(options.terminal_id)
        or math.type(options.timeout) ~= "integer" or options.timeout < 1 or options.timeout > 10000 then
        return nil, "cage_gui_binding_invalid"
    end
    local fixed = {
        executable = options.executable, workspace = options.workspace, native_id = options.native_id,
        terminal_id = options.terminal_id, timeout = options.timeout,
    }
    local cli_route = options.cli_route
    execute = execute or hj.client_run
    local attempted, prepared = false, nil

    local function request(post, payload)
        local path = post and ("/api/mobile/cli/sessions/" .. fixed.native_id .. "/messages")
            or ("/api/cli/sessions/" .. fixed.native_id)
        local argv = {"agent", "request", post and "POST" or "GET", path, "--scope", "local"}
        local stdin = ""
        if post then
            argv[7], argv[8] = "--input", "-"
            stdin = hj.json(payload)
        end
        local ok, exit, raw = pcall(execute, "claude-cage-gui", fixed.executable, argv, stdin,
            fixed.workspace, nil, fixed.timeout)
        if not ok or exit ~= 0 or type(raw) ~= "string" or #raw > 1024 * 1024 then
            return nil, "cage_gui_outcome_unknown"
        end
        local decoded, envelope = pcall(hj.decode, raw)
        if not decoded or type(envelope) ~= "table" or envelope.protocol ~= 1
            or envelope.version ~= "0.2.8"
            or (envelope.status ~= "completed" and envelope.status ~= "accepted")
            or type(envelope.data) ~= "table" or envelope.data.http_status ~= 200
            or type(envelope.data.body) ~= "table" then
            return nil, "cage_gui_outcome_unknown"
        end
        local view = envelope.data.body
        if not binding(view, fixed) then return nil, "cage_gui_binding_changed" end
        return view
    end

    local function send_once(authorization)
        if attempted then return nil, "cage_gui_already_attempted" end
        if type(authorization) ~= "table" or authorization.native_id ~= fixed.native_id
            or not uuid4(authorization.request_id) or authorization.request_id == fixed.native_id
            or not approved_notice(authorization.prompt, authorization.expected_final, cli_route) then
            return nil, "cage_gui_authorization_invalid"
        end
        local prior, failure = request(false)
        if prior == nil then return nil, failure end
        local count = array_length(prior.turns)
        if count == nil or prior.running ~= true or prior.can_send ~= true or prior.active or prior.paused then
            return nil, "cage_gui_target_unavailable"
        end
        for _, turn in ipairs(prior.turns) do
            if not id_token(turn.id) then return nil, "cage_gui_history_unknown" end
            if turn.prompt == authorization.prompt or turn.id == authorization.request_id then
                return nil, "cage_gui_notice_already_seen"
            end
        end
        local written, reserved = pcall(reserve, fixed.native_id, authorization.request_id, authorization.prompt, cli_route)
        if not written and (reserved == "cage_gui_route_changed" or reserved == "cli_notice_unavailable") then
            return nil, "cage_gui_route_changed"
        end
        if not written then return nil, "cage_gui_reservation_unavailable" end
        if not reserved then return nil, "cage_gui_notice_already_seen" end
        -- The short database transaction has committed before host I/O. A lost receipt keeps the entry.
        attempted = true
        local receipt, posted = request(true, {request_id = authorization.request_id, text = authorization.prompt})
        if receipt == nil then return nil, posted end
        if receipt.generation ~= prior.generation or receipt.acknowledged_request_id ~= authorization.request_id then
            return nil, "cage_gui_acceptance_unknown"
        end
        prepared = {
            generation = prior.generation, turns = prior.turns, count = count,
            prompt = authorization.prompt, final = authorization.expected_final,
        }
        return result("accepted", "cage_gui_turn_pending")
    end

    local function observe()
        if prepared == nil then return nil, "cage_gui_acceptance_unknown" end
        local view, failure = request(false)
        if view == nil then return nil, failure end
        if view.generation ~= prepared.generation then return nil, "cage_gui_binding_changed" end
        local count = array_length(view.turns)
        if count == nil or count < prepared.count or count > prepared.count + 1 then
            return nil, "cage_gui_history_unknown"
        end
        local candidate = view.turns[prepared.count + 1]
        for index, turn in ipairs(prepared.turns) do
            local current = view.turns[index]
            if current.id ~= turn.id or current.prompt ~= turn.prompt
                or current.text ~= turn.text or current.status ~= turn.status then
                return nil, "cage_gui_history_changed"
            end
            if candidate and candidate.id == turn.id then return nil, "cage_gui_history_unknown" end
        end
        if not candidate then return nil, "cage_gui_turn_pending" end
        if candidate.prompt ~= prepared.prompt or not id_token(candidate.id) then
            return nil, "cage_gui_turn_unknown"
        end
        if candidate.status == "running" or candidate.status == "queued" then return nil, "cage_gui_turn_pending" end
        if candidate.status ~= "completed" or candidate.text ~= prepared.final or candidate.truncated then
            return nil, "cage_gui_turn_unknown"
        end
        return result("turn_observed", nil, candidate.id)
    end

    return {send_once = send_once, observe = observe}
end

local function stdin_notice()
    local line = hj.mcp_read(5000)
    if type(line) ~= "string" or #line > 512 then return end
    local decoded, input = pcall(hj.decode, line)
    if not decoded or type(input) ~= "table" then return end
    for key in pairs(input) do
        if key ~= "notice" and key ~= "final" then return end
    end
    return input
end

function M.run(executable, workspace, native_id, terminal_id, request_id, authorization, scope, ref)
    local input, cli_route
    if scope then
        local B = require("bridge")
        local route = B.cli_notice("claude-cage", scope, ref)
        C.need(route.native_id == native_id, "cage_gui_binding_invalid")
        input = {notice = "HJPOST/1 " .. route.kind .. " " .. route.notice_ref,
            final = "HJPOST/1 DONE " .. route.notice_ref}
        cli_route = function(notice) return notice == input.notice and B.recheck_cli_notice(route) end
    end
    local adapter, failure = M.connect({
        executable = executable, workspace = workspace, native_id = native_id, terminal_id = terminal_id,
        visible_confirmed = authorization == "--authorize", timeout = 5000, cli_route = cli_route,
    })
    if adapter == nil then return result("unknown", failure) end
    input = input or stdin_notice()
    if not input then return result("unknown", "cage_gui_input_invalid") end
    local accepted
    accepted, failure = adapter.send_once({
        native_id = native_id, request_id = request_id, prompt = input.notice, expected_final = input.final,
    })
    if accepted == nil then return result("unknown", failure) end
    for _ = 1, 8 do
        if hj.stopping() then return result("accepted", "cage_gui_turn_pending") end
        local proof
        proof, failure = adapter.observe()
        if proof then return proof end
        if failure ~= "cage_gui_turn_pending" then return result("accepted", failure) end
        hj.sleep(750)
    end
    return accepted
end

return M
