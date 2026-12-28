local X = {}

local ROSTER_PAGE_SIZE = 32
local ROSTER_PAGE_LIMIT = 32
local PROOF_TURN_LIMIT = 6
local SOURCES = {cli = true, vscode = true, appServer = true}
local HEX = "[0-9a-f]"
local UUID = "^" .. HEX:rep(8) .. ("%-" .. HEX:rep(4)):rep(3) .. "%-" .. HEX:rep(12) .. "$"

local function nonempty(value)
    return type(value) == "string" and value ~= ""
end

local function thread_id(value)
    return type(value) == "string" and value:match(UUID) ~= nil
end

local function workspace_key(path)
    if not nonempty(path) or path:find("\0", 1, true) then
        return nil
    end
    if path:match("^[A-Za-z]:[/\\]") then
        return path:sub(1, 1):upper() .. path:sub(2):gsub("\\", "/")
    end
    if path:match("^[\\/][\\/]") then
        return (path:gsub("\\", "/"))
    end
    if path:sub(1, 1) == "/" then
        return path
    end
end

local function array_length(value)
    if type(value) ~= "table" or value == hj.null then
        return nil
    end
    local count, last = 0, 0
    for key in pairs(value) do
        if math.type(key) ~= "integer" or key < 1 then
            return nil
        end
        count = count + 1
        last = math.max(last, key)
    end
    if count == last and (count > 0 or hj.json(value) == "[]") then
        return count
    end
end

