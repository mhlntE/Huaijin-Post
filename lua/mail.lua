local C = require("common")
local R = require("registry")
local M = {}

local CHALLENGE_MS = 24 * 60 * 60 * 1000
local PICKUP_MS = 15 * 60 * 1000
local BODY_BYTES = 8192
local MAINTENANCE_BATCH = 16
local READ_ATTEMPTS = 4

function M.install()
    hj.sql([[
        CREATE TABLE mail (
            ref TEXT PRIMARY KEY NOT NULL,
            delivery_ref TEXT NOT NULL UNIQUE,
            from_role TEXT NOT NULL, from_identity TEXT NOT NULL,
            from_thread TEXT NOT NULL, from_generation INTEGER NOT NULL,
            to_role TEXT NOT NULL, to_identity TEXT NOT NULL,
            to_thread TEXT NOT NULL, to_generation INTEGER NOT NULL,
            idem_key TEXT NOT NULL,
            body TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN
                ('authorizing','ready','read','ack_pending','acknowledged','stale')),
            created INTEGER NOT NULL,
            updated INTEGER NOT NULL,
            sent_at INTEGER,
            read_at INTEGER,
            acknowledged_at INTEGER,
            proof TEXT,
            proof_expires INTEGER,
            receipt_code TEXT,
            receipt_expires INTEGER,
            send_turn TEXT,
            send_item TEXT,
            ack_turn TEXT,
            ack_item TEXT,
            UNIQUE (from_role, from_generation, idem_key),
            CHECK (ref <> delivery_ref)
        ) STRICT
    ]])
    hj.sql("CREATE INDEX mail_recipient ON mail(to_thread, to_role, to_generation, created)")
    hj.sql("CREATE INDEX mail_proof ON mail(state, proof_expires)")
    hj.sql("CREATE INDEX mail_sent_evidence ON mail(from_thread, send_turn, send_item) WHERE send_turn IS NOT NULL")
    hj.sql("CREATE INDEX mail_ack_evidence ON mail(to_thread, ack_turn, ack_item) WHERE ack_turn IS NOT NULL")
end

function M.install_v3()
    hj.sql([[
        CREATE TABLE mail_pickups (
            ref TEXT PRIMARY KEY NOT NULL REFERENCES mail(ref),
            state TEXT NOT NULL CHECK (state IN
                ('pending','verified','collected','ack_pending','acknowledged','expired','cancelled')),
            changed INTEGER NOT NULL,
            expires INTEGER,
            nonce TEXT,
            claim_turn TEXT,
            claim_item TEXT,
            CHECK ((state IN ('pending','verified','collected','ack_pending')
                AND nonce IS NOT NULL AND expires IS NOT NULL)
                OR (state IN ('acknowledged','expired','cancelled') AND nonce IS NULL AND expires IS NULL))
        ) STRICT
    ]])
    hj.sql("CREATE INDEX mail_pickup_active ON mail_pickups(state, expires)")
    hj.sql("CREATE INDEX mail_pickup_evidence ON mail_pickups(claim_turn, claim_item) WHERE claim_turn IS NOT NULL")
end

local function matches(binding, role, identity, thread, generation)
    return binding ~= nil and binding.role == role and binding.identity == identity
        and binding.thread_id == thread and binding.generation == generation
end

local function source_matches(row, binding)
    return matches(binding, row.from_role, row.from_identity, row.from_thread, row.from_generation)
end

local function target_matches(row, binding)
    return matches(binding, row.to_role, row.to_identity, row.to_thread, row.to_generation)
end

