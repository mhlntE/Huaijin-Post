local C = require("common")
local R = {}

local authority = "local_operator"

function R.install()
    hj.sql([[
        CREATE TABLE registry_roster (
            thread_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source TEXT NOT NULL,
            present INTEGER NOT NULL CHECK (present IN (0, 1))
        ) STRICT
    ]])
    hj.sql([[
        CREATE TABLE registry_roles (
            role TEXT PRIMARY KEY,
            generation INTEGER NOT NULL CHECK (generation > 0)
        ) STRICT
    ]])
    hj.sql([[
        CREATE TABLE registry_appointments (
            ref TEXT PRIMARY KEY,
            role TEXT NOT NULL REFERENCES registry_roles(role),
            identity TEXT NOT NULL,
            thread_id TEXT NOT NULL REFERENCES registry_roster(thread_id),
            generation INTEGER NOT NULL CHECK (generation > 0),
            state TEXT NOT NULL CHECK (state IN ('pending', 'active', 'superseded', 'revoked')),
            proof TEXT,
            turn_id TEXT,
            item_id TEXT,
            CHECK (state = 'pending' OR proof IS NULL),
            CHECK ((turn_id IS NULL) = (item_id IS NULL)),
            CHECK (state <> 'active' OR turn_id IS NOT NULL),
            CHECK (state <> 'pending' OR turn_id IS NULL),
            UNIQUE (role, generation),
            UNIQUE (thread_id, turn_id, item_id)
        ) STRICT
    ]])
    hj.sql("CREATE UNIQUE INDEX registry_active_role ON registry_appointments(role) WHERE state = 'active'")
    hj.sql("CREATE UNIQUE INDEX registry_active_thread ON registry_appointments(thread_id) WHERE state = 'active'")
    hj.sql("CREATE UNIQUE INDEX registry_active_identity ON registry_appointments(identity) WHERE state = 'active'")
    hj.sql("CREATE UNIQUE INDEX registry_pending_role ON registry_appointments(role) WHERE state = 'pending'")
end

-- The caller owns the discovery transaction and updates its health record with this snapshot.
function R.replace(rows)
    C.need(type(rows) == "table", "invalid_roster")
    local seen = {}
    for _, row in ipairs(rows) do
        C.need(type(row) == "table" and type(row.title) == "string"
            and type(row.source) == "string" and row.source ~= "", "invalid_roster")
        local id = C.uuid(row.thread_id)
        C.need(not seen[id], "invalid_roster")
        seen[id] = true
        hj.sql([[
            INSERT INTO registry_roster(thread_id, title, source, present) VALUES (?, ?, ?, 1)
            ON CONFLICT(thread_id) DO UPDATE SET title = excluded.title, source = excluded.source, present = 1
            WHERE registry_roster.title <> excluded.title OR registry_roster.source <> excluded.source
                  OR registry_roster.present = 0
        ]], id, row.title, row.source)
    end
    local present = hj.sql("SELECT thread_id FROM registry_roster WHERE present = 1")
    for _, row in ipairs(present) do
        if not seen[row.thread_id] then
            hj.sql("UPDATE registry_roster SET present = 0 WHERE thread_id = ?", row.thread_id)
        end
    end
end

function R.roster()
    local rows = hj.sql([[
        SELECT t.thread_id, t.title, t.source, t.present, a.role, a.identity, a.generation,
               p.role AS pending_role
        FROM registry_roster t
        LEFT JOIN registry_appointments a ON a.thread_id = t.thread_id AND a.state = 'active'
        LEFT JOIN registry_appointments p ON p.thread_id = t.thread_id AND p.state = 'pending'
        ORDER BY t.title, t.thread_id
    ]])
    for _, row in ipairs(rows) do
        row.present = row.present == 1
        if row.role then
            row.authorization_source = authority
            row.state = "active"
        else
            row.state = row.pending_role and "pending" or "awaiting_authorization"
        end
    end
    return { threads = hj.array(rows) }
end

function R.present(thread_id)
    return C.one("SELECT 1 FROM registry_roster WHERE thread_id = ? AND present = 1", thread_id) ~= nil
end

local function public(row)
    if not row then return nil end
    return {
        ref = row.ref, role = row.role, identity = row.identity, thread_id = row.thread_id,
        generation = row.generation, state = row.state, authorization_source = authority,
        turn_id = row.turn_id, item_id = row.item_id,
    }
