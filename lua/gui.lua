-- Dedicated stdio contract for a trusted native GUI adapter.
local B = require("bridge")
local C = require("common")
local Mail = require("mail")
local R = require("registry")
local S = require("service")

local G = {}
local proof_source = "native_gui"
local credential_ms = 15 * 60 * 1000
local maintenance_ms = 5000
local max_pending = 16
local max_line = 32768
local array_metatable = getmetatable(hj.array())

local function object_fields(value, allowed)
    if type(value) ~= "table" or getmetatable(value) == array_metatable then return false end
    for key in pairs(value) do
        if not allowed[key] then return false end
    end
    return true
end

local function bounded_text(value, limit)
    return type(value) == "string" and #value > 0 and #value <= limit and utf8.len(value)
        and not value:find("[%z\1-\31\127]")
end

local function expire(entries, now)
    for key, entry in pairs(entries) do
        if now < entry.issued or now >= entry.issued + credential_ms then entries[key] = nil end
    end
end

local function reserve(entries)
    local count = 0
    for _ in pairs(entries) do count = count + 1 end
    C.need(count < max_pending, "gui_pending_limit")
end

local function current_notice(state, verb, ref)
    local entry = state.notices[C.ref(ref)]
    C.need(entry and entry.verb == verb, "gui_notice_unavailable")
    return entry
end

local function prepare(state, verb, notice, action, ...)
    -- Reserve before starting an operation that might create persistent state.
    reserve(state.pending)
    local result = action(...)
    if result.final == nil then return result end
    local kind, ref, token = result.final:match("^HJPOST/1 ([A-Z]+) ([a-f0-9]+) ([a-f0-9]+)$")
    C.need(kind == verb and C.ref(ref) and C.ref(token), "gui_challenge_invalid")
    local notice_text = notice and notice.text
    for id, prior in pairs(state.pending) do
        if prior.final == result.final and prior.notice == notice_text then
            result.prepare_id = id
            return result
        end
    end
    local id = C.ref(hj.random())
    C.need(not state.pending[id], "gui_challenge_collision")
    state.pending[id] = {
        verb = verb, final = result.final, notice = notice_text,
        notice_ref = notice and notice.ref, issued = hj.now(),
    }
    result.prepare_id = id
    return result
end

local function whoami(state)
    local binding = R.by_thread(state.ctx.thread_id)
    local result = {
        thread_id = state.ctx.thread_id, platform = state.ctx.platform, kind = "gui",
        assigned = binding ~= nil, proof_source = proof_source,
    }
    if binding then
        result.role, result.identity, result.generation = binding.role, binding.identity, binding.generation
    end
    return result
end

local function next_notice(state, args)
    local expected_ref = args.ref and C.ref(args.ref)
    reserve(state.notices)
    local text = B.next(state.ctx, nil, expected_ref)
    if text == nil then return {state = "empty"} end
    local verb, ref = text:match("^HJPOST/1 ([A-Z]+) ([a-f0-9]+)$")
    C.need((verb == "BIND" or verb == "MAIL") and C.ref(ref), "gui_notice_invalid")
    if verb == "MAIL" then C.need(R.by_thread(state.ctx.thread_id), "gui_seat_unbound") end
    state.notices[ref] = {verb = verb, text = text, ref = ref, issued = hj.now()}
    return {state = "available", notice = text, ref = ref}
end

local no_args, ref_arg = {}, {ref = true}
local operations = {
    whoami = {args = no_args, public = true, run = whoami},
    next = {args = ref_arg, optional = true, public = true, run = next_notice},
    confirm = {args = ref_arg, public = true, run = function(state, args)
        local notice = current_notice(state, "BIND", args.ref)
        return prepare(state, "BOUND", notice, R.confirm, args.ref)
    end},
    inbox = {args = no_args, run = function() return S.inbox_status(Mail.inbox()) end},
    status = {args = ref_arg, run = function(_, args) return S.mail_status(Mail.status(C.ref(args.ref), false)) end},
    send = {args = {to_role = true, key = true, body = true}, run = function(state, args)
        return prepare(state, "SEND", nil, Mail.send, args.to_role, args.key, args.body)
    end},
    receive = {args = ref_arg, run = function(state, args)
        local notice = current_notice(state, "MAIL", args.ref)
        local result = Mail.receive(args.ref)
        notice.receipt_code, result.receipt_code = C.ref(result.receipt_code), nil
        return result
    end},
    ack = {args = ref_arg, run = function(state, args)
        local notice = current_notice(state, "MAIL", args.ref)
        C.need(notice.receipt_code, "gui_receive_required")
        return prepare(state, "ACK", notice, Mail.ack, args.ref, notice.receipt_code)
    end},
}