local mail_view = [[
    SELECT m.ref, m.delivery_ref, m.from_role, m.from_identity, m.from_thread, m.from_generation,
           m.to_role, m.to_identity, m.to_thread, m.to_generation, m.state, m.created, m.updated,
           m.sent_at, m.read_at, m.acknowledged_at, m.proof, m.proof_expires, m.receipt_code, m.receipt_expires,
           m.send_turn, m.send_item, m.ack_turn, m.ack_item, COALESCE(o.state, 'not_queued') AS wake,
           p.state AS pickup_state, p.changed AS pickup_changed, p.expires AS pickup_expires, p.nonce AS pickup_nonce,
           (s.thread_id IS NOT NULL) AS source_current, (t.thread_id IS NOT NULL) AS target_current
    FROM mail m
    LEFT JOIN outbox o ON o.ref = m.delivery_ref AND o.kind = 'mail'
    LEFT JOIN mail_pickups p ON p.ref = m.ref
    LEFT JOIN registry_appointments s ON s.state = 'active' AND s.role = m.from_role AND s.identity = m.from_identity
        AND s.thread_id = m.from_thread AND s.generation = m.from_generation
    LEFT JOIN registry_appointments t ON t.state = 'active' AND t.role = m.to_role AND t.identity = m.to_identity
        AND t.thread_id = m.to_thread AND t.generation = m.to_generation
]]

local function by_ref(ref)
    return C.one(mail_view .. " WHERE m.ref = ?", ref)
end

local function by_delivery_ref(ref)
    return C.one(mail_view .. " WHERE m.delivery_ref = ?", ref)
end

local function delivery_attempted(row)
    local wake = row.wake
    return wake == "sending" or wake == "accepted" or wake == "unknown"
end

local function pickup_for(row)
    if not row.pickup_state then return nil end
    return {state = row.pickup_state, changed = row.pickup_changed, expires = row.pickup_expires, nonce = row.pickup_nonce}
end

local function pickup_owns(claim)
    -- A request by itself cannot block delivery through an existing notice.
    return claim and (claim.state == "verified" or claim.state == "collected" or claim.state == "ack_pending")
end

local function summary(row)
    return {
        ref = row.ref, state = row.state, wake = row.wake, pickup_state = row.pickup_state,
        send_source = row.send_turn and row.send_turn:match("^local%-agent_cli%-") and "cli_action" or nil,
        via = row.state == "acknowledged" and (row.pickup_state == "acknowledged" and "pickup" or "mail") or nil,
        from_role = row.from_role, from_identity = row.from_identity, from_generation = row.from_generation,
        to_role = row.to_role, to_identity = row.to_identity, to_generation = row.to_generation,
        created = row.created, updated = row.updated, sent_at = row.sent_at,
        read_at = row.read_at, acknowledged_at = row.acknowledged_at,
    }
end

local function prompt(kind, row)
    return "HJPOST/1 " .. kind .. " " .. row.ref .. " " .. row.proof
end

local function proof_live(row, now)
    return row.proof ~= nil and row.proof_expires ~= nil
        and now >= row.updated and now < row.proof_expires
end

local function receipt_live(row, now)
    return row.receipt_code ~= nil and row.receipt_expires ~= nil
        and now >= row.updated and now < row.receipt_expires
end

local function mark_stale(row, now, reason)
    hj.sql([[
        UPDATE mail SET state = 'stale', updated = ?, proof = NULL, proof_expires = NULL,
            receipt_code = NULL, receipt_expires = NULL WHERE ref = ?
    ]], now, row.ref)
    hj.sql([[
        UPDATE outbox SET state = 'superseded', updated = ?
        WHERE ref = ? AND kind = 'mail' AND state IN ('queued_local','held')
    ]], now, row.delivery_ref)
    C.audit("mail_stale", row.ref, reason)
    return by_ref(row.ref)
end

local function mail_transition(row, now)
    if row.state == "acknowledged" or row.state == "stale" then return end
    if row.source_current ~= 1 or row.target_current ~= 1 then
        return "stale", "binding_changed"
    end
    if row.state == "authorizing" and not proof_live(row, now) then
        return "stale", "send_proof_expired"
    end
    if (row.state == "ack_pending" and not proof_live(row, now))
        or (row.state == "read" and row.receipt_code and not receipt_live(row, now)) then
        return "read", row.state
    end
end

local function pickup_transition(row, claim, now, next_mail_state)
    if not claim or (claim.state ~= "pending" and not pickup_owns(claim)) then return end
    local state = next_mail_state or row.state
    if state == "stale" then return "cancelled", "binding_changed" end
    if now < claim.changed or now >= claim.expires
        or (claim.state == "collected" and (next_mail_state or not row.receipt_code))
        or (claim.state == "ack_pending" and state ~= "ack_pending") then
        return "expired", "challenge_elapsed"
    end
