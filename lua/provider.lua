local P = {}

local TIMEOUT_MS = 150000
local MAX_TEXT_BYTES = 1048576
local MAX_OUTPUT_BYTES = 8388608
local MAX_STREAM_EVENTS = 8192
local MAX_RESULT_ID_BYTES = 256
local EMPTY_MCP = '{"mcpServers":{}}'
local HEX = "[0-9a-f]"
local UUID = "^" .. HEX:rep(8) .. ("%-" .. HEX:rep(4)):rep(3) .. "%-" .. HEX:rep(12) .. "$"

local profiles = {
    antigravity = {
        args = {"--no-server", "--sandbox", "--mode", "plan", "--print-timeout", "120s",
                "--input-format", "stream-json", "--output-format", "stream-json"},
        resume = "--conversation",
    },
    ["claude-code"] = {
        args = {"--bare", "--tools", "", "--strict-mcp-config", "--mcp-config", EMPTY_MCP,
                "--setting-sources", "", "--print", "--output-format", "json"},
        resume = "--resume",
    },
    ["claude-cage-code"] = {
        args = {"claude", "--print", "--tools", "", "--strict-mcp-config", "--mcp-config", EMPTY_MCP,
                "--setting-sources", "", "--output-format", "json"},
        resume = "--resume",
    },
    dsh = {
        args = {"--profile", "headless", "--json", "--permission-mode", "read-only",
                "--approval-policy", "never"},
        resume = "--session-id",
    },
    ["workbuddy-code"] = {
        args = {"-p", "--tools", "", "--strict-mcp-config", "--mcp-config", EMPTY_MCP,
                "--setting-sources", "", "--output-format", "json"},
        resume = "--resume",
    },
    ["grok-build"] = {
        args = {"-p", "--output-format", "json", "--no-memory", "--no-subagents", "--tools", "",
                "--disable-web-search", "--verbatim", "--sandbox", "enabled", "--deny", "*"},
        resume = "--resume",
    },
    ["zcode-cli"] = {
        args = {"--mode", "guarded", "--workflow-mode", "disabled", "--json", "--no-color",
                "--disallowed-tools", "Bash,Read,Edit,Write,Agent,WebSearch,WebFetch,Task,Glob,Grep,TodoWrite,AskUserQuestion"},
        resume = "--resume",
        fixed_model = true,
    },
}

local client_errors = {
    client_invalid = true, client_unsupported = true, client_unavailable = true,
    client_auth_required = true, client_login_required = true, client_timeout = true, client_output_invalid = true,
    client_output_too_large = true, client_failed = true, client_io = true, no_memory = true,
}

local function valid_text(value, limit)
    return type(value) == "string" and #value <= limit and value:find("%S") ~= nil and
           not value:find("\0", 1, true) and utf8.len(value) ~= nil
end

local function absolute_path(value)
    if not valid_text(value, 32768) or value:find("[%c]") then return false end
    return value:match("^[A-Za-z]:[/\\]") ~= nil or value:match("^\\\\[^\\]+\\[^\\]+") ~= nil or
           value:sub(1, 1) == "/"
end

local function workspace_key(value)
    if not absolute_path(value) then return nil end
    if value:match("^[A-Za-z]:[/\\]") then
        return value:sub(1, 1):upper() .. value:sub(2):gsub("\\", "/")
    end
    if value:sub(1, 2) == "\\\\" then return (value:gsub("\\", "/")) end
    return value
end

local function valid_model(value)
    return type(value) == "string" and #value <= 96 and value:match("^[A-Za-z0-9][A-Za-z0-9_./:%-]*$") ~= nil
end

local function valid_id(platform, id)
    if type(id) ~= "string" then return false end
    if platform == "dsh" then
        if id:sub(1, 8) ~= "session-" then return false end
        id = id:sub(9)
    elseif platform == "zcode-cli" then
        if id:sub(1, 5) ~= "sess_" then return false end
        id = id:sub(6)
    end
    return #id == 36 and id:match(UUID) ~= nil
