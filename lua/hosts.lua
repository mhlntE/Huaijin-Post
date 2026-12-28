local C = require("common")
local H = {}

function H.install()
    hj.sql([[
        CREATE TABLE managed_hosts (
            thread_id TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            created INTEGER NOT NULL
        ) STRICT
    ]])
end

-- The caller first verifies the new thread through its official host connection.
function H.record(thread_id, platform, kind, title)
    thread_id = C.uuid(thread_id)
    C.need(platform == "codex" and kind == "cli", "unsupported_host_origin")
    C.need(type(title) == "string" and #title <= 1024 and utf8.len(title)
        and title:find("[^%s]") and not title:find("[%z\1-\31\127]"), "invalid_host_title")
    local _, changed = hj.sql([[
        INSERT INTO managed_hosts(thread_id, platform, kind, title, created)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(thread_id) DO UPDATE SET title = excluded.title
        WHERE managed_hosts.platform = excluded.platform AND managed_hosts.kind = excluded.kind
    ]], thread_id, platform, kind, title, hj.now())
    C.need(changed == 1, "host_origin_conflict")
end

function H.annotate(roster_result)
    local origins = {}
    for _, record in ipairs(hj.sql([[
        SELECT h.thread_id, h.platform, h.kind, e.lease_generation, e.lease_until
        FROM managed_hosts h LEFT JOIN bridge_endpoints e ON h.thread_id = e.thread_id
    ]])) do
        origins[record.thread_id] = record
    end
    for _, thread in ipairs(roster_result.threads) do
        local origin = origins[thread.thread_id]
        if origin then
            thread.platform = origin.platform
            thread.kind = origin.kind
            if origin.kind == "agent_cli" then
                thread.seat_generation = origin.lease_generation
                thread.native_liveness = "unknown"
                if not origin.lease_until or origin.lease_until <= hj.now() then
                    thread.connection = "disconnected"
                else
                    thread.connection = origin.lease_until == math.maxinteger and "paired" or "channel"
                end
            end
        else
            local native = thread.source == "cli" or thread.source == "vscode" or thread.source == "appServer"
            thread.platform = native and "codex" or "unknown"
            thread.kind = thread.source == "cli" and "cli" or "unknown"
        end
    end
    return roster_result
end

return H
