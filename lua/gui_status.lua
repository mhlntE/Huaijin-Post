local G = {}

local catalog = {
    {
        platform = "codex-desktop",
        evidence_level = "historical_native",
        official = {
            kind = "codex_app_server",
            command = "--operator discover",
            scope = "native_session",
            requirements = "An authorized Codex workspace with the official App Server and native queue.",
        },
        limitation = "Historical Desktop trials verified native turns. Live session verification and V5 acceptance are separate.",
        next_step = "In an authorized workspace, verify the existing Desktop session and its native turn evidence.",
    },
    {
        platform = "antigravity-desktop",
        evidence_level = "provider_api",
        official = {
            kind = "official_sidecar",
            path = "tools/antigravity/antigravity-desktop-sidecar.ps1",
            command = "& ./tools/antigravity/antigravity-desktop-sidecar.ps1 -ConfigPath <approved-config>",
            scope = "desktop_sidecar_one_shot",
            requirements = "Manually enable the supplied Sidecar with restart_policy=never. It uses App-provided agentapi send-message for one approved existing conversation.",
        },
        card = "Confirm MCP Apps and ui/message in Antigravity Desktop independently of Sidecar support.",
        cli = "antigravity",
        limitation = "The App Sidecar submits one fixed notice to an approved existing conversation. Submission leaves native wake and receipt verification pending.",
        next_step = "Use the bundled Sidecar configuration examples, then verify the exact native conversation.",
    },
    {
        platform = "dsh-desktop",
        evidence_level = "protocol_only",
        official = {
            kind = "dsh_web_plugin",
            path = "tools/dsh/index.mjs",
            command = "dsh --profile web --patch <approved-patch>",
            scope = "web_only",
            requirements = "Use the DSH Web 0.4.0-rc.1 SDK, Node 24.22.3 through 24.x or 26.13.1 and newer, and allowlisted Web sessions.",
        },
        card = "Confirm MCP Apps and ui/message in DSH Desktop itself. The Web plugin exercises a different host.",
        cli = "dsh",
        limitation = "The bundled plugin uses official DSH Web follow-up and event APIs. Native Desktop messaging remains unverified.",
        next_step = "Check MCP Apps in Desktop, or configure and test the separate DSH Web plugin.",
    },
    {
        platform = "workbuddy",
        evidence_level = "protocol_only",
        card = "Confirm ui/message in the WorkBuddy desktop card host. Embedded view and CodeBuddy Web support alone leave it unverified.",
        cli = "workbuddy-code",
        limitation = "Mounted card evidence is available at the protocol layer. Native targeted wake in WorkBuddy needs host verification.",
        next_step = "Mount the card in one authorized WorkBuddy conversation and verify the host prompt action.",
    },
    {
        platform = "claude-desktop",
        evidence_level = "provider_api",
        card = "Use an approved Claude Desktop mode with 3P MCP Apps support and verify ui/message in that conversation.",
        cli = "claude-code",
        limitation = "A Deep Link opens an existing conversation. A supported, mounted 3P MCP App can request a prompt, subject to host behavior.",
        next_step = "Check MCP Apps support in the approved Desktop mode and verify the target conversation's actual turn.",
    },
    {
        platform = "zcode",
        evidence_level = "protocol_only",
        card = "Confirm MCP Apps and ui/message support in the ZCode Desktop release before using a card.",
        cli = "zcode-cli",
        limitation = "Existing ZCode CLI evidence covers the separate CLI. Native turns in ZCode Desktop remain unverified.",
        next_step = "Check whether the authorized ZCode Desktop supports MCP Apps in the target conversation.",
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
        next_step = "Verify access to the Cloud Agents API, then independently verify the designated session in Agents Window.",
    },
    {
        platform = "claude-cage",
        evidence_level = "provider_api",
        official = {
            kind = "shared_agent_workbench",
            command = "--operator gui-cage <cage-exe> <workspace> <shared-session-id> <desktop-terminal-id> <request-id> --authorize",
            scope = "workbench_notice_only",
            requirements = "Windows Cage, an authorized existing shared Claude Code workbench, explicit one-shot authorization, and a prepared notice and final marker on stdin.",
        },
        card = "Confirm MCP Apps and ui/message in the selected Cage GUI host. A shared-folder MCP connection provides transport only.",
        cli = "claude-cage-code",
        limitation = "The shared workbench route can report acceptance or an observed turn. Its evidence lacks the final item ID required for a native receipt.",
        next_step = "Verify the shared Claude Code workbench and its terminal before authorizing a single notice.",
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
    if spec.official then entries[#entries + 1] = spec.official end
    if not spec.card then return entries end

    local platform = spec.platform
    entries[#entries + 1] = {
        kind = "gui_app", command = "--operator gui-app " .. platform .. " <title>",
        scope = "mounted_view_if_supported",
        requirements = spec.card .. " Mount in the authorized conversation and use the card's explicit send action.",
        limitation = "A host-accepted prompt request is widget evidence. Verify a native turn separately.",
    }
    entries[#entries + 1] = {
        kind = "mcp", command = "--operator mcp " .. platform .. " <title>",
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
            installed = source == "unknown" and hj.null or installed,
            discovery_source = source,
            entrypoints = entrypoints(spec),
            evidence_level = spec.evidence_level,
            v5_verified = false,
            limitation = spec.limitation,
            next_step = next_step(spec, installed, source),
        }
    end
    return { platforms = rows }
end

return G