end

local function object(value)
    return type(value) == "table" and value ~= hj.null and getmetatable(value) ~= false
end

local function array(value)
    return type(value) == "table" and value ~= hj.null and getmetatable(value) == false
end

local function decode(raw, allow_array)
    local ok, value = pcall(hj.decode, raw)
    if not ok or not (object(value) or (allow_array and array(value))) then error("client_output_invalid", 0) end
    return value
end

local function stream(stdout, selector, first, last)
    local opening, terminal, count
    for line in (stdout .. "\n"):gmatch("([^\n]*)\n") do
        if line:find("%S") then
            if terminal then error("client_output_invalid", 0) end
            count = (count or 0) + 1
            if count > MAX_STREAM_EVENTS then error("client_output_invalid", 0) end
            local record = decode(line)
            local event = record[selector]
            if event == "error" then error("client_failed", 0) end
            if type(event) ~= "string" or event == "" then error("client_output_invalid", 0) end
            if not opening then
                if event ~= first then error("client_output_invalid", 0) end
                opening = record
            elseif event == first then
                error("client_output_invalid", 0)
            elseif event == last then
                terminal = record
            end
        end
    end
    if not terminal then error("client_output_invalid", 0) end
    return opening, terminal
end

local workbuddy_events = {message = true, ["file-history-snapshot"] = true, reasoning = true}
local workbuddy_session_keys = {"session_id", "sessionId"}

local function reported_error(event)
    return event.is_error == true or (event.error ~= nil and event.error ~= hj.null)
end

local function workbuddy_session(event, expected)
    for _, key in ipairs(workbuddy_session_keys) do
        local id = event[key]
        if id ~= nil then
            if not valid_id("workbuddy-code", id) then error("client_output_invalid", 0) end
            if id ~= expected then error("client_session_mismatch", 0) end
        end
    end
end

local function workbuddy_result(stdout)
    local response = decode(stdout, true)
    if not array(response) then return response end

    local count = #response
    local final = response[count]
    if count == 0 or count > MAX_STREAM_EVENTS or not object(final) or final.type ~= "result"
        or not valid_id("workbuddy-code", final.session_id) then
        error("client_output_invalid", 0)
    end
    workbuddy_session(final, final.session_id)
    -- Historical frames can repeat on resume. Check their envelopes without reading their payloads.
    for i = 1, count - 1 do
        local event = response[i]
        if not object(event) then error("client_output_invalid", 0) end
        if event.type == "error" or reported_error(event) then error("client_failed", 0) end
        if not workbuddy_events[event.type] or event.result ~= nil
            or (event.is_error ~= nil and type(event.is_error) ~= "boolean") then
            error("client_output_invalid", 0)
        end
        workbuddy_session(event, final.session_id)
    end
    return final
end

local function valid_result_id(value)
    return valid_text(value, MAX_RESULT_ID_BYTES) and not value:find("[%c]")
end

local function zcode_result(result)
    local projection = result.projection
    if result.type == "error" or reported_error(result) then error("client_failed", 0) end
    if not object(projection) or type(projection.status) ~= "string"
        or (result.is_error ~= nil and type(result.is_error) ~= "boolean")
        or (projection.is_error ~= nil and type(projection.is_error) ~= "boolean") then
        error("client_output_invalid", 0)
    end
    if projection.status ~= "idle" or reported_error(projection) then error("client_failed", 0) end
    if math.type(projection.turnCount) ~= "integer" or projection.turnCount < 1
        or not valid_result_id(result.traceId) or not valid_result_id(result.turnId) then
        error("client_output_invalid", 0)
    end
    return result.sessionId, result.response
end

