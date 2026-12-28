local C = {}
local scoped_caller, scoped_transaction

function C.need(condition, code)
    if not condition then error(code, 0) end
end

function C.errcode(value, fallback)
    if type(value) == "string" and #value <= 64 and value:match("^[a-z][a-z0-9_]*$") then
        return value
    end
    return fallback
end

local function transaction(begin, fn)
    hj.sql(begin)
    local ok, result
    if scoped_transaction then
        ok, result = pcall(scoped_transaction, fn)
    else
        ok, result = pcall(fn)
    end
    if ok then
        local committed, commit_error = pcall(hj.sql, "COMMIT")
        if committed then return result end
        result = commit_error
    end
    pcall(hj.sql, "ROLLBACK")
    error(result, 0)
end

function C.tx(fn)
    return transaction("BEGIN IMMEDIATE", fn)
end

function C.snapshot(fn)
    return transaction("BEGIN", fn)
end

function C.one(sql, ...)
    local rows = hj.sql(sql, ...)
    return rows[1]
end

function C.token(value)
    C.need(type(value) == "string" and #value <= 96 and value:match("^[A-Za-z0-9][A-Za-z0-9_.:-]*$"),
        "invalid_token")
    return value
end

function C.is_uuid(value)
    if type(value) ~= "string" or #value ~= 36 then return false end
    local a, b, c, d, e = value:match("^([0-9a-f]+)%-([0-9a-f]+)%-([0-9a-f]+)%-([0-9a-f]+)%-([0-9a-f]+)$")
    return a ~= nil and #a == 8 and #b == 4 and #c == 4 and #d == 4 and #e == 12
end

function C.uuid(value)
    C.need(C.is_uuid(value), "invalid_uuid")
    return value
end

function C.ref(value)
    C.need(type(value) == "string" and #value == 32 and value:match("^[0-9a-f]+$"), "invalid_ref")
    return value
end

function C.caller()
    local caller = scoped_caller or hj.thread_id
    C.need(caller ~= nil, "caller_missing")
    C.need(C.is_uuid(caller), "caller_invalid")
    return caller
end

function C.with_caller(thread_id, fn, in_transaction)
    C.uuid(thread_id)
    local previous, transaction_scope = scoped_caller, scoped_transaction
    scoped_caller, scoped_transaction = thread_id, in_transaction
    local ok, result = pcall(fn)
    scoped_caller, scoped_transaction = previous, transaction_scope
    if not ok then error(result, 0) end
    return result
end

function C.integer(value, min, max, error_code)
    local invalid = error_code or "invalid_number"
    if type(value) == "string" then
        C.need(value:match("^[0-9]+$"), invalid)
        value = tonumber(value)
    end
    C.need(math.type(value) == "integer" and value >= min and value <= max, invalid)
    return value
end

function C.audit(kind, ref, detail)
    if ref ~= nil then C.ref(ref) end
    hj.sql("INSERT INTO audit(at, kind, ref, detail) VALUES (?, ?, ?, ?)",
        hj.now(), C.token(kind), ref, C.token(detail))
end

function C.enqueue(kind, ref, target, role, generation)
    C.need(kind == "binding" or kind == "mail", "invalid_outbox_kind")
    local now = hj.now()
    hj.sql([[
        INSERT INTO outbox(ref, kind, target, role, generation, state, created, updated)
        VALUES (?, ?, ?, ?, ?, 'queued_local', ?, ?)
    ]], C.ref(ref), kind, C.uuid(target), C.token(role), C.integer(generation, 1, math.maxinteger), now, now)
end

function C.install()
    hj.sql([[
        CREATE TABLE audit (
            id INTEGER PRIMARY KEY,
            at INTEGER NOT NULL,
            kind TEXT NOT NULL,
            ref TEXT,
            detail TEXT NOT NULL
        ) STRICT
    ]])
    hj.sql("CREATE INDEX audit_ref ON audit (ref, id)")
    hj.sql([[
        CREATE TABLE outbox (
            ref TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('binding', 'mail')),
            target TEXT NOT NULL,
            role TEXT NOT NULL,
            generation INTEGER NOT NULL CHECK (generation > 0),
            state TEXT NOT NULL CHECK (state IN (
                'queued_local', 'sending', 'accepted', 'unknown', 'unavailable', 'held',
                'superseded', 'confirmed'
            )),
            created INTEGER NOT NULL,
            updated INTEGER NOT NULL,
            queue_id TEXT
        ) STRICT
    ]])
    hj.sql("CREATE INDEX outbox_schedule ON outbox (state, updated, ref)")
end

return C