function X.discover(cfg)
    local workspace = workspace_key(cfg.workspace)
    local prefix = cfg.prefix
    if not workspace or not nonempty(prefix) or prefix:find("\0", 1, true) then
        error("codex_invalid_scope", 0)
    end
    local query = {
        cwd = cfg.workspace,
        searchTerm = prefix,
        currentAccountOnly = true,
        useStateDbOnly = true,
        sourceKinds = {"cli", "vscode", "appServer"},
        modelProviders = hj.array(),
        limit = ROSTER_PAGE_SIZE,
    }
    local rows, used_ids, used_cursors = {}, {}, {}
    for _ = 1, ROSTER_PAGE_LIMIT do
        local page = hj.rpc(cfg.cli, "thread/list", query)
        local count = type(page) == "table" and array_length(page.data)
        if not count or count > ROSTER_PAGE_SIZE then
            error("codex_invalid_roster", 0)
        end
        for _, row in ipairs(page.data) do
            if type(row) ~= "table" or workspace_key(row.cwd) ~= workspace or
               not SOURCES[row.source] or not thread_id(row.id) or
               not nonempty(row.name) or used_ids[row.id] then
                error("codex_invalid_roster", 0)
            end
            used_ids[row.id] = true
            -- The official query filters by substring. The project scope uses a literal prefix.
            if row.name:sub(1, #prefix) == prefix then
                rows[#rows + 1] = {thread_id = row.id, title = row.name, source = row.source}
            end
        end
        local cursor = page.nextCursor
        if cursor == nil or cursor == hj.null then
            return rows
        end
        if not nonempty(cursor) or used_cursors[cursor] then
            error("codex_invalid_cursor", 0)
        end
        used_cursors[cursor] = true
        query.cursor = cursor
    end
    error("codex_incomplete_roster", 0)
end

local function exact_notice(item, notice)
    local content = item.content
    return array_length(content) == 1 and type(content[1]) == "table" and
           content[1].type == "text" and content[1].text == notice
end

local function final_item(turn, expected_final, notice)
    if turn.status ~= "completed" or turn.itemsView ~= "full" or not array_length(turn.items) then
        return nil
    end
    local notice_seen, final, item_ids = notice == nil, nil, {}
    for _, item in ipairs(turn.items) do
        if type(item) ~= "table" or not nonempty(item.id) or item_ids[item.id] then
            return nil
        end
        item_ids[item.id] = true
        if item.type == "agentMessage" and item.phase == "final_answer" then
            if final then
                return nil
            end
            final = item
        elseif not final and not notice_seen and item.type == "userMessage" and
               exact_notice(item, notice) then
            notice_seen = true
        end
    end
    if notice_seen and final and final.text == expected_final then
        return final.id
    end
end

local PROOF_PAGE_LIMIT = 64
local PROOF_CACHE_LIMIT = 128
local PROOF_CURSOR_BYTES = 4096
local PROOF_RECHECK_MS = 30000
local scans, scan_count, access_order = {}, 0, 0

local function forget(key)
    if scans[key] then
        scans[key] = nil
        scan_count = scan_count - 1
    end
end

local function remember(key, scan)
    if not scans[key] then
        if scan_count == PROOF_CACHE_LIMIT then
            local oldest_key, oldest_access = nil, math.maxinteger
            for recorded_key, recorded in pairs(scans) do
                if recorded.access < oldest_access then
                    oldest_key, oldest_access = recorded_key, recorded.access
                end
            end
            forget(oldest_key)
        end
        scan_count = scan_count + 1
    end
    access_order = access_order + 1
    scan.access = access_order
    scans[key] = scan
end

local function exhausted(key)
    remember(key, {done_at = hj.now()})
end

local function read_proof_page(cfg, target, cursor)
    return hj.rpc(cfg.cli, "thread/turns/list", {
        threadId = target,
        sortDirection = "desc",
        itemsView = "full",
        deferImages = true,
        limit = PROOF_TURN_LIMIT,
        cursor = cursor,
    })
end

local function time_seconds(value)
    if math.type(value) == "integer" and value >= 0 then return value end
end

local function inspect_proof_page(page, expected_final, notice, cutoff, seen)
    local count = type(page) == "table" and array_length(page.data)
    if not count or count > PROOF_TURN_LIMIT then
        return nil, "codex_invalid_proof_page"
    end
    local ids, boundary = {}, nil
    for _, turn in ipairs(page.data) do
        if type(turn) ~= "table" or not nonempty(turn.id) or ids[turn.id] or (seen and seen[turn.id]) then
            return nil, "codex_invalid_proof_page"
        end
        ids[turn.id] = true
        local completed = time_seconds(turn.completedAt)
        if turn.status == "completed" and not completed and cutoff then
            if turn.completedAt == nil or turn.completedAt == hj.null then
                return nil, "codex_proof_timestamps_unavailable"
            end
            return nil, "codex_invalid_proof_page"
        end
        if turn.status == "completed" then
            boundary = completed or boundary
        else
            -- Starting time is only a hint for whether it is worth scanning older pages.
            boundary = completed or time_seconds(turn.startedAt) or boundary
        end
    end
    local evidence
    for _, turn in ipairs(page.data) do
        local completed = time_seconds(turn.completedAt)
        if not cutoff or (completed and completed >= cutoff) then
            local item_id = final_item(turn, expected_final, notice)
            if item_id then
                if evidence then
                    return nil, "codex_invalid_proof_page"
                end
                evidence = {turn_id = turn.id, item_id = item_id}
            end
        end
    end
    return {evidence = evidence, ids = ids, boundary = boundary}
end

local function proof_cursor(page, used)
    local cursor = page.nextCursor
    if cursor == nil or cursor == hj.null then return nil end
    if not nonempty(cursor) or #cursor > PROOF_CURSOR_BYTES or cursor:find("\0", 1, true)
        or (used and used[cursor]) then
        return nil, "codex_invalid_proof_cursor"
    end
    return cursor
end

local function search_older(cfg, target, expected_final, notice, cutoff, key, scan)
    local ok, page = pcall(read_proof_page, cfg, target, scan.cursor)
    if not ok then
        forget(key)
        error("codex_proof_cursor_unavailable", 0)
    end
    local result, invalid = inspect_proof_page(page, expected_final, notice, cutoff, scan.ids)
    if not result then
        forget(key)
        error(invalid, 0)
    end
    local cursor, cursor_error = proof_cursor(page, scan.used)
    if cursor_error then
        forget(key)
        error(cursor_error, 0)
    end
    if result.evidence then
        forget(key)
        return result.evidence
    end
    if not cursor or (result.boundary and result.boundary < cutoff) then
        exhausted(key)
        return nil
    end
    if not result.boundary then
        exhausted(key)
        error("codex_proof_timestamps_unavailable", 0)
    end
    if scan.pages + 1 >= PROOF_PAGE_LIMIT then
        exhausted(key)
        error("codex_proof_scan_limit", 0)
    end
    scan.pages = scan.pages + 1
    scan.cursor = cursor
    scan.used[cursor] = true
    for id in pairs(result.ids) do scan.ids[id] = true end
    remember(key, scan)
end

function X.prove(cfg, target, expected_final, notice, issued_at)
    if not thread_id(target) or not nonempty(expected_final) or
       (notice ~= nil and not nonempty(notice)) or
       (issued_at ~= nil and (math.type(issued_at) ~= "integer" or issued_at <= 0)) then
        error("codex_invalid_proof_request", 0)
    end
    -- Proof candidates come from authorized registry/mail workflows. The hot page stays
    -- fresh even when an older search is already advancing for a particular proof.
    if not issued_at then
        local page = read_proof_page(cfg, target)
        local result = inspect_proof_page(page, expected_final, notice)
        return result and result.evidence
    end
    local key = string.pack("s4s4s4s4s4j", workspace_key(cfg.workspace) or "", cfg.cli,
                            target, expected_final, notice or "", issued_at)
    local cutoff = issued_at // 1000
    local ok, page = pcall(read_proof_page, cfg, target)
    if not ok then
        forget(key)
        error(page, 0)
    end
    local head, invalid = inspect_proof_page(page, expected_final, notice, cutoff)
    if not head then
        forget(key)
        error(invalid, 0)
    end
    local cursor, cursor_error = proof_cursor(page)
    if cursor_error then
        forget(key)
        error(cursor_error, 0)
    end
    if head.evidence or not cursor or (head.boundary and head.boundary < cutoff) then
        forget(key)
        return head.evidence
    end
    if not head.boundary then
        forget(key)
        error("codex_proof_timestamps_unavailable", 0)
    end
    local scan = scans[key]
    if scan and scan.done_at then
        local age = hj.now() - scan.done_at
        if age >= 0 and age < PROOF_RECHECK_MS then return nil end
        scan = nil
    end
    scan = scan or {cursor = cursor, used = {[cursor] = true}, ids = head.ids, pages = 1}
    return search_older(cfg, target, expected_final, notice, cutoff, key, scan)
end

return X