local function invoke(state, params)
    local operation = operations[params.operation]
    C.need(operation and object_fields(params.args, operation.args), "gui_invalid_arguments")
    for key in pairs(operation.args) do
        local value = params.args[key]
        C.need(type(value) == "string" or (operation.optional and value == nil), "gui_invalid_arguments")
    end
    if not operation.public then C.need(R.by_thread(state.ctx.thread_id), "gui_seat_unbound") end
    return operation.run(state, params.args)
end

local function record(state, params)
    C.need(bounded_text(params.turn_id, 256) and bounded_text(params.item_id, 256)
        and bounded_text(params.final, 160)
        and (params.notice == nil or bounded_text(params.notice, 160)), "gui_invalid_arguments")
    local id = C.ref(params.prepare_id)
    local pending = state.pending[id]
    C.need(pending and pending.final == params.final and pending.notice == params.notice, "gui_prepare_unavailable")
    if pending.verb ~= "BOUND" then C.need(R.by_thread(state.ctx.thread_id), "gui_seat_unbound") end
    C.need(B.record_gui(state.ctx, params.final, params.notice, state.native_id, params.turn_id, params.item_id),
        "gui_receipt_unavailable")
    state.pending[id] = nil
    if pending.notice_ref then state.notices[pending.notice_ref] = nil end
    return {state = "evidence_recorded", proof_source = proof_source}
end

local request_fields = {jsonrpc = true, id = true, method = true, params = true}
local methods = {
    ["gui/invoke"] = {fields = {native_id = true, operation = true, args = true}, run = invoke},
    ["gui/record"] = {
        fields = {native_id = true, prepare_id = true, turn_id = true, item_id = true, final = true, notice = true},
        run = record,
    },
}

local function emit(frame)
    hj.emit(hj.json(frame))
end

local function rpc_error(id, code, message, detail)
    emit({jsonrpc = "2.0", id = id or hj.null, error = {code = code, message = message, data = detail}})
end

local function process(state, request)
    if not object_fields(request, request_fields) or request.jsonrpc ~= "2.0"
        or type(request.method) ~= "string" then
        return rpc_error(nil, -32600, "Invalid request")
    end
    -- This profile accepts calls only. Peer notifications do not run operations.
    if request.id == nil then return end
    if math.type(request.id) ~= "integer" and not bounded_text(request.id, 64) then
        return rpc_error(nil, -32600, "Invalid request")
    end
    local method = methods[request.method]
    if not method then return rpc_error(request.id, -32601, "Method not found") end
    local ok, result = pcall(function()
        local params = request.params
        C.need(object_fields(params, method.fields), "gui_invalid_arguments")
        C.need(params.native_id == state.native_id, "gui_native_mismatch")
        B.check(state.ctx)
        return C.with_caller(state.ctx.thread_id, function() return method.run(state, params) end)
    end)
    if not ok then
        local detail = C.errcode(result, "gui_request_failed")
        if detail == "gui_invalid_arguments" then return rpc_error(request.id, -32602, "Invalid params", detail) end
        return rpc_error(request.id, -32000, "Adapter request failed", detail)
    end
    emit({jsonrpc = "2.0", id = request.id, result = result})
end

local function serve(state)
    emit({jsonrpc = "2.0", method = "gui/ready", params = {
        thread_id = state.ctx.thread_id, platform = state.ctx.platform, kind = "gui", proof_source = proof_source,
    }})
    while not hj.stopping() do
        local ok, line, status = pcall(hj.mcp_read, 1000)
        if not ok then
            if line == "mcp_input_invalid" or line == "mcp_input_too_large" then
                rpc_error(nil, -32700, "Parse error")
                return
            end
            error(line, 0)
        end
        if status == "eof" then return end
        local now = hj.now()
        expire(state.notices, now)
        expire(state.pending, now)
        if now < state.maintained or now >= state.maintained + maintenance_ms then
            B.maintain(state.ctx)
            state.maintained = now
        end
        if line ~= nil then
            if #line > max_line then
                rpc_error(nil, -32600, "Request too large")
            else
                local decoded, request = pcall(hj.decode, line)
                if decoded then process(state, request) else rpc_error(nil, -32700, "Parse error") end
            end
        else
            C.need(status == "idle" or hj.stopping(), "gui_input_io")
        end
    end
end

function G.run(_cfg, platform, title, scope, native_id)
    hj.mcp_mode()
    C.token(scope)
    C.need(type(native_id) == "string" and #native_id <= 160 and native_id:match("^[A-Za-z0-9_.:-]+$"),
        "invalid_gui_native_id")
    local ctx = B.attach_gui(platform, "gui", title, scope, native_id)
    local state = {ctx = ctx, native_id = native_id, notices = {}, pending = {}, maintained = hj.now()}
    local ok, result = pcall(serve, state)
    local closed, close_error = pcall(B.close, ctx)
    if not ok then error(result, 0) end
    if not closed then error(close_error, 0) end
    return {}
end

return G