local function parse_result(platform, stdout, workspace)
    if platform == "antigravity" then
        local _, terminal = stream(stdout, "event", "init", "result")
        local result = terminal.result
        if not object(result) or type(result.status) ~= "string" then error("client_output_invalid", 0) end
        if result.status ~= "SUCCESS" then error("client_failed", 0) end
        local response = result.response
        if type(response) == "string" then
            -- The CLI adds a text-line terminator to a single-line response.
            response = response:match("^([^\r\n]+)\r?\n$") or response
        end
        return result.conversation_id, response
    elseif platform == "dsh" then
        local session, final = stream(stdout, "type", "session", "final")
        if not valid_id(platform, session.sessionId) or not valid_id(platform, final.sessionId) then
            error("client_output_invalid", 0)
        end
        if session.sessionId ~= final.sessionId or workspace_key(session.cwd) ~= workspace_key(workspace) then
            error("client_session_mismatch", 0)
        end
        if not object(final.reason) or final.reason.kind ~= "completed" then error("client_failed", 0) end
        return final.sessionId, final.text
    end

    local result = platform == "workbuddy-code" and workbuddy_result(stdout) or decode(stdout)
    if platform == "zcode-cli" then
        return zcode_result(result)
    elseif platform == "grok-build" then
        if type(result.stopReason) ~= "string" then error("client_output_invalid", 0) end
        if result.stopReason ~= "end_turn" or (result.error ~= nil and result.error ~= hj.null) then
            error("client_failed", 0)
        end
        return result.sessionId, result.text
    end

    -- Claude Code, Cage Claude, and WorkBuddy Code share terminal result fields.
    if result.type ~= "result" or type(result.is_error) ~= "boolean" or type(result.subtype) ~= "string" then
        error("client_output_invalid", 0)
    end
    if result.is_error or result.subtype ~= "success" or
       ((platform == "workbuddy-code" or platform == "claude-cage-code") and reported_error(result)) then
        error("client_failed", 0)
    end
    return result.session_id, result.result
end

local function invocation(platform, profile, model, native_id, text)
    local argv = {table.unpack(profile.args)}
    if model then
        argv[#argv + 1] = "--model"
        argv[#argv + 1] = model
    end
    if native_id then
        argv[#argv + 1] = profile.resume
        argv[#argv + 1] = native_id
    end
    if platform == "dsh" then argv[#argv + 1] = "-" end
    if platform == "antigravity" then
        return argv, hj.json({event = "user", message = {content = text}}) .. "\n"
    end
    return argv, text
end

function P.exchange(cfg, platform, entry, model, native_id, text)
    local profile = type(platform) == "string" and profiles[platform]
    if not profile or type(hj.client_run) ~= "function" then error("client_unsupported", 0) end
    if not object(cfg) or not absolute_path(cfg.workspace) or not absolute_path(entry) or
       not valid_text(text, MAX_TEXT_BYTES) or text:match("^%s*/") or
       (model ~= nil and not valid_model(model)) or (platform == "claude-code" and not model) or
       ((platform == "dsh" or platform == "claude-cage-code" or profile.fixed_model) and model ~= nil) or
       (native_id ~= nil and not valid_id(platform, native_id)) then
        error("client_invalid", 0)
    end
    local argv, input = invocation(platform, profile, model, native_id, text)
    local ok, status, stdout = pcall(hj.client_run, platform, entry, argv, input, cfg.workspace, model, TIMEOUT_MS)
    if not ok then
        error(type(status) == "string" and client_errors[status] and status or "client_failed", 0)
    end
    if math.type(status) ~= "integer" or status ~= 0 then error("client_failed", 0) end
    if type(stdout) == "string" and #stdout > MAX_OUTPUT_BYTES then error("client_output_too_large", 0) end
    if not valid_text(stdout, MAX_OUTPUT_BYTES) then error("client_output_invalid", 0) end
    local confirmed, answer = parse_result(platform, stdout, cfg.workspace)
    if not valid_id(platform, confirmed) or not valid_text(answer, MAX_OUTPUT_BYTES) then
        error("client_output_invalid", 0)
    end
    if native_id and confirmed ~= native_id then error("client_session_mismatch", 0) end
    return {native_id = confirmed, text = answer}
end

return P