end

local function transitions(row, claim, now)
    local state, reason = mail_transition(row, now)
    local pickup_state, pickup_reason = pickup_transition(row, claim, now, state)
    return state, reason, pickup_state, pickup_reason
end

local function needs_refresh(row, claim, now)
    local state, _, pickup_state = transitions(row, claim, now)
    return state ~= nil or pickup_state ~= nil
end

local function apply_mail_transition(row, now, state, reason)
    if state == "stale" then return mark_stale(row, now, reason) end
    if state == "read" then
        hj.sql([[
            UPDATE mail SET state = 'read', updated = ?, proof = NULL, proof_expires = NULL,
                receipt_code = NULL, receipt_expires = NULL WHERE ref = ?
        ]], now, row.ref)
        C.audit("mail_challenge_expired", row.ref, reason)
        return by_ref(row.ref)
    end
    return row
end

local function close_pickup(row, claim, state, reason, now)
    if row.state ~= "stale" and row.state ~= "acknowledged"
        and (claim.state == "collected" or claim.state == "ack_pending")
        and (row.state ~= "read" or row.receipt_code or row.proof) then
        hj.sql([[
            UPDATE mail SET state = 'read', updated = ?, proof = NULL, proof_expires = NULL,
                receipt_code = NULL, receipt_expires = NULL WHERE ref = ?
        ]], now, row.ref)
    end
    hj.sql("UPDATE mail_pickups SET state = ?, changed = ?, expires = NULL, nonce = NULL WHERE ref = ?",
        state, now, row.ref)
    C.audit("mail_pickup_" .. state, row.ref, reason)
    row = by_ref(row.ref)
    return row, pickup_for(row)
end

-- Actual changes run only in a write transaction. Read paths use the same rules.
local function refresh(row, now)
    local claim = pickup_for(row)
    local state, reason, pickup_state, pickup_reason = transitions(row, claim, now)
    row = apply_mail_transition(row, now, state, reason)
    if pickup_state then
        return close_pickup(row, claim, pickup_state, pickup_reason, now)
    end
    return row, claim
end

local function same_challenge(row, observed)
    return row.state == observed.state and row.updated == observed.updated
        and row.proof == observed.proof and row.proof_expires == observed.proof_expires
        and row.receipt_code == observed.receipt_code and row.receipt_expires == observed.receipt_expires
        and row.pickup_state == observed.pickup_state and row.pickup_changed == observed.pickup_changed
        and row.pickup_expires == observed.pickup_expires and row.pickup_nonce == observed.pickup_nonce
end

local function persist_observations(observations, observed_at)
    for _, observed in ipairs(observations) do
        C.tx(function()
            local row = by_ref(observed.ref)
            if not row then return end
            -- Keep the time that proved this exact challenge expired, even if the clock moved.
            local now = same_challenge(row, observed) and observed_at or hj.now()
            refresh(row, now)
        end)
    end
end

local function read_after_refresh(read, confirm_denial)
    for attempt = 1, READ_ATTEMPTS do
        local view = C.snapshot(read)
        if view.denied then
            C.need(attempt < READ_ATTEMPTS, "mail_maintenance_pending")
            C.need(not confirm_denial(), "mail_unavailable")
        elseif #view.observations > 0 then
            C.need(attempt < READ_ATTEMPTS, "mail_maintenance_pending")
            persist_observations(view.observations, view.now)
        else
            return view.result
        end
    end
end

local function send_result(row)
    local result = {ref = row.ref, state = row.state}
    if row.state == "authorizing" then result.final = prompt("SEND", row) end
    return result
end

