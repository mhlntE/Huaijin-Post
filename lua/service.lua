local C = require("common")
local R = require("registry")
local M = require("mail")
local X = require("codex")
local B = require("bridge")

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
local close_attempts = 4
local close_retry_ms = 100
local busy = "database_busy"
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
    if #rows == 0 then return end
    hj.sql("UPDATE outbox SET state = 'unknown', updated = ? WHERE state = 'sending'", hj.now())
    for _, row in ipairs(rows) do
        C.audit("wake_unknown", row.ref, "interrupted")
    end
end

local function begin_run(mode)
    hj.lock()
    local instance = hj.random()
    local previous = C.tx(function()
        local snapshot = state()
        restore_sending()
        hj.sql([[
            UPDATE service_state SET instance = ?, mode = ?, heartbeat = ?, stop_requested = 0 WHERE id = 1
        ]], instance, mode, hj.now())
        return snapshot
    end)
    return {
        instance = instance, mode = mode, last_heartbeat = hj.now(), last_error = previous.last_error,
        proof_cursor = previous.proof_cursor or "", ticks = 0, proof_checks = 0,
    }
end

local function recover_dispatch(ctx)
    if not ctx.dispatch_interrupted then return end
    if C.one("SELECT 1 FROM outbox WHERE state = 'sending' LIMIT 1") then
        C.tx(restore_sending)
    end
    ctx.dispatch_interrupted = false
end

local function remember_error(ctx, err)
    if err and (err ~= busy or not ctx.pending_error) then ctx.pending_error = err end
end

local function save_progress(ctx, now, closing)
    local schedule = closing and [[
        UPDATE service_state SET heartbeat = ?, last_error = COALESCE(?, last_error),
            proof_cursor = ?, ticks = ticks + ?, proof_checks = proof_checks + ?,
            instance = NULL, mode = NULL, stop_requested = 0
        WHERE id = 1 AND instance = ?
    ]] or [[
        UPDATE service_state SET heartbeat = ?, last_error = COALESCE(?, last_error),
            proof_cursor = ?, ticks = ticks + ?, proof_checks = proof_checks + ?
        WHERE id = 1 AND instance = ?
    ]]
    local ok, result, changed = pcall(hj.sql, schedule, now, ctx.pending_error, ctx.proof_cursor,
        ctx.ticks, ctx.proof_checks, ctx.instance)
    if not ok then
        if result == busy then return false end
        error(result, 0)
    end
    C.need(changed == 1, "service_instance_lost")
    ctx.last_error = ctx.pending_error or ctx.last_error
    ctx.pending_error = nil
    ctx.last_heartbeat = now
    ctx.ticks = 0
    ctx.proof_checks = 0
    return true
end

local function finish_run(ctx)
    -- Keep the instance lock through cleanup and only retry the local metadata write.
    for attempt = 1, close_attempts do
        local recovered, err = pcall(recover_dispatch, ctx)
        if not recovered and err ~= busy then error(err, 0) end
        if recovered and save_progress(ctx, hj.now(), true) then return end
        if attempt < close_attempts and not hj.stopping() then hj.sleep(close_retry_ms) end
    end
    error(busy, 0)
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
    local observed = state()
    if not observed.mode or not locked() then return { requested = false } end
    if observed.stop_requested == 1 then return { requested = true } end
    local _, changed = hj.sql([[
        UPDATE service_state SET stop_requested = 1
        WHERE id = 1 AND instance = ? AND stop_requested = 0
    ]], observed.instance)
    if changed == 1 then return { requested = true } end
    local current = state()
    return { requested = current.instance == observed.instance and current.stop_requested == 1 }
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
    local rows = cfg.cli ~= "" and X.discover(cfg) or hj.array()
    local count = C.tx(function()
        C.need(state().roster_attempt == attempt, "roster_refresh_raced")
        local combined = B.list(rows)
        R.replace(combined)
        hj.sql("UPDATE service_state SET roster_applied = ?, roster_updated = ? WHERE id = 1", attempt, hj.now())
        return #combined
    end)
    return attempt, count
