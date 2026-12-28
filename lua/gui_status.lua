local G = {}

local catalog = {
    {
        platform = "codex-desktop",
        evidence_level = "native_receipt", cli_native_verified = true,
        native_evidence = {
            level = "native_receipt", recorded_in = "G6", bidirectional = true, bound_sessions = 2,
            targeted_notices = 2, target_turns = 2, bystander_turns = 0, native_receipts = 2,
            receipt_kind = "codex_turn", sender_status_checks = 2, archived_sessions = 2,
        },
        official = {
            kind = "codex_app_server",
            command = "--operator discover",
            scope = "native_session",
            requirements = "An authorized Codex workspace with the official App Server and native queue.",
        },
        limitation = "G6 verified both directions between two existing Codex Desktop test conversations. The test seats are archived.",
        next_step = "In an authorized workspace, verify the existing Desktop session and its native turn evidence.",
    },
    {
        platform = "antigravity-desktop",
        evidence_level = "provider_api",
        native_evidence = {
            level = "mcp_receipt", recorded_in = "G6", bidirectional = true,
            targeted_notices = 2, native_wakes = 2, mail_pickups = 2,
            bystander_reply_groups_added = 0, receipt_kind = "mcp_response",
            mcp_receipts = 2, native_receipts = 0, independent_final_item_id_observed = false,
        },
        official = {
            kind = "official_sidecar",
            path = "tools/antigravity/antigravity-desktop-sidecar.ps1",
            command = "& ./tools/antigravity/antigravity-desktop-sidecar.ps1 -ConfigPath <approved-config>",
            scope = "desktop_sidecar_one_shot",
            requirements = "Manually enable the supplied Sidecar with restart_policy=never. It uses App-provided agentapi send-message for one approved existing conversation.",
        },
        card = "Confirm MCP Apps and ui/message in Antigravity Desktop independently of Sidecar support.",
        cli = "antigravity",
        limitation = "G6 observed targeted wakes, mail pickup and MCP receipts in both directions. The desktop groups visible replies and did not expose independent turn or final item IDs.",
        next_step = "Use provider turn and final item evidence to verify a native receipt in the exact conversation.",
    },
    {
        platform = "dsh-desktop",
        evidence_level = "protocol_only",
        native_evidence = {
            level = "native_receipt", recorded_in = "G6",
            bound_sessions = 2, native_wakes = 1, mail_pickups = 1,
            receipt_kind = "native_gui", native_receipts = 1,
        },
        official = {
            kind = "dsh_web_plugin",
            path = "tools/dsh/index.mjs",
            command = "dsh --profile web --patch <approved-patch>",
            scope = "web_only",
            requirements = "Use the DSH Web 0.4.0-rc.1 SDK, Node 24.22.3 through 24.x or 26.13.1 and newer, and allowlisted Web sessions.",
        },
        desktop = {
            kind = "dsh_desktop_plugin",
            path = "tools/dsh/desktop-profile.patch.example.yml",
            command = "& '<bundled-dsh.cmd>' plugin --profile desktop add 'link:<approved-tools/dsh>' --offline --ignore-scripts",
            scope = "desktop_profile_allowlisted_sessions",
            requirements = "Use DSH Desktop 0.4.0-rc.1 and an approved Desktop profile. Configure only the designated native session IDs.",
        },
        card = "Confirm MCP Apps and ui/message in DSH Desktop itself. The Web plugin exercises a different host.",
        cli = "dsh",
        limitation = "G6 observed one native Desktop receipt before the CLI change. Both directions require a new native check.",
        next_step = "Use the CLI linked to each desktop seat and verify both native receipts in the original sessions.",
    },
    {
        platform = "workbuddy",
        evidence_level = "protocol_only",
        card = "Confirm ui/message in the WorkBuddy desktop card host. Embedded view and CodeBuddy Web support alone leave it unverified.",
        cli = "workbuddy-code",
        limitation = "Mounted card evidence is available at the protocol layer. Native targeted wake in WorkBuddy needs host verification.",
        next_step = "Verify the authorized WorkBuddy conversation can run the CLI with its own seat and receive an exact wake.",
    },
    {
        platform = "claude-desktop",
        evidence_level = "provider_api",
        card = "Use an approved Claude Desktop mode with 3P MCP Apps support and verify ui/message in that conversation.",
        cli = "claude-code",
        limitation = "A Deep Link opens an existing conversation. A supported, mounted 3P MCP App can request a prompt, subject to host behavior.",
        next_step = "Verify a CLI send and an exact native turn in the approved Claude Desktop mode.",
    },
    {
        platform = "zcode",
        evidence_level = "protocol_only",
        card = "Confirm MCP Apps and ui/message support in the ZCode Desktop release before using a card.",
        cli = "zcode-cli",
        limitation = "Existing ZCode CLI evidence covers the separate CLI. Native turns in ZCode Desktop remain unverified.",
        next_step = "Verify the target ZCode Desktop conversation, its CLI environment and its native wake.",
    },
    {
        platform = "grok-desktop",
        evidence_level = "provider_api",
        official = {
            kind = "cloud_agent_api",
            path = "tools/grok/grok_cloud.py",
            command = "python tools/grok/grok_cloud.py --help",
            scope = "cloud_only",
            requirements = "Use the status or remind subcommand with explicit authorization, a provider credential and an existing approved cloud agent. Remind submits one fixed notice.",
        },
        card = "Confirm MCP Apps and ui/message on the selected Agents Window surface independently of Cloud Agents.",
        cli = "grok-build",
        limitation = "The Cloud Agents helper submits a follow-up to an existing cloud session. Agents Window identity and local GUI turns require separate verification.",
        next_step = "Verify the existing Agents Window session and its local CLI environment.",
    },
    {
        platform = "claude-cage",
        evidence_level = "provider_api",
        native_evidence = {
            level = "mcp_receipt", recorded_in = "G6", bidirectional = true,
            targeted_notices = 2, target_turns = 2, bystander_turns = 0,
            receipt_kind = "mcp_response", mcp_receipts = 2, native_receipts = 0,
            independent_final_item_id_observed = false,
        },
        official = {
            kind = "shared_agent_workbench",
            command = "--operator gui-cage <cage-exe> <workspace> <shared-session-id> <desktop-terminal-id> <request-id> --authorize",
            scope = "workbench_notice_only",
            requirements = "Windows Cage, an authorized existing shared Claude Code workbench, explicit one-shot authorization, and a prepared notice and final marker on stdin.",
        },
        card = "Confirm MCP Apps and ui/message in the selected Cage GUI host. A shared-folder MCP connection provides transport only.",
        cli = "claude-cage-code",
        limitation = "G6 recorded a turn in each of two existing conversations and used MCP response receipts. The independent final item ID required for a native receipt was unavailable.",
        next_step = "Obtain an independently observable final item ID from the approved native host and verify the native receipt.",
    },
}

