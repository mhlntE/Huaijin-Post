local C = require("common")
local R = require("registry")
local M = require("mail")
local X = require("codex")

local S = {}
local roster_interval = 30000
local roster_retry_initial = 3000
local roster_retry_max = 30000
local snapshot_window = 1000
local held_interval = 5000
local proof_retry_initial = 2000
local proof_retry_max = 60000
local heartbeat_interval = 2000
local wake_batch = 4
local proof_batch = 4
local notices = { binding = "BIND", mail = "MAIL" }
local proof_types = {
    binding = { verb = "BOUND", issued = "binding_proof_requested" },
    send = { verb = "SEND", issued = "mail_authorizing" },
    ack = { verb = "ACK", issued = "mail_ack_pending" },
    pickup = { verb = "CLAIM", issued = "mail_pickup_pending" },
}

function S.install()
    hj.sql([[
        CREATE TABLE service_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            instance TEXT,
            mode TEXT CHECK (mode IN ('serve', 'tick')),
            stop_requested INTEGER NOT NULL DEFAULT 0 CHECK (stop_requested IN (0, 1)),
            heartbeat INTEGER,
            roster_attempt TEXT,
            roster_applied TEXT,
            roster_updated INTEGER,
            proof_cursor TEXT,
            last_error TEXT,
            ticks INTEGER NOT NULL DEFAULT 0,
            proof_checks INTEGER NOT NULL DEFAULT 0,
            wake_attempts INTEGER NOT NULL DEFAULT 0
        ) STRICT
    ]])
    hj.sql("INSERT INTO service_state(id) VALUES (1)")
end

local function state()
    local row = C.one("SELECT * FROM service_state WHERE id = 1")
    C.need(row, "schema_incompatible")
    return row
end

local function restore_sending()
    -- After a crash, a sending row never proves that the host missed the request.
    local rows = hj.sql("SELECT ref FROM outbox WHERE state = 'sending'")
    hj.sql("UPDATE outbox SET state = 'unknown', updated = ? WHERE state = 'sending'", hj.now())
    for _, row in ipairs(rows) do
        C.audit("wake_unknown", row.ref, "interrupted")
    end
end

local function begin_run(mode)
    local instance = hj.random()
    C.tx(function()
        hj.lock()
        restore_sending()
        hj.sql([[
            UPDATE service_state SET instance = ?, mode = ?, heartbeat = ?, stop_requested = 0 WHERE id = 1
        ]], instance, mode, hj.now())
    end)
    return { instance = instance, mode = mode, last_heartbeat = hj.now() }
end

local function finish_run(ctx)
    hj.sql([[
        UPDATE service_state SET instance = NULL, mode = NULL, heartbeat = ?, stop_requested = 0
        WHERE id = 1 AND instance = ?
    ]], hj.now(), ctx.instance)
end

local function stopping(ctx)
    if hj.stopping() then return true end
    local row = C.one("SELECT stop_requested FROM service_state WHERE id = 1 AND instance = ?", ctx.instance)
    return not row or row.stop_requested == 1
end

local function locked()
    local ok, err = pcall(hj.lock)
    if ok then return false end
    if err == "already_running" then return true end
    error(err, 0)
end

function S.stop()
    return C.tx(function()
        if not state().mode or not locked() then return { requested = false } end
        hj.sql("UPDATE service_state SET stop_requested = 1 WHERE id = 1")
        return { requested = true }
    end)
end

function S.health()
    local row = state()
    local alive = row.mode ~= nil and locked()
    local counts = {
        queued_local = 0, held = 0, sending = 0, accepted = 0, unknown = 0,
        unavailable = 0, superseded = 0, confirmed = 0,
    }
    for _, count in ipairs(hj.sql("SELECT state, COUNT(*) AS total FROM outbox GROUP BY state")) do
        counts[count.state] = count.total
    end
    return {
        running = alive and row.mode == "serve",
        mode = alive and row.mode or nil,
        stop_requested = alive and row.stop_requested == 1,
        heartbeat_ms = row.heartbeat,
        roster_updated_ms = row.roster_updated,
        last_error = row.last_error,
        ticks = row.ticks,
        proof_checks = row.proof_checks,
        wake_attempts = row.wake_attempts,
        outbox = counts,
    }
end

local function refresh(cfg)
    local attempt = hj.random()
    hj.sql("UPDATE service_state SET roster_attempt = ? WHERE id = 1", attempt)
    local rows = X.discover(cfg)
    C.tx(function()
        C.need(state().roster_attempt == attempt, "roster_refresh_raced")
        R.replace(rows)
        hj.sql("UPDATE service_state SET roster_applied = ?, roster_updated = ? WHERE id = 1", attempt, hj.now())
    end)
    return attempt, #rows
end

function S.discover(cfg)
    local ok, result, count = pcall(refresh, cfg)
    if not ok then
        local err = C.errcode(result, "roster_refresh_error")
        hj.sql("UPDATE service_state SET last_error = ? WHERE id = 1", err)
        error(err, 0)
    end
    return { count = count }