end

local bridge_sources = {
    station = {wake = "station_queue", receipt = "station_client"},
    agent_cli = {wake = "cli_queue", receipt = "cli_action"},
    mcp = {wake = "mcp_pull_queue", receipt = "mcp_response"},
    gui = {wake = "gui_pull_queue", receipt = "native_gui"},
    widget = {wake = "widget_pull_queue", receipt = "widget_response"},
}

local function annotate_mail_status(mail, endpoint)
    if endpoint then
        mail.target_platform = endpoint.platform
        mail.target_kind = endpoint.kind
        local sources = bridge_sources[endpoint.kind]
        C.need(sources, "bridge_origin_conflict")
        mail.wake_source = sources.wake
        if mail.state == "acknowledged" then mail.receipt_source = sources.receipt end
    else
        mail.target_platform = "codex"
        mail.wake_source = "codex_queue"
        if mail.state == "acknowledged" then mail.receipt_source = "codex_turn" end
    end
    return mail
end

function S.mail_status(mail)
    local target = C.one("SELECT to_thread FROM mail WHERE ref = ?", mail.ref)
    return annotate_mail_status(mail, target and B.info(target.to_thread))
end

function S.inbox_status(result)
    local endpoint = B.info(C.caller())
    for _, mail in ipairs(result.messages) do annotate_mail_status(mail, endpoint) end
    return result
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

local function mark_bridge_readiness(jobs)
    if #jobs == 0 then return end
    local pending = {}
    for i, job in ipairs(jobs) do
        local proof = job.proof
        pending[i] = {proof.thread_id, proof.ref, proof_types[proof.kind].issued}
    end
    -- Readiness is only a scheduling hint. The bridge revalidates the current challenge.
    for _, row in ipairs(hj.sql([[
        WITH pending AS (
            SELECT key + 1 AS slot, json_extract(value, '$[0]') AS target,
                   json_extract(value, '$[1]') AS ref, json_extract(value, '$[2]') AS issue_kind
            FROM json_each(?)
        )
        SELECT p.slot, endpoint.thread_id AS bridge_target, receipt.issued_event
        FROM pending p
        LEFT JOIN bridge_endpoints endpoint ON endpoint.thread_id = p.target
        LEFT JOIN audit issued ON issued.id = CASE WHEN endpoint.thread_id IS NOT NULL THEN (
            SELECT id FROM audit WHERE ref = p.ref AND kind = p.issue_kind ORDER BY id DESC LIMIT 1
        ) END
        LEFT JOIN bridge_receipts receipt ON receipt.issued_event = issued.id
            AND receipt.thread_id = endpoint.thread_id
            AND receipt.recorded_at >= issued.at AND receipt.recorded_at <= ?
    ]], hj.json(pending), hj.now())) do
        local job = jobs[row.slot]
        job.bridge_target = row.bridge_target
        job.receipt_event = row.issued_event
    end
end

local function check_proof(cfg, job)
    local p = job.proof
    local issue = C.one("SELECT at FROM audit WHERE ref = ? AND kind = ? ORDER BY id DESC LIMIT 1",
        p.ref, proof_types[p.kind].issued)
    C.need(issue and math.type(issue.at) == "integer" and issue.at > 0, "proof_issue_missing")
    local endpoint = B.info(p.thread_id)
    local evidence
    if endpoint then
        evidence = B.prove(p.thread_id, p.final, p.notice, issue.at)
        C.need(not evidence or evidence.source == endpoint.kind or (p.kind == "send"
            and endpoint.kind == "gui" and evidence.source == "agent_cli"), "proof_source_mismatch")
    elseif cfg.cli ~= "" then
        evidence = X.prove(cfg, p.thread_id, p.final, p.notice, issue.at)
    end
    return evidence and job.module.commit(p, evidence)
end