local discovery_sources = {
    app_paths = true, companion = true, installed_app = true, invalid_override = true,
    not_found = true, override = true, path = true, well_known = true,
}

local function desktop_candidates()
    local candidates = {}
    local ok, rows = pcall(hj.platforms)
    if ok and type(rows) == "table" then
        for _, row in ipairs(rows) do
            if row.kind == "desktop" then candidates[row.platform] = row end
        end
    end
    return candidates
end

local function entrypoints(spec)
    local entries = hj.array()
    if spec.platform ~= "codex-desktop" then
        entries[#entries + 1] = {
            kind = "agent_cli", scope = "paired_conversation",
            command = "--operator pair-cli " .. spec.platform .. " <title> <scope> <native-id> <absolute-seat-file>",
            send = "hjpost send <role> <idempotency-key> <body>",
            requirements = "Use an approved per-conversation CLI environment. A paired seat does not prove a running GUI.",
        }
    end
    if spec.platform == "claude-cage" then
        entries[#entries + 1] = {
            kind = "cage_cli", scope = "dedicated_shared_channel",
            command = "--operator cage-cli <title> <scope> <native-id> <absolute-new-channel>",
            requirements = "Use one trusted shared channel per conversation. The guest runs hjpost with HJPOST_CAGE_CLI.",
        }
    end
    if spec.official then entries[#entries + 1] = spec.official end
    if spec.desktop then entries[#entries + 1] = spec.desktop end
    if not spec.card then return entries end

    local platform = spec.platform
    entries[#entries + 1] = {
        kind = "gui_app", can_send = false, command = "--operator gui-app " .. platform .. " <title>",
        scope = "mounted_view_if_supported",
        requirements = spec.card .. " Optional compatibility path for receiving only.",
        limitation = "A host-accepted prompt request is widget evidence. Verify a native turn separately.",
    }
    entries[#entries + 1] = {
        kind = "mcp", can_send = false, command = "--operator mcp " .. platform .. " <title>",
        scope = "connection_pull_only",
    }
    entries[#entries + 1] = {
        kind = "companion_cli", command = "--operator station " .. spec.cli .. " <title> <cli-entry>",
        scope = "cli_only",
    }
    return entries
end

local function next_step(spec, installed, source)
    if source == "invalid_override" then
        return "Correct or remove the invalid discovery override, then run gui-status again."
    end
    if not installed and spec.platform ~= "grok-desktop" then
        return "Confirm that the desktop client is installed and discoverable. " .. spec.next_step
    end
    return spec.next_step
end

function G.get()
    local candidates = desktop_candidates()
    local rows = hj.array()
    for _, spec in ipairs(catalog) do
        local candidate = candidates[spec.platform]
        local source = candidate and discovery_sources[candidate.source] and candidate.source or "unknown"
        local installed = candidate and candidate.found == true or false
        rows[#rows + 1] = {
            platform = spec.platform,
            outbound = "hjpost send", cli_native_verified = spec.cli_native_verified == true,
            installed = source == "unknown" and hj.null or installed,
            discovery_source = source,
            entrypoints = entrypoints(spec),
            evidence_level = spec.evidence_level,
            native_evidence = spec.native_evidence or { level = "not_verified" },
            live_session_status = "not_checked",
            v5_verified = false,
            limitation = spec.limitation,
            next_step = next_step(spec, installed, source),
        }
    end
    return { platforms = rows }
end

return G
