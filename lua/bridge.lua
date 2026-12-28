local C = require("common")
local R = require("registry")
local M = require("mail")
local B = {}

local lease_ms = 240000
local renewal_margin_ms = 60000
local busy_retry_ms = 75
-- One verified model reply can outlast a 20-second writer lock.
local receipt_write_attempts = 5
local station_platform = {
    antigravity = true, dsh = true, ["claude-code"] = true, ["claude-cage-code"] = true,
    ["workbuddy-code"] = true, ["grok-build"] = true, ["zcode-cli"] = true,
}
local mcp_platform = {
    workbuddy = true, ["claude-desktop"] = true, zcode = true, ["claude-cage"] = true,
    ["antigravity-desktop"] = true, ["dsh-desktop"] = true, ["grok-desktop"] = true,
}
local outbox_kind = { BIND = "binding", MAIL = "mail" }
local notice_for = { binding = "BIND", mail = "MAIL" }
local issued_kind = {
    BOUND = "binding_proof_requested", SEND = "mail_authorizing",
    ACK = "mail_ack_pending", CLAIM = "mail_pickup_pending",
}

function B.install()
    hj.sql([[
        CREATE TABLE bridge_endpoints (
            thread_id TEXT PRIMARY KEY REFERENCES managed_hosts(thread_id),
            platform TEXT NOT NULL,
            native_id TEXT NOT NULL,
            model TEXT,
            epoch TEXT,
            lease_generation INTEGER NOT NULL CHECK (lease_generation > 0),
            leased_from INTEGER,
            lease_until INTEGER,
            UNIQUE (platform, native_id),
            CHECK ((epoch IS NULL AND leased_from IS NULL AND lease_until IS NULL)
                OR (epoch IS NOT NULL AND leased_from IS NOT NULL AND lease_until IS NOT NULL
                    AND lease_until > leased_from))
        ) STRICT
    ]])
    hj.sql([[
        CREATE TABLE bridge_work (
            serial INTEGER PRIMARY KEY,
            queue_id TEXT NOT NULL UNIQUE,
            ref TEXT NOT NULL UNIQUE REFERENCES outbox(ref),
            thread_id TEXT NOT NULL REFERENCES bridge_endpoints(thread_id),
            claimed_lease INTEGER,
            discarded INTEGER NOT NULL DEFAULT 0 CHECK (discarded IN (0, 1)),
            CHECK (claimed_lease IS NULL OR discarded = 0)
        ) STRICT
    ]])
    hj.sql([[
        CREATE INDEX bridge_work_pending ON bridge_work(thread_id, serial)
        WHERE claimed_lease IS NULL AND discarded = 0
    ]])
    hj.sql([[
        CREATE TABLE bridge_receipts (
            evidence_id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL REFERENCES bridge_endpoints(thread_id),
            issued_event INTEGER NOT NULL UNIQUE REFERENCES audit(id),
            recorded_at INTEGER NOT NULL
        ) STRICT
    ]])
end

local function uuid()
    local raw = C.ref(hj.random())
    local variant = string.format("%x", 8 | (tonumber(raw:sub(17, 17), 16) & 3))
    return raw:sub(1, 8) .. "-" .. raw:sub(9, 12) .. "-4" .. raw:sub(14, 16)
        .. "-" .. variant .. raw:sub(18, 20) .. "-" .. raw:sub(21)
end

local endpoint_query = [[
    SELECT e.thread_id, e.platform, e.native_id, e.model, e.epoch, e.lease_generation,
           e.leased_from, e.lease_until, h.platform AS host_platform, h.kind, h.title
    FROM bridge_endpoints e LEFT JOIN managed_hosts h ON h.thread_id = e.thread_id
]]

local function scoped_kind(kind)
    return kind == "gui" or kind == "widget"
end

local function supported(platform, kind)
    return (kind == "station" and station_platform[platform])
        or ((kind == "mcp" or scoped_kind(kind)) and mcp_platform[platform])