end

function R.by_role(role)
    return public(C.one("SELECT * FROM registry_appointments WHERE role = ? AND state = 'active'", role))
end

function R.by_thread(thread_id)
    return public(C.one("SELECT * FROM registry_appointments WHERE thread_id = ? AND state = 'active'", thread_id))
end

function R.whoami()
    local binding = R.by_thread(C.caller())
    C.need(binding, "binding_required")
    return binding
end

local function generation_value(value)
    if type(value) == "string" then
        C.need(value == "0" or value:match("^[1-9][0-9]*$"), "invalid_generation")
        value = tonumber(value)
    end
    C.need(math.type(value) == "integer" and value >= 0, "invalid_generation")
    return value
end

local function advance(role, from)
    C.need(from < math.maxinteger, "generation_exhausted")
    local generation = from + 1
    hj.sql([[
        INSERT INTO registry_roles(role, generation) VALUES (?, ?)
        ON CONFLICT(role) DO UPDATE SET generation = excluded.generation
    ]], role, generation)
    return generation
end

local function denied(kind, ref, reason)
    C.audit(kind, ref, reason)
    return { error = reason }
end

local function checked(result)
    C.need(not result.error, result.error)
    return result
end

local function retire_pending(role, state)
    local pending = C.one("SELECT ref FROM registry_appointments WHERE role = ? AND state = 'pending'", role)
    if not pending then return end
    hj.sql("UPDATE registry_appointments SET state = ?, proof = NULL WHERE ref = ?", state, pending.ref)
    hj.sql([[
        UPDATE outbox SET state = 'superseded', updated = ?
        WHERE ref = ? AND kind = 'binding' AND state <> 'confirmed'
    ]], hj.now(), pending.ref)
    C.audit("binding_retired", pending.ref, state)
end

local function retire_active(role, state)
    local active = R.by_role(role)
    if not active then return end
    hj.sql("UPDATE registry_appointments SET state = ? WHERE ref = ?", state, active.ref)
    hj.sql([[
        UPDATE outbox SET state = 'superseded', updated = ?
        WHERE kind = 'mail' AND role = ? AND target = ? AND generation = ?
              AND state IN ('queued_local', 'held', 'sending')
    ]], hj.now(), role, active.thread_id, active.generation)
    C.audit("binding_retired", active.ref, state)
end

function R.appoint(role, identity, thread_id, expected_generation)
    role, identity, thread_id = C.token(role), C.token(identity), C.uuid(thread_id)
    local expected = generation_value(expected_generation == nil and 0 or expected_generation)
    return checked(C.tx(function()
        local head = C.one("SELECT generation FROM registry_roles WHERE role = ?", role)
        local current = head and head.generation or 0
        if current ~= expected then return denied("appointment_denied", nil, "stale_generation") end
        if not R.present(thread_id) then return denied("appointment_denied", nil, "thread_not_present") end
        local conflict = C.one([[
            SELECT 1 FROM registry_appointments
            WHERE role <> ? AND state IN ('active', 'pending') AND (thread_id = ? OR identity = ?)
        ]], role, thread_id, identity)
        if conflict then return denied("appointment_denied", nil, "binding_conflict") end

        retire_pending(role, "superseded")
        local generation = advance(role, current)
        local ref = hj.random()
        hj.sql([[
            INSERT INTO registry_appointments(ref, role, identity, thread_id, generation, state)
            VALUES (?, ?, ?, ?, ?, 'pending')
        ]], ref, role, identity, thread_id, generation)
        C.enqueue("binding", ref, thread_id, role, generation)
        C.audit("binding_pending", ref, authority)
        return public({
            ref = ref, role = role, identity = identity, thread_id = thread_id,
            generation = generation, state = "pending",
        })
    end))
end

function R.revoke(role, expected_generation)
    role = C.token(role)
    local expected = generation_value(expected_generation)
    return checked(C.tx(function()
        local head = C.one("SELECT generation FROM registry_roles WHERE role = ?", role)
        if not head or head.generation ~= expected then
            return denied("revocation_denied", nil, "stale_generation")
        end
        retire_pending(role, "revoked")
        retire_active(role, "revoked")
        local generation = advance(role, head.generation)
        C.audit("role_revoked", nil, authority)
        return { role = role, generation = generation, state = "revoked" }
    end))
end