local function due(entry, now)
    return not entry or now < entry.at or now - entry.at >= entry.delay
end

local function next_retry(previous, initial, limit)
    return { at = hj.now(), delay = previous and math.min(previous.delay * 2, limit) or initial }
end

local function proof_ready(cfg, job, previous)
    local now = hj.now()
    if not job.bridge_target then return cfg.cli ~= "" and due(previous, now) end
    return job.receipt_event ~= nil and (not previous or previous.receipt_event ~= job.receipt_event
        or due(previous, now))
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
    mark_bridge_readiness(jobs)
    local first = 1
    local cursor = ctx.proof_cursor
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
        if proof_ready(cfg, job, previous) then
            if stopping(ctx) then break end
            local ok, committed = pcall(check_proof, cfg, job)
            if not ok and committed == busy then error(busy, 0) end
            if not ok then outcome.last_error = outcome.last_error or C.errcode(committed, "proof_check_error") end
            if ctx.mode == "serve" and (not ok or not committed) then
                local entry
                if job.bridge_target then
                    entry = {receipt_event = job.receipt_event, at = hj.now(), delay = proof_retry_initial}
                else
                    entry = next_retry(previous, proof_retry_initial, proof_retry_max)
                end
                entry.final = job.proof.final
                retry[job.key] = entry
            else
                retry[job.key] = nil
            end
            ctx.proof_cursor = job.key
            ctx.proof_checks = ctx.proof_checks + 1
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

local function claim(ref, managed, roster_attempt, decision)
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
        local endpoint = B.info(row.target)
        C.need(managed == (endpoint ~= nil), "wake_source_mismatch")
        if not endpoint then
            C.need(snapshot.roster_applied == roster_attempt and snapshot.roster_attempt == roster_attempt,
                "roster_refresh_raced")
        end
        if (endpoint and not endpoint.online) or (not endpoint and not R.present(row.target)) then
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

local function wake(cfg, row, managed)
    local text = "HJPOST/1 " .. notices[row.kind] .. " " .. C.ref(row.ref)
    local target = C.uuid(row.target)
    local ok, result, queue_id
    if managed then
        ok, result, queue_id = pcall(B.queue, target, text)
    else
        ok, result, queue_id = pcall(hj.queue, cfg.cli, target, text)
    end
    if not ok and result == busy then error(busy, 0) end
    local to = "unknown"
    if ok and result == "accepted" and C.is_uuid(queue_id) then
        to = "accepted"
    elseif ok and result == "unavailable" then
        to = "unavailable"
    end
    C.tx(function()
        transition(row.ref, "sending", to, to == "accepted" and queue_id or nil)
    end)
    if not ok then return C.errcode(result, "wake_failed") end
end

local function refresh_with_backoff(cfg, ctx, pending)
    local previous = ctx.roster_retry
    if ctx.mode == "serve" and not due(previous, hj.now())
        and (not pending or previous.during_delivery) then return nil end
    local ok, result = pcall(refresh, cfg)
    if not ok then
        if result == busy then error(busy, 0) end
        local entry = next_retry(previous, roster_retry_initial, roster_retry_max)
        entry.during_delivery = pending
        ctx.roster_retry = entry
        error(result, 0)
    end
    ctx.roster_retry = nil
    return { attempt = result, at = hj.now() }
end

local function queued_wakes(ctx, managed)
    local now = hj.now()
    return hj.sql([[
        SELECT o.ref, o.kind, o.created FROM outbox o LEFT JOIN managed_hosts h ON o.target = h.thread_id
        WHERE (o.state = 'queued_local' OR (o.state = 'held' AND (o.updated <= ? OR o.updated > ?)))
            AND COALESCE(h.kind IN ('station', 'mcp', 'gui', 'widget', 'agent_cli'), 0) = ?
        ORDER BY (o.state = 'held'), o.updated, o.ref LIMIT ?
    ]], ctx.mode == "tick" and now or now - held_interval, now, managed, wake_batch)