end

local function scoped_id(value)
    return type(value) == "string" and #value <= 160 and value:match("^[A-Za-z0-9_.:-]+$") ~= nil
end

-- The non-token prefix separates scoped endpoints from legacy model and MCP IDs.
local function pack_pair(prefix, first, second)
    return prefix .. #first .. ":" .. first .. second
end

local function unpack_pair(value, prefix, max_first)
    if type(value) ~= "string" or value:sub(1, #prefix) ~= prefix then return end
    local length, data = value:sub(#prefix + 1):match("^([1-9][0-9]?[0-9]?):(.+)$")
    local bytes = tonumber(length)
    if not bytes or bytes > max_first or #data <= bytes then return end
    return data:sub(1, bytes), data:sub(bytes + 1)
end

local function kind_prefix(kind)
    return "@" .. kind .. ":"
end

local function check_metadata(row)
    C.need(row.host_platform == row.platform and supported(row.platform, row.kind), "bridge_origin_conflict")
    if scoped_kind(row.kind) then
        local scope, native = unpack_pair(row.native_id, kind_prefix(row.kind), 96)
        C.need(scope and scoped_id(native) and pcall(C.token, scope), "bridge_origin_conflict")
        row.scope, row.native_id = scope, native
    end
end

local function endpoint(thread_id)
    local row = C.one(endpoint_query .. " WHERE e.thread_id = ?", thread_id)
    if row then check_metadata(row) end
    return row
end

local function online(row, now)
    return row.epoch ~= nil and now >= row.leased_from and now < row.lease_until
end

local function context(row, epoch)
    return {
        thread_id = row.thread_id, platform = row.platform, kind = row.kind, title = row.title,
        model = row.model, native_id = row.native_id, epoch = epoch, scope = row.scope,
    }
end

local function same_endpoint(row, ctx)
    return row and row.platform == ctx.platform and row.kind == ctx.kind
        and row.native_id == ctx.native_id and row.model == ctx.model and row.title == ctx.title
        and row.scope == ctx.scope
end

local function require_lease(ctx, now)
    C.need(type(ctx) == "table" and C.is_uuid(ctx.thread_id) and type(ctx.epoch) == "string",
        "bridge_lease_lost")
    local row = endpoint(ctx.thread_id)
    C.need(same_endpoint(row, ctx) and row.epoch == ctx.epoch and online(row, now), "bridge_lease_lost")
    return row
end

local function validate_title(title)
    C.need(type(title) == "string" and #title <= 1024 and utf8.len(title)
        and title:find("[^%s]") and not title:find("[%z\1-\31\127]"), "bridge_invalid_title")
end

local function create_worker(platform, kind, title, model, key)
    local id, epoch, now = uuid(), hj.random(), hj.now()
    C.need(not C.one([[
        SELECT 1 FROM managed_hosts WHERE thread_id = ?
        UNION ALL SELECT 1 FROM registry_roster WHERE thread_id = ?
    ]], id, id), "bridge_thread_conflict")
    hj.sql("INSERT INTO managed_hosts(thread_id, platform, kind, title, created) VALUES (?, ?, ?, ?, ?)",
        id, platform, kind, title, now)
    hj.sql([[
        INSERT INTO bridge_endpoints(thread_id, platform, native_id, model, epoch,
            lease_generation, leased_from, lease_until) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
    ]], id, platform, key, model, epoch, now, now + lease_ms)
    return context(endpoint(id), epoch)
end

local function reopen_worker(row)
    local now = hj.now()
    C.need(not row.epoch or row.lease_until <= now, "bridge_worker_active")
    C.need(row.lease_generation < math.maxinteger, "bridge_generation_exhausted")
    local epoch = hj.random()
    hj.sql([[
        UPDATE bridge_endpoints SET epoch = ?, lease_generation = lease_generation + 1,
            leased_from = ?, lease_until = ? WHERE thread_id = ?
    ]], epoch, now, now + lease_ms, row.thread_id)
    return context(row, epoch)
end

function B.attach(platform, kind, title, model, native_id)
    C.need(not scoped_kind(kind) and supported(platform, kind), "bridge_unsupported_platform")
    validate_title(title)
    if kind == "mcp" then
        C.need(model == nil and native_id == nil, "bridge_invalid_connection")
        native_id = hj.random()
    else
        native_id = C.token(native_id)
        C.need(platform ~= "zcode-cli" or model == nil, "bridge_invalid_model")
        C.need(model == nil or (type(model) == "string" and #model <= 96
            and model:match("^[A-Za-z0-9][A-Za-z0-9_./:%-]*$")), "bridge_invalid_model")
    end
    return C.tx(function()
        C.need(not C.one("SELECT 1 FROM bridge_endpoints WHERE platform = ? AND native_id = ?", platform, native_id),
            "bridge_native_conflict")
        return create_worker(platform, kind, title, model, native_id)
    end)
end

function B.attach_gui(platform, kind, title, scope, native_id)
    C.need(scoped_kind(kind) and supported(platform, kind), "bridge_unsupported_platform")
    validate_title(title)
    scope = C.token(scope)
    C.need(scoped_id(native_id), "bridge_invalid_connection")
    local key = pack_pair(kind_prefix(kind), scope, native_id)
    return C.tx(function()
        local row = C.one(endpoint_query .. " WHERE e.platform = ? AND e.native_id = ?", platform, key)
        if not row then return create_worker(platform, kind, title, nil, key) end
        check_metadata(row)
        C.need(row.kind == kind and row.scope == scope and row.native_id == native_id, "bridge_origin_conflict")
        C.need(kind == "gui", "bridge_native_conflict")
        C.need(row.title == title, "bridge_endpoint_mismatch")
        return reopen_worker(row)
    end)
end

function B.lookup(thread_id)
    local row = endpoint(C.uuid(thread_id))
    C.need(row and row.kind == "station", "bridge_station_unavailable")
    return context(row)
end

function B.reopen(ctx)
    C.need(type(ctx) == "table" and C.is_uuid(ctx.thread_id), "bridge_station_unavailable")
    return C.tx(function()
        local row = endpoint(ctx.thread_id)
        C.need(same_endpoint(row, ctx) and row.kind == "station", "bridge_station_unavailable")
        return reopen_worker(row)
    end)
end

function B.check(ctx)
    require_lease(ctx, hj.now())
    return true
end

local function retry_busy(action)
    local ok, result = pcall(action)
    if ok then return result end
    if result == "database_busy" and not hj.stopping() then
        hj.sleep(busy_retry_ms)
        if not hj.stopping() then return action() end
    end
    error(result, 0)
end

local function poll_write(ctx, action, attempts, defer_locked)
    for attempt = 1, attempts do
        local entered = false
        local ok, result = pcall(C.tx, function()
            entered = true
            return action()
        end)
        if ok then return result end
        -- An error after BEGIN can make the outcome ambiguous. Only retry a failed BEGIN.
        if entered or result ~= "database_busy" or hj.stopping() then error(result, 0) end
        B.check(ctx)
        if attempt == attempts then
            if defer_locked then return nil end
            error(result, 0)
        end
        hj.sleep(busy_retry_ms)
        if hj.stopping() then error(result, 0) end
    end
end

local function renew(ctx, due_only)
    return poll_write(ctx, function()
        local now = hj.now()
        local row = require_lease(ctx, now)
        if due_only and row.lease_until - now > renewal_margin_ms then return false end
        hj.sql("UPDATE bridge_endpoints SET lease_until = ? WHERE thread_id = ?", now + lease_ms, row.thread_id)
        return true
    end, due_only and 1 or 2, due_only)
end

function B.beat(ctx)
    renew(ctx, false)
end

function B.maintain(ctx)
    local now = hj.now()
    local row = require_lease(ctx, now)
    if row.lease_until - now > renewal_margin_ms then return false end
    return renew(ctx, true) == true
end

function B.close(ctx)
    if type(ctx) ~= "table" or not C.is_uuid(ctx.thread_id) or type(ctx.epoch) ~= "string" then return false end
    local _, changed = hj.sql([[
        UPDATE bridge_endpoints SET epoch = NULL, leased_from = NULL, lease_until = NULL
        WHERE thread_id = ? AND epoch = ?
    ]], ctx.thread_id, ctx.epoch)
    return changed == 1
end

function B.list(rows)
    local endpoints = hj.sql(endpoint_query .. " ORDER BY e.thread_id")
    local native = {}
    for _, row in ipairs(rows) do native[row.thread_id] = true end
    local now = hj.now()
    for _, row in ipairs(endpoints) do
        check_metadata(row)
        C.need(not native[row.thread_id], "bridge_thread_conflict")
        if online(row, now) then
            rows[#rows + 1] = { thread_id = row.thread_id, title = row.title, source = row.kind }
        end
    end
    return rows
end

function B.info(thread_id)
    if not C.is_uuid(thread_id) then return nil end
    local row = endpoint(thread_id)
    if not row then return nil end
    return { platform = row.platform, kind = row.kind, online = online(row, hj.now()) }
end

local function valid_outbox(row)
    if row.kind == "binding" then return R.valid_outbox(row) end
    if row.kind == "mail" then return M.valid_outbox(row) end
    return false
end

local function decode_notice(text)
    if type(text) ~= "string" then return nil, nil end
    local kind, ref = text:match("^HJPOST/1 ([A-Z]+) ([0-9a-f]+)$")
    if not ref or #ref ~= 32 then return nil, nil end
    return kind, ref
end

function B.queue(thread_id, notice)
    local verb, ref = decode_notice(notice)
    if not C.is_uuid(thread_id) or not outbox_kind[verb] then return "unknown" end
    local result = C.tx(function()
        local worker = endpoint(thread_id)
        if not worker or not online(worker, hj.now()) then return {status = "unavailable"} end
        local row = C.one("SELECT * FROM outbox WHERE ref = ? AND target = ? AND state = 'sending'",
            ref, thread_id)
        if not row or row.kind ~= outbox_kind[verb] or not valid_outbox(row)
            or C.one("SELECT 1 FROM bridge_work WHERE ref = ?", ref) then
            return {status = "unknown"}
        end
        local queue_id = uuid()
        hj.sql("INSERT INTO bridge_work(queue_id, ref, thread_id) VALUES (?, ?, ?)", queue_id, ref, thread_id)
        return {status = "accepted", queue_id = queue_id}
    end)
    return result.status, result.queue_id
end

local linked_dispatch = [[
    ((o.state = 'accepted' AND o.queue_id = w.queue_id)
        OR (o.state = 'unknown' AND (o.queue_id IS NULL OR o.queue_id = w.queue_id)))
]]

local pending_dispatch = [[
    FROM bridge_work w JOIN outbox o ON o.ref = w.ref AND o.target = w.thread_id
    WHERE w.thread_id = ? AND w.claimed_lease IS NULL AND w.discarded = 0 AND
]] .. linked_dispatch

function B.next(ctx, defer_locked, expected_ref)
    if expected_ref ~= nil then C.ref(expected_ref) end
    -- Idle workers can observe the queue through WAL without competing for its writer lock.
    local pending = retry_busy(function()
        local worker = require_lease(ctx, hj.now())
        return C.one("SELECT 1 " .. pending_dispatch .. " LIMIT 1", worker.thread_id)
    end)
    if not pending then return nil end

    return poll_write(ctx, function()
        local worker = require_lease(ctx, hj.now())
        local rows = hj.sql("SELECT o.*, w.serial " .. pending_dispatch .. " ORDER BY w.serial LIMIT 32", worker.thread_id)
        for _, row in ipairs(rows) do
            if valid_outbox(row) then
                -- An exact claim still has to respect the first eligible FIFO item.
                if expected_ref and row.ref ~= expected_ref then return nil end
                hj.sql("UPDATE bridge_work SET claimed_lease = ? WHERE serial = ?",
                    worker.lease_generation, row.serial)
                return "HJPOST/1 " .. notice_for[row.kind] .. " " .. row.ref
            end
            hj.sql("UPDATE bridge_work SET discarded = 1 WHERE serial = ?", row.serial)
        end
    end, defer_locked and 1 or 2, defer_locked)
end

local function decode_final(final)
    if type(final) ~= "string" then return nil end
    local verb, ref, token = final:match("^HJPOST/1 ([A-Z]+) ([0-9a-f]+) ([0-9a-f]+)$")
    if not verb or not issued_kind[verb] or #ref ~= 32 or #token ~= 32 then return nil end
    return { verb = verb, ref = ref, token = token }
end

local function binding_challenge(thread_id, proof, notice)
    if notice ~= "HJPOST/1 BIND " .. proof.ref then return false end
    local row = C.one([[
        SELECT o.*, a.proof FROM outbox o JOIN registry_appointments a ON a.ref = o.ref
        WHERE o.ref = ? AND o.target = ? AND o.kind = 'binding' AND o.state IN ('accepted', 'unknown')
    ]], proof.ref, thread_id)
    return row and row.proof == proof.token and R.valid_outbox(row)
end

local function mail_challenge(thread_id, proof, notice, now)
    local row = C.one([[
        SELECT m.state, m.from_thread, m.to_thread, m.delivery_ref, m.proof, m.proof_expires,
               m.receipt_code, m.updated, p.state AS claim_state, p.nonce AS claim_nonce,
               p.changed AS claim_changed, p.expires AS claim_expires
        FROM mail m
        JOIN registry_appointments s ON s.state = 'active' AND s.role = m.from_role
             AND s.thread_id = m.from_thread AND s.generation = m.from_generation AND s.identity = m.from_identity
        JOIN registry_appointments t ON t.state = 'active' AND t.role = m.to_role
             AND t.thread_id = m.to_thread AND t.generation = m.to_generation AND t.identity = m.to_identity
        LEFT JOIN mail_pickups p ON p.ref = m.ref
        WHERE m.ref = ?
    ]], proof.ref)
    if not row then return false end
    local live = row.proof == proof.token and row.proof_expires and now >= row.updated and now < row.proof_expires
    if proof.verb == "SEND" then
        return row.from_thread == thread_id and row.state == "authorizing" and notice == nil and live
    end
    if row.to_thread ~= thread_id then return false end
    local claim_live = row.claim_expires and now >= row.claim_changed and now < row.claim_expires
    if proof.verb == "CLAIM" then
        return (row.state == "ready" or (row.state == "read" and not row.receipt_code))
            and row.claim_state == "pending" and row.claim_nonce == proof.token and claim_live
            and notice == "HJPOST/1 PICKUP " .. proof.ref
    end
    if row.state ~= "ack_pending" or not live then return false end
    if row.claim_state == "ack_pending" then
        return claim_live and notice == "HJPOST/1 COLLECT " .. proof.ref
    end
    return notice == "HJPOST/1 MAIL " .. row.delivery_ref and C.one([[
        SELECT 1 FROM outbox WHERE ref = ? AND target = ? AND kind = 'mail' AND state IN ('accepted', 'unknown')
    ]], row.delivery_ref, thread_id) ~= nil
end

-- Bind evidence to the issued audit event. The challenge itself stays in its
-- original table and is removed by the registry/mail terminal transaction.
local function challenge_event(thread_id, proof, notice, now)
    local matches
    if proof.verb == "BOUND" then
        matches = binding_challenge(thread_id, proof, notice)
    else
        matches = mail_challenge(thread_id, proof, notice, now)
    end
    if not matches then return nil end
    local event = C.one("SELECT id, at FROM audit WHERE ref = ? AND kind = ? ORDER BY id DESC LIMIT 1",
        proof.ref, issued_kind[proof.verb])
    if event and event.at > 0 and event.at <= now then return event end
end

local function notice_claim(thread_id, verb, ref)
    return C.one([[
        SELECT w.claimed_lease FROM bridge_work w JOIN outbox o ON o.ref = w.ref AND o.target = w.thread_id
        WHERE w.ref = ? AND w.thread_id = ? AND o.kind = ? AND w.claimed_lease IS NOT NULL AND
    ]] .. linked_dispatch, ref, thread_id, outbox_kind[verb])
end

local function claimed_notice(thread_id, notice, lease)
    local verb, ref = decode_notice(notice)
    if not outbox_kind[verb] then return true end
    local work = notice_claim(thread_id, verb, ref)
    return work and (not lease or work.claimed_lease == lease)
end

local function recheck_job(worker, ref, now)
    if worker.kind ~= "station" then return nil end
    local mail = C.one([[
        SELECT m.proof, m.delivery_ref FROM mail m LEFT JOIN mail_pickups p ON p.ref = m.ref
        WHERE m.ref = ? AND m.to_thread = ? AND m.state = 'ack_pending'
            AND m.read_at IS NOT NULL AND m.receipt_code IS NOT NULL
            AND (p.state IS NULL OR p.state IN ('expired','cancelled'))
    ]], ref, worker.thread_id)
    if not mail or not mail.proof then return nil end
    local final = "HJPOST/1 ACK " .. ref .. " " .. mail.proof
    local proof = decode_final(final)
    if not proof then return nil end
    local notice = "HJPOST/1 MAIL " .. mail.delivery_ref
    local issued = challenge_event(worker.thread_id, proof, notice, now)
    if not issued then return nil end
    local work = notice_claim(worker.thread_id, "MAIL", mail.delivery_ref)
    if not work or work.claimed_lease > worker.lease_generation
        or C.one("SELECT 1 FROM bridge_receipts WHERE issued_event = ?", issued.id) then
        return nil
    end
    local received = C.one([[
        SELECT kind, at FROM audit WHERE ref = ? AND id < ? AND kind IN ('mail_read','mail_pickup_collected')
        ORDER BY id DESC LIMIT 1
    ]], ref, issued.id)
    if not received or received.kind ~= "mail_read" or received.at > issued.at then return nil end
    return {notice = notice, event = issued.id, claim = work.claimed_lease, final = final}
end

function B.prepare_recheck(ctx, ref)
    C.ref(ref)
    return C.snapshot(function()
        local now = hj.now()
        local job = recheck_job(require_lease(ctx, now), ref, now)
        C.need(job, "bridge_recheck_unavailable")
        return {notice = job.notice, event = job.event, claim = job.claim}
    end)
end

function B.record_recheck(ctx, ref, prepared, final)
    C.ref(ref)
    C.need(not hj.stopping(), "bridge_stopping")
    B.check(ctx)
    return poll_write(ctx, function()
        C.need(not hj.stopping(), "bridge_stopping")
        local now = hj.now()
        local worker = require_lease(ctx, now)
        local job = recheck_job(worker, ref, now)
        C.need(job and job.event == prepared.event and job.claim == prepared.claim
            and job.notice == prepared.notice, "bridge_recheck_unavailable")
        C.need(final == job.final, "bridge_recheck_mismatch")
        hj.sql([[
            INSERT INTO bridge_receipts(evidence_id, thread_id, issued_event, recorded_at) VALUES (?, ?, ?, ?)
        ]], uuid(), worker.thread_id, job.event, now)
        C.audit("mail_ack_rechecked", ref, "verified_prior_ack")
        return true
    end, receipt_write_attempts)
end

local function record_challenge(ctx, final, notice, record)
    local proof = decode_final(final)
    C.need(proof, "bridge_proof_invalid")
    C.need(not hj.stopping(), "bridge_stopping")
    B.check(ctx)
    return poll_write(ctx, function()
        C.need(not hj.stopping(), "bridge_stopping")
        local now = hj.now()
        local worker = require_lease(ctx, now)
        local event = challenge_event(worker.thread_id, proof, notice, now)
        C.need(event and claimed_notice(worker.thread_id, notice, worker.lease_generation), "bridge_challenge_unavailable")
        return record(worker, event, now)
    end, receipt_write_attempts)
end

function B.record(ctx, final, notice)
    return record_challenge(ctx, final, notice, function(worker, event, now)
        C.need(worker.kind ~= "gui", "bridge_native_evidence_required")
        hj.sql([[
            INSERT INTO bridge_receipts(evidence_id, thread_id, issued_event, recorded_at)
            VALUES (?, ?, ?, ?) ON CONFLICT(issued_event) DO NOTHING
        ]], uuid(), worker.thread_id, event.id, now)
        return true
    end)
end

local gui_evidence_prefix = "@gui-proof:"

local function native_evidence_part(value)
    return type(value) == "string" and #value <= 256 and utf8.len(value)
        and value:find("%S") and not value:find("[%z\1-\31\127]")
end

function B.record_gui(ctx, final, notice, native_id, turn_id, item_id)
    C.need(scoped_id(native_id) and native_evidence_part(turn_id) and native_evidence_part(item_id),
        "bridge_native_evidence_invalid")
    local key = pack_pair(gui_evidence_prefix, turn_id, item_id)
    return record_challenge(ctx, final, notice, function(worker, event, now)
        C.need(worker.kind == "gui" and worker.native_id == native_id, "bridge_native_evidence_mismatch")
        local previous = C.one([[
            SELECT evidence_id, thread_id, issued_event FROM bridge_receipts
            WHERE evidence_id = ? OR issued_event = ?
        ]], key, event.id)
        if previous then
            C.need(previous.thread_id == worker.thread_id and previous.issued_event == event.id
                and previous.evidence_id == key, "bridge_native_evidence_reused")
        else
            hj.sql([[
                INSERT INTO bridge_receipts(evidence_id, thread_id, issued_event, recorded_at) VALUES (?, ?, ?, ?)
            ]], key, worker.thread_id, event.id, now)
        end
        return true
    end)
end

function B.prove(thread_id, final, notice, issued_at)
    local proof = decode_final(final)
    if not C.is_uuid(thread_id) or not proof or math.type(issued_at) ~= "integer" or issued_at <= 0 then
        return nil
    end
    return C.snapshot(function()
        local worker = endpoint(thread_id)
        if not worker then return nil end
        local now = hj.now()
        local event = challenge_event(thread_id, proof, notice, now)
        if not event or event.at ~= issued_at or not claimed_notice(thread_id, notice) then return nil end
        local receipt = C.one([[
            SELECT evidence_id FROM bridge_receipts
            WHERE thread_id = ? AND issued_event = ? AND recorded_at >= ? AND recorded_at <= ?
        ]], thread_id, event.id, issued_at, now)
        if not receipt then return nil end
        if worker.kind == "gui" then
            local turn, item = unpack_pair(receipt.evidence_id, gui_evidence_prefix, 256)
            if not native_evidence_part(turn) or not native_evidence_part(item) then return nil end
            return {turn_id = turn, item_id = item, source = "gui"}
        end
        return {
            turn_id = "local-" .. worker.kind .. "-" .. receipt.evidence_id,
            item_id = "receipt-" .. receipt.evidence_id, source = worker.kind,
        }
    end)
end

return B