end

local function validate_proof(p, module)
    C.ref(p.ref)
    C.uuid(p.thread_id)
    local proof_type = proof_types[p.kind]
    C.need(proof_type and ((module == R) == (p.kind == "binding")), "invalid_proof_request")
    local prefix = "HJPOST/1 " .. proof_type.verb .. " " .. p.ref .. " "
    C.need(type(p.final) == "string" and p.final:sub(1, #prefix) == prefix, "invalid_proof_request")
    C.ref(p.final:sub(#prefix + 1))
    if p.kind == "binding" then
        C.need(p.notice == "HJPOST/1 BIND " .. p.ref, "invalid_proof_request")
    elseif p.kind == "pickup" then
        C.need(p.notice == "HJPOST/1 PICKUP " .. p.ref, "invalid_proof_request")
    elseif p.kind == "ack" then
        if p.notice ~= "HJPOST/1 COLLECT " .. p.ref then
            local mail_notice = "HJPOST/1 MAIL "
            C.need(type(p.notice) == "string" and p.notice:sub(1, #mail_notice) == mail_notice,
                "invalid_proof_request")
            C.ref(p.notice:sub(#mail_notice + 1))
        end
    else
        C.need(p.notice == nil, "invalid_proof_request")
    end
end

local function collect_proofs()
    local jobs = {}
    for _, module in ipairs({ R, M }) do
        for _, proof in ipairs(module.proofs()) do
            validate_proof(proof, module)
            jobs[#jobs + 1] = { key = proof.kind .. ":" .. proof.ref, module = module, proof = proof }
        end
    end
    table.sort(jobs, function(a, b) return a.key < b.key end)
    return jobs
end

local function check_proof(cfg, job)
    local p = job.proof
    local issue = C.one("SELECT at FROM audit WHERE ref = ? AND kind = ? ORDER BY id DESC LIMIT 1",
        p.ref, proof_types[p.kind].issued)
    C.need(issue and math.type(issue.at) == "integer" and issue.at > 0, "proof_issue_missing")
    local evidence = X.prove(cfg, p.thread_id, p.final, p.notice, issue.at)
    return evidence and job.module.commit(p, evidence)
end

local function due(entry, now)
    return not entry or now < entry.at or now - entry.at >= entry.delay
end

local function next_retry(previous, initial, limit)
    return { at = hj.now(), delay = previous and math.min(previous.delay * 2, limit) or initial }
end

local function process_proofs(cfg, ctx, outcome)
    local jobs = collect_proofs()
    local retry = {}
    local old_retry = ctx.proof_retry or {}
    if ctx.mode == "serve" then
        for _, job in ipairs(jobs) do
            local entry = old_retry[job.key]
            if entry and entry.final == job.proof.final then retry[job.key] = entry end
        end
        ctx.proof_retry = retry
    end
    if #jobs == 0 then return end
    local first = 1
    local cursor = state().proof_cursor or ""
    for i, job in ipairs(jobs) do
        if job.key > cursor then
            first = i
            break
        end
    end
    for offset = 0, #jobs - 1 do
        if outcome.proof_checks == proof_batch then break end
        local job = jobs[((first + offset - 1) % #jobs) + 1]
        local previous = retry[job.key]
        if due(previous, hj.now()) then
            if stopping(ctx) then break end
            local ok, committed = pcall(check_proof, cfg, job)
            if not ok then outcome.last_error = outcome.last_error or C.errcode(committed, "proof_check_error") end
            if ctx.mode == "serve" and (not ok or not committed) then
                local entry = next_retry(previous, proof_retry_initial, proof_retry_max)
                entry.final = job.proof.final
                retry[job.key] = entry
            else
                retry[job.key] = nil
            end
            hj.sql("UPDATE service_state SET proof_cursor = ?, proof_checks = proof_checks + 1 WHERE id = 1", job.key)
            outcome.proof_checks = outcome.proof_checks + 1
        end
    end
end

local function transition(ref, from, to, queue_id)
    local _, changed = hj.sql("UPDATE outbox SET state = ?, updated = ?, queue_id = ? WHERE ref = ? AND state = ?",
        to, hj.now(), queue_id, ref, from)
    if changed == 1 and from ~= to then C.audit("wake_" .. to, ref, "outbox") end
    return changed == 1
end

local function claim(ref, roster_attempt, decision)
    return C.tx(function()
        local snapshot = state()
        local row = C.one("SELECT * FROM outbox WHERE ref = ? AND state IN ('queued_local', 'held')", ref)
        if not row or snapshot.stop_requested == 1 then return nil end
        local module = row.kind == "binding" and R or M
        if not module.valid_outbox(row) then
            transition(ref, row.state, "superseded")
            return nil
        end
        if decision ~= "notify" then
            transition(ref, row.state, "held")
            return nil
        end
        C.need(snapshot.roster_applied == roster_attempt and snapshot.roster_attempt == roster_attempt,
            "roster_refresh_raced")
        if not R.present(row.target) then
            transition(ref, row.state, "held")
            return nil
        end
        -- The commit marks dispatch as started. External I/O follows outside the transaction.
        C.need(transition(ref, row.state, "sending"), "outbox_claim_failed")
        hj.sql("UPDATE service_state SET wake_attempts = wake_attempts + 1 WHERE id = 1")
        return row
    end)
end

function S.policy(kind, age, attempts)
    C.need(notices[kind], "policy_invalid_arguments")
    local decision, err = hj.policy(kind, age, attempts)
    if decision ~= "notify" and decision ~= "hold" then
        return nil, C.errcode(err, "policy_error")
    end
    return decision
end

local function wake(cfg, row)
    local text = "HJPOST/1 " .. notices[row.kind] .. " " .. C.ref(row.ref)
    local ok, result, queue_id = pcall(hj.queue, cfg.cli, C.uuid(row.target), text)
    local to = "unknown"
    if ok and result == "accepted" and C.is_uuid(queue_id) then
        to = "accepted"
    elseif ok and result == "unavailable" then
        to = "unavailable"
    end
    C.tx(function()
        transition(row.ref, "sending", to, to == "accepted" and queue_id or nil)
    end)
end

local function refresh_with_backoff(cfg, ctx, pending)
    local previous = ctx.roster_retry
    if ctx.mode == "serve" and not due(previous, hj.now())
        and (not pending or previous.during_delivery) then return nil end
    local ok, result = pcall(refresh, cfg)
    if not ok then
        local entry = next_retry(previous, roster_retry_initial, roster_retry_max)
        entry.during_delivery = pending
        ctx.roster_retry = entry
        error(result, 0)
    end
    ctx.roster_retry = nil
    return { attempt = result, at = hj.now() }
end

local function process_wakes(cfg, ctx, outcome)
    local now = hj.now()
    local pending = hj.sql([[
        SELECT ref, kind, created FROM outbox
        WHERE state = 'queued_local' OR (state = 'held' AND (updated <= ? OR updated > ?))
        ORDER BY (state = 'held'), updated, ref LIMIT ?
    ]], ctx.mode == "tick" and now or now - held_interval, now, wake_batch)
    if #pending == 0 then
        local updated = state().roster_updated
        if not stopping(ctx) and (not updated or now < updated or now - updated >= roster_interval) then
            refresh_with_backoff(cfg, ctx, false)
        end
        return
    end

    local snapshot
    for _, candidate in ipairs(pending) do
        if stopping(ctx) then break end
        now = hj.now()
        local decision, err = S.policy(candidate.kind, math.max(0, now - candidate.created), 0)
        if decision == "notify" and (not snapshot or now < snapshot.at or now - snapshot.at >= snapshot_window) then
            snapshot = refresh_with_backoff(cfg, ctx, true)
            if not snapshot then return end
        end
        if stopping(ctx) then break end
        local row = claim(candidate.ref, snapshot and snapshot.attempt, decision)
        if row then
            wake(cfg, row)
            outcome.wake_attempts = outcome.wake_attempts + 1
        end
        outcome.last_error = outcome.last_error or err
    end
end

local function step(cfg, ctx)
    local outcome = { proof_checks = 0, wake_attempts = 0 }
    local ok, err = pcall(function()
        process_proofs(cfg, ctx, outcome)
        process_wakes(cfg, ctx, outcome)
    end)
    if not ok then outcome.last_error = outcome.last_error or C.errcode(err, "service_step_error") end
    local now = hj.now()
    if ctx.mode == "tick" or ctx.last_error ~= outcome.last_error or now < ctx.last_heartbeat
        or now - ctx.last_heartbeat >= heartbeat_interval then
        hj.sql([[
            UPDATE service_state SET heartbeat = ?, last_error = COALESCE(?, last_error), ticks = ticks + ? WHERE id = 1
        ]], now, outcome.last_error, (ctx.unreported_ticks or 0) + 1)
        ctx.last_heartbeat = now
        ctx.last_error = outcome.last_error
        ctx.unreported_ticks = 0
    else
        ctx.unreported_ticks = (ctx.unreported_ticks or 0) + 1
    end
    return outcome
end

function S.tick(cfg)
    local ctx = begin_run("tick")
    local ok, result = pcall(step, cfg, ctx)
    finish_run(ctx)
    if not ok then error(result, 0) end
    if result.last_error then error(result.last_error, 0) end
    return result
end

function S.serve(cfg, interval)
    local ctx = begin_run("serve")
    local ok, err = pcall(function()
        while not stopping(ctx) do
            step(cfg, ctx)
            local remaining = interval
            while remaining > 0 and not stopping(ctx) do
                local delay = math.min(remaining, 250)
                hj.sleep(delay)
                remaining = remaining - delay
            end
        end
    end)
    if ctx.unreported_ticks and ctx.unreported_ticks > 0 then
        hj.sql("UPDATE service_state SET ticks = ticks + ? WHERE id = 1", ctx.unreported_ticks)
    end
    finish_run(ctx)
    if not ok then error(err, 0) end
    return { stopped = true }
end

return S