function M.send(to_role, key, body)
    C.token(to_role)
    C.token(key)
    C.need(type(body) == "string" and #body > 0 and #body <= BODY_BYTES
        and not body:find("\0", 1, true) and utf8.len(body), "invalid_mail_body")
    local caller = C.caller()
    return C.tx(function()
        local source = R.by_thread(caller)
        C.need(source, "mail_sender_unbound")
        local now = hj.now()
        local existing = C.one([[
            SELECT ref, from_role, from_identity, from_thread, from_generation, to_role, body = ? AS same_body
            FROM mail WHERE from_role = ? AND from_generation = ? AND idem_key = ?
        ]], body, source.role, source.generation, key)
        if existing then
            C.need(source_matches(existing, source), "mail_sender_unbound")
            C.need(existing.to_role == to_role and existing.same_body == 1, "mail_key_conflict")
            return send_result(refresh(by_ref(existing.ref), now))
        end

        local target = R.by_role(to_role)
        C.need(target, "mail_target_unbound")
        local ref, delivery_ref, proof = hj.random(), hj.random(), hj.random()
        local overlap = C.one("SELECT 1 FROM mail WHERE delivery_ref = ? OR ref = ?", ref, delivery_ref)
        C.need(ref ~= delivery_ref and not overlap, "mail_reference_collision")
        hj.sql([[
            INSERT INTO mail(ref, delivery_ref, from_role, from_identity, from_thread, from_generation,
                to_role, to_identity, to_thread, to_generation, idem_key, body, state, created,
                updated, proof, proof_expires)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'authorizing',?,?,?,?)
        ]], ref, delivery_ref, source.role, source.identity, source.thread_id, source.generation,
            target.role, target.identity, target.thread_id, target.generation, key, body,
            now, now, proof, now + CHALLENGE_MS)
        C.audit("mail_authorizing", ref, "awaiting_send_proof")
        return send_result(by_ref(ref))
    end)
end