local pending_query = [[
    SELECT a.ref, a.role, a.thread_id, a.generation, a.proof
    FROM registry_appointments a
    JOIN registry_roles r ON r.role = a.role AND r.generation = a.generation
    JOIN outbox o ON o.ref = a.ref AND o.kind = 'binding' AND o.target = a.thread_id
                    AND o.role = a.role AND o.generation = a.generation
    WHERE a.state = 'pending' AND o.state IN ('sending', 'accepted', 'unknown')
]]

local function binding_final(row)
    return "HJPOST/1 BOUND " .. row.ref .. " " .. row.proof
end

function R.confirm(ref)
    ref = C.ref(ref)
    local caller = C.caller()
    return checked(C.tx(function()
        local row = C.one(pending_query .. " AND a.ref = ?", ref)
        if not row or row.thread_id ~= caller then
            return denied("binding_confirm_denied", ref, "binding_unavailable")
        end
        if not row.proof then
            row.proof = hj.random()
            hj.sql("UPDATE registry_appointments SET proof = ? WHERE ref = ?", row.proof, ref)
            C.audit("binding_proof_requested", ref, "target")
        end
        return { final = binding_final(row) }
    end))
end

local function binding_notice(ref)
    return "HJPOST/1 BIND " .. ref
end

function R.proofs()
    local rows = hj.sql(pending_query .. " AND a.proof IS NOT NULL ORDER BY a.ref")
    local requests = {}
    for i, row in ipairs(rows) do
        requests[i] = {
            ref = row.ref, thread_id = row.thread_id, final = binding_final(row), kind = "binding",
            notice = binding_notice(row.ref),
        }
    end
    return requests
end

local function evidence_id(value)
    return type(value) == "string" and #value > 0 and #value <= 256 and not value:find("%z")
end

function R.commit(request, evidence)
    if type(request) ~= "table" or request.kind ~= "binding" or type(evidence) ~= "table"
        or not evidence_id(evidence.turn_id) or not evidence_id(evidence.item_id) then
        return false
    end
    return C.tx(function()
        local row = C.one(pending_query .. " AND a.ref = ? AND a.proof IS NOT NULL", request.ref)
        if not row or row.thread_id ~= request.thread_id or binding_final(row) ~= request.final
            or request.notice ~= binding_notice(row.ref) then
            return false
        end
        local replay = C.one([[
            SELECT 1 FROM registry_appointments WHERE thread_id = ? AND turn_id = ? AND item_id = ?
        ]], row.thread_id, evidence.turn_id, evidence.item_id)
        if replay then return false end

        retire_active(row.role, "superseded")
        hj.sql([[
            UPDATE registry_appointments SET state = 'active', proof = NULL, turn_id = ?, item_id = ?
            WHERE ref = ?
        ]], evidence.turn_id, evidence.item_id, row.ref)
        hj.sql("UPDATE outbox SET state = 'confirmed', updated = ? WHERE ref = ?", hj.now(), row.ref)
        C.audit("binding_active", row.ref, "target_final")
        return true
    end)
end

function R.valid_outbox(row)
    if row.kind ~= "binding" then return false end
    return C.one([[
        SELECT 1 FROM registry_appointments a
        JOIN registry_roles r ON r.role = a.role AND r.generation = a.generation
        WHERE a.state = 'pending' AND a.ref = ? AND a.thread_id = ? AND a.role = ? AND a.generation = ?
    ]], row.ref, row.target, row.role, row.generation) ~= nil
end

function R.bindings()
    local rows = hj.sql([[
        SELECT r.role, r.generation AS head, a.ref, a.identity, a.thread_id, a.generation,
               a.state, a.turn_id, a.item_id
        FROM registry_roles r LEFT JOIN registry_appointments a ON a.role = r.role
        ORDER BY r.role, a.generation DESC
    ]])
    local bindings, history = {}, {}
    local role, head
    for _, row in ipairs(rows) do
        if row.role ~= role then
            role = row.role
            if row.generation == row.head then
                head = public(row)
            else
                head = { role = role, generation = row.head, state = "revoked" }
            end
            bindings[#bindings + 1] = head
        end
        if row.state == "active" and row.generation ~= row.head then
            head.active = public(row)
        elseif row.state == "superseded" or row.state == "revoked" then
            history[#history + 1] = public(row)
        end
    end
    return { bindings = hj.array(bindings), history = hj.array(history) }
end

return R