end

local function process_wake_batch(cfg, ctx, outcome, pending, managed)
    local snapshot
    for _, candidate in ipairs(pending) do
        if stopping(ctx) then break end
        local now = hj.now()
        local decision, err = S.policy(candidate.kind, math.max(0, now - candidate.created), 0)
        if not managed and decision == "notify"
            and (not snapshot or now < snapshot.at or now - snapshot.at >= snapshot_window) then
            snapshot = refresh_with_backoff(cfg, ctx, true)
            if not snapshot then return end
        end
        if stopping(ctx) then break end
        ctx.dispatch_interrupted = true
        local row = claim(candidate.ref, managed, snapshot and snapshot.attempt, decision)
        if row then
            local wake_error = wake(cfg, row, managed)
            outcome.last_error = outcome.last_error or wake_error
            outcome.wake_attempts = outcome.wake_attempts + 1
        end
        ctx.dispatch_interrupted = false
        outcome.last_error = outcome.last_error or err
    end
end

local function process_wakes(cfg, ctx, outcome)
    local managed = queued_wakes(ctx, true)
    local native = cfg.cli ~= "" and queued_wakes(ctx, false) or hj.array()
    process_wake_batch(cfg, ctx, outcome, managed, true)
    process_wake_batch(cfg, ctx, outcome, native, false)
    if #native == 0 and not stopping(ctx) then
        local updated, now = state().roster_updated, hj.now()
        if not updated or now < updated or now - updated >= roster_interval then
            refresh_with_backoff(cfg, ctx, false)
        end
    end
end

local function step(cfg, ctx)
    local outcome = { proof_checks = 0, wake_attempts = 0 }
    local ok, err = pcall(function()
        recover_dispatch(ctx)
        process_proofs(cfg, ctx, outcome)
        process_wakes(cfg, ctx, outcome)
    end)
    if not ok then outcome.last_error = outcome.last_error or C.errcode(err, "service_step_error") end
    ctx.ticks = ctx.ticks + 1
    remember_error(ctx, outcome.last_error)
    -- One contended write ends this pass. Do not queue another writer wait for metrics.
    if not ok and err == busy then return outcome end
    local now = hj.now()
    if ctx.mode == "tick" or ctx.proof_checks > 0
        or (ctx.pending_error and ctx.last_error ~= ctx.pending_error) or now < ctx.last_heartbeat
        or now - ctx.last_heartbeat >= heartbeat_interval then
        if not save_progress(ctx, now, false) then
            remember_error(ctx, busy)
            outcome.last_error = outcome.last_error or busy
        end
    end
    return outcome
end

local function close_run(ctx, err)
    if err then remember_error(ctx, C.errcode(err, "service_step_error")) end
    local closed, close_error = pcall(finish_run, ctx)
    if err then error(err, 0) end
    if not closed then error(close_error, 0) end
end

function S.tick(cfg)
    local ctx = begin_run("tick")
    local ok, result = pcall(step, cfg, ctx)
    close_run(ctx, ok and result.last_error or (not ok and result or nil))
    return result
end

local function serve_pass(cfg, ctx, interval)
    if stopping(ctx) then return true end
    step(cfg, ctx)
    local remaining = interval
    while remaining > 0 do
        if stopping(ctx) then return true end
        local delay = math.min(remaining, 250)
        hj.sleep(delay)
        remaining = remaining - delay
    end
    return false
end

function S.serve(cfg, interval)
    local ctx = begin_run("serve")
    local ok, err = pcall(function()
        while not hj.stopping() do
            local passed, result = pcall(serve_pass, cfg, ctx, interval)
            if passed then
                if result then break end
            elseif result == busy then
                remember_error(ctx, result)
                if not hj.stopping() then hj.sleep(math.min(interval, 250)) end
            else
                error(result, 0)
            end
        end
    end)
    close_run(ctx, not ok and err or nil)
    return { stopped = true }
end

return S