function M.inbox()
    local caller = C.caller()
    return read_after_refresh(function()
        local target = R.by_thread(caller)
        C.need(target, "mail_recipient_unbound")
        local now = hj.now()
        local messages = hj.array()
        local observations = {}
        local rows = hj.sql(mail_view .. [[
            WHERE m.to_thread = ? AND m.to_role = ? AND m.to_generation = ? AND m.to_identity = ?
            AND m.sent_at IS NOT NULL AND m.state <> 'stale' ORDER BY m.created, m.ref
        ]], caller, target.role, target.generation, target.identity)
        for _, row in ipairs(rows) do
            if needs_refresh(row, pickup_for(row), now) then
                observations[#observations + 1] = row
                if #observations == MAINTENANCE_BATCH then break end
            else
                messages[#messages + 1] = summary(row)
            end
        end
        return {result = {messages = messages}, observations = observations, now = now}
    end)
end

local function with_recipient(ref, action)
    C.ref(ref)
    local caller = C.caller()
    local outcome = C.tx(function()
        local row = by_delivery_ref(ref)
        if not row then return {error = "mail_unavailable"} end
        if not target_matches(row, R.by_thread(caller)) then
            C.audit("mail_access_denied", row.ref, "recipient_binding")
            return {error = "mail_unavailable"}
        end
        local now = hj.now()
        local claim
        row, claim = refresh(row, now)
        if row.state == "authorizing" or row.state == "stale" or row.state == "acknowledged"
            or pickup_owns(claim) or not delivery_attempted(row) then
            return {error = "mail_unavailable"}
        end
        return action(row, now, claim)
    end)
    C.need(not outcome.error, outcome.error)
    return outcome
end

local function issue_receipt(row, now, duration)
    hj.sql([[
        UPDATE mail SET state = 'read', updated = ?, read_at = COALESCE(read_at, ?),
            receipt_code = ?, receipt_expires = ? WHERE ref = ?
    ]], now, now, hj.random(), now + duration, row.ref)
    C.audit("mail_read", row.ref, "receipt_issued")
    return by_ref(row.ref)
end

local function read_result(row)
    local body = C.one("SELECT body FROM mail WHERE ref = ?", row.ref).body
    return {
        ref = row.ref, body = body, receipt_code = row.receipt_code,
        from_role = row.from_role, from_identity = row.from_identity,
        from_generation = row.from_generation, to_role = row.to_role,
        untrusted = true,
    }
end

function M.receive(ref)
    return with_recipient(ref, function(row, now, claim)
        if claim and claim.state == "pending" then
            row = close_pickup(row, claim, "cancelled", "native_receive", now)
        end
        if not row.receipt_code then row = issue_receipt(row, now, CHALLENGE_MS) end
        return read_result(row)
    end)
end

local function issue_ack(row, now, duration)
    hj.sql([[
        UPDATE mail SET state = 'ack_pending', updated = ?, proof = ?, proof_expires = ? WHERE ref = ?
    ]], now, hj.random(), now + duration, row.ref)
    C.audit("mail_ack_pending", row.ref, "awaiting_ack_proof")
    return by_ref(row.ref)
end

function M.ack(ref, receipt_code)
    C.ref(receipt_code)
    return with_recipient(ref, function(row, now)
        if not row.receipt_code or row.receipt_code ~= receipt_code then
            C.audit("mail_ack_denied", row.ref, "invalid_receipt")
            return {error = "mail_unavailable"}
        end
        if row.state == "read" then row = issue_ack(row, now, CHALLENGE_MS) end
        return {ref = row.ref, final = prompt("ACK", row)}
    end)
end

local function pickup_denied(row, detail)
    C.audit("mail_pickup_denied", row.ref, detail)
    return {error = "mail_unavailable"}
end

local function with_pickup(ref, action)
    C.ref(ref)
    local caller = C.caller()
    local outcome = C.tx(function()
        local row = by_ref(ref)
        if not row then return {error = "mail_unavailable"} end
        local now = hj.now()
        local claim
        row, claim = refresh(row, now)
        if not target_matches(row, R.by_thread(caller)) then
            return pickup_denied(row, "recipient_binding")
        end
        if row.state == "authorizing" or row.state == "stale" or row.state == "acknowledged" then
            return pickup_denied(row, "mail_state")
        end
        return action(row, claim, now)
    end)
    C.need(not outcome.error, outcome.error)
    return outcome
end

local function pickup_available(row)
    return row.state == "ready" or (row.state == "read" and not row.receipt_code)
end

function M.pickup(ref, recover_nonce)
    return with_pickup(ref, function(row, claim, now)
        if row.state == "ack_pending" then return pickup_denied(row, "ack_pending") end
        if claim and (claim.state == "pending" or pickup_owns(claim)) then
            return {ref = row.ref, pickup_state = claim.state, nonce = recover_nonce and claim.nonce or nil}
        end
        if not pickup_available(row) then return pickup_denied(row, "mail_already_read") end

        local nonce = hj.random()
        hj.sql([[
            INSERT INTO mail_pickups(ref, state, changed, expires, nonce) VALUES (?, 'pending', ?, ?, ?)
            ON CONFLICT(ref) DO UPDATE SET state = 'pending', changed = excluded.changed, expires = excluded.expires,
                nonce = excluded.nonce, claim_turn = NULL, claim_item = NULL
        ]], row.ref, now, now + PICKUP_MS, nonce)
        C.audit("mail_pickup_pending", row.ref, "awaiting_claim_proof")
        return {ref = row.ref, pickup_state = "pending", final = "HJPOST/1 CLAIM " .. row.ref .. " " .. nonce}
    end)
end

function M.collect(ref, nonce)
    C.ref(nonce)
    return with_pickup(ref, function(row, claim, now)
        if not claim or claim.nonce ~= nonce or (claim.state ~= "verified" and claim.state ~= "collected") then
            return pickup_denied(row, "claim_unavailable")
        end
        if claim.state == "verified" then
            if not pickup_available(row) then return pickup_denied(row, "mail_already_read") end
            hj.sql("UPDATE mail_pickups SET state = 'collected', changed = ?, expires = ? WHERE ref = ?",
                now, now + PICKUP_MS, row.ref)
            row = issue_receipt(row, now, PICKUP_MS)
            C.audit("mail_pickup_collected", row.ref, "receipt_issued")
        end
        return read_result(row)
    end)
end

function M.pickup_ack(ref, nonce, receipt_code)
    C.ref(nonce)
    C.ref(receipt_code)
    return with_pickup(ref, function(row, claim, now)
        if not claim or claim.nonce ~= nonce or row.receipt_code ~= receipt_code
            or (claim.state ~= "collected" and claim.state ~= "ack_pending") then
            return pickup_denied(row, "receipt_unavailable")
        end
        if claim.state == "collected" then
            hj.sql("UPDATE mail_pickups SET state = 'ack_pending', changed = ?, expires = ? WHERE ref = ?",
                now, now + PICKUP_MS, row.ref)
            row = issue_ack(row, now, PICKUP_MS)
        end
        return {ref = row.ref, final = prompt("ACK", row)}
    end)
end

local function may_see(row, caller)
    return not caller or (row.source_current == 1 and row.from_thread == caller)
        or (row.target_current == 1 and row.to_thread == caller and row.sent_at ~= nil)
end

function M.status(ref, is_admin)
    C.ref(ref)
    local caller = not is_admin and C.caller() or nil
    local function confirm_denial()
        return C.tx(function()
            local row = by_ref(ref)
            if row and may_see(row, caller) then return false end
            if row then C.audit("mail_status_denied", ref, "participant_binding") end
            return true
        end)
    end
    return read_after_refresh(function()
        local row = by_ref(ref)
        C.need(row, "mail_unavailable")
        if not may_see(row, caller) then return {denied = true} end
        local now = hj.now()
        local observations = needs_refresh(row, pickup_for(row), now) and {row} or {}
        local result = summary(row)
        if is_admin then
            result.send_turn = row.send_turn
            result.send_item = row.send_item
            result.ack_turn = row.ack_turn
            result.ack_item = row.ack_item
        end
        return {result = result, observations = observations, now = now}
    end, confirm_denial)
end

local function pending(row, claim)
    if row.state == "authorizing" then
        return {ref = row.ref, thread_id = row.from_thread, final = prompt("SEND", row), kind = "send"}
    end
    if row.state == "ack_pending" then
        local notice = claim and claim.state == "ack_pending" and ("HJPOST/1 COLLECT " .. row.ref)
            or ("HJPOST/1 MAIL " .. row.delivery_ref)
        return {
            ref = row.ref, thread_id = row.to_thread, final = prompt("ACK", row), kind = "ack",
            notice = notice,
        }
    end
    if claim and claim.state == "pending" and pickup_available(row) then
        return {
            ref = row.ref, thread_id = row.to_thread, kind = "pickup",
            final = "HJPOST/1 CLAIM " .. row.ref .. " " .. claim.nonce,
            notice = "HJPOST/1 PICKUP " .. row.ref,
        }
    end
end

function M.proofs()
    local view = C.snapshot(function()
        local result, observations = {}, {}
        local now = hj.now()
        local rows = hj.sql(mail_view .. [[
            JOIN (
                SELECT ref FROM mail WHERE state IN ('authorizing','ack_pending')
                UNION
                SELECT ref FROM mail_pickups WHERE state IN ('pending','verified','collected','ack_pending')
            ) active ON m.ref = active.ref ORDER BY m.ref
        ]])
        for _, row in ipairs(rows) do
            local claim = pickup_for(row)
            if needs_refresh(row, claim, now) then
                if #observations < MAINTENANCE_BATCH then observations[#observations + 1] = row end
            else
                local proof = pending(row, claim)
                if proof then result[#result + 1] = proof end
            end
        end
        return {result = result, observations = observations, now = now}
    end)
    persist_observations(view.observations, view.now)
    return view.result
end

local function evidence_id(value)
    return type(value) == "string" and #value > 0 and #value <= 256 and not value:find("%z")
end

function M.commit(proof, evidence)
    if type(proof) ~= "table" or type(evidence) ~= "table"
        or not evidence_id(evidence.turn_id) or not evidence_id(evidence.item_id) then
        return false
    end
    return C.tx(function()
        local row = by_ref(proof.ref)
        if not row then return false end
        local now = hj.now()
        local claim
        row, claim = refresh(row, now)
        local expected = pending(row, claim)
        if not expected or proof.kind ~= expected.kind or proof.thread_id ~= expected.thread_id
            or proof.final ~= expected.final or proof.notice ~= expected.notice then
            return false
        end
        local thread, turn, item = proof.thread_id, evidence.turn_id, evidence.item_id
        if C.one("SELECT 1 FROM mail WHERE from_thread = ? AND send_turn = ? AND send_item = ?", thread, turn, item)
            or C.one("SELECT 1 FROM mail WHERE to_thread = ? AND ack_turn = ? AND ack_item = ?", thread, turn, item)
            or C.one([[
                SELECT 1 FROM mail_pickups p JOIN mail m ON m.ref = p.ref
                WHERE m.to_thread = ? AND p.claim_turn = ? AND p.claim_item = ?
            ]], thread, turn, item) then
            C.audit("mail_proof_denied", row.ref, "evidence_replay")
            return false
        end
        if proof.kind == "send" then
            hj.sql([[
                UPDATE mail SET state = 'ready', sent_at = ?, updated = ?, send_turn = ?, send_item = ?,
                    proof = NULL, proof_expires = NULL WHERE ref = ?
            ]], now, now, turn, item, row.ref)
            C.enqueue("mail", row.delivery_ref, row.to_thread, row.to_role, row.to_generation)
            C.audit("mail_ready", row.ref, "verified_send")
        elseif proof.kind == "pickup" then
            hj.sql([[
                UPDATE mail_pickups SET state = 'verified', changed = ?, expires = ?, claim_turn = ?, claim_item = ?
                WHERE ref = ?
            ]], now, now + PICKUP_MS, turn, item, row.ref)
            hj.sql([[
                UPDATE outbox SET state = 'superseded', updated = ?
                WHERE ref = ? AND kind = 'mail' AND state IN ('queued_local','held')
            ]], now, row.delivery_ref)
            C.audit("mail_pickup_verified", row.ref, "verified_claim")
        else
            local via_pickup = claim and claim.state == "ack_pending"
            if not via_pickup and not delivery_attempted(row) then return false end
            hj.sql([[
                UPDATE mail SET state = 'acknowledged', acknowledged_at = ?, updated = ?, ack_turn = ?, ack_item = ?,
                    proof = NULL, proof_expires = NULL, receipt_code = NULL, receipt_expires = NULL WHERE ref = ?
            ]], now, now, turn, item, row.ref)
            if via_pickup then
                close_pickup(by_ref(row.ref), claim, "acknowledged", "verified_ack", now)
            else
                hj.sql("UPDATE outbox SET state = 'confirmed', updated = ? WHERE ref = ? AND kind = 'mail'",
                    now, row.delivery_ref)
            end
            C.audit("mail_acknowledged", row.ref, "verified_ack")
        end
        return true
    end)
end

-- A native wake resolver may see the destination, never the mail body,
-- proof, receipt code or pickup nonce. Keep this read-only inside its snapshot.
function M.pending_notice(ref)
    local row = by_ref(C.ref(ref))
    if not row or row.source_current ~= 1 or row.target_current ~= 1 or row.state ~= "ready"
        or row.wake ~= "accepted" or pickup_owns(pickup_for(row)) then return nil end
    return {ref = row.delivery_ref, target = row.to_thread, role = row.to_role, generation = row.to_generation}
end

function M.valid_outbox(entry, preview)
    if entry.kind ~= "mail" then return false end
    local row = by_delivery_ref(entry.ref)
    if not row then return false end
    local state, owned
    if preview then
        -- Project the expiry rules into the read snapshot without expiring
        -- credentials, cancelling claims or writing to the audit trail.
        local claim = pickup_for(row)
        local next_state, _, closed = transitions(row, claim, hj.now())
        state, owned = next_state or row.state, not closed and pickup_owns(claim)
    else
        local claim
        row, claim = refresh(row, hj.now())
        state, owned = row.state, pickup_owns(claim)
    end
    return not owned and (state == "ready" or state == "read" or state == "ack_pending")
        and entry.target == row.to_thread and entry.role == row.to_role and entry.generation == row.to_generation
end

return M
