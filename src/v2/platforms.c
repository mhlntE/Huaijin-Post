#include "runtime.h"

#include <lauxlib.h>
#include <stdbool.h>
#include <wchar.h>
#include <wctype.h>

enum platform_index {
    CODEX, CODEX_DESKTOP, ANTIGRAVITY, ANTIGRAVITY_DESKTOP, DSH, DSH_DESKTOP,
    WORKBUDDY_CODE, WORKBUDDY, CLAUDE_CODE, CLAUDE_DESKTOP, ZCODE, GROK_BUILD,
    GROK_DESKTOP, CLAUDE_CAGE, CLAUDE_CAGE_CODE, ZCODE_CLI, PLATFORM_COUNT
};

typedef struct {
    const char *id;
    bool desktop;
#ifdef _WIN32
    const wchar_t *environment;
    const wchar_t *names[3];
    const wchar_t *display[3];
    const wchar_t *user_apps[4];
    const wchar_t *machine_apps[3];
    bool path_lookup;
#endif
} platform_definition;

#ifdef _WIN32

#include "codex_win.h"
#include <shlobj.h>

static const platform_definition platforms[PLATFORM_COUNT] = {
    [CODEX] = {"codex", false, L"HJPOST_BIN_CODEX", {L"codex.exe", L"codex.cmd"},
        {0}, {0}, {0}, true},
    [CODEX_DESKTOP] = {"codex-desktop", true, L"HJPOST_BIN_CODEX_DESKTOP", {L"Codex.exe"},
        {L"Codex", L"OpenAI Codex"},
        {L"Programs\\Codex\\Codex.exe", L"Programs\\OpenAI Codex\\Codex.exe"},
        {L"OpenAI\\Codex\\Codex.exe", L"Codex\\Codex.exe"}, false},
    [ANTIGRAVITY] = {"antigravity", false, L"HJPOST_BIN_ANTIGRAVITY", {L"agy.exe"},
        {0}, {L"agy\\bin\\agy.exe"}, {0}, true},
    [ANTIGRAVITY_DESKTOP] = {"antigravity-desktop", true, L"HJPOST_BIN_ANTIGRAVITY_DESKTOP",
        {L"Antigravity.exe"}, {L"Antigravity", L"Google Antigravity"},
        {L"Programs\\Antigravity\\Antigravity.exe", L"Programs\\Google Antigravity\\Antigravity.exe"},
        {L"Google\\Antigravity\\Antigravity.exe", L"Antigravity\\Antigravity.exe"}, true},
    [DSH] = {"dsh", false, L"HJPOST_BIN_DSH", {L"dsh.cmd"}, {0}, {0}, {0}, true},
    [DSH_DESKTOP] = {"dsh-desktop", true, L"HJPOST_BIN_DSH_DESKTOP", {L"DeepSeek Harness.exe"},
        {L"DeepSeek Harness"}, {L"Programs\\DeepSeek Harness\\DeepSeek Harness.exe",
            L"DeepSeek Harness\\DeepSeek Harness.exe"},
        {L"DeepSeek Harness\\DeepSeek Harness.exe"}, true},
    [WORKBUDDY_CODE] = {"workbuddy-code", false, L"HJPOST_BIN_WORKBUDDY_CODE",
        {L"codebuddy.cmd", L"codebuddy"}, {0}, {0}, {0}, true},
    [WORKBUDDY] = {"workbuddy", true, L"HJPOST_BIN_WORKBUDDY", {L"WorkBuddy.exe", L"WorkBuddy-app.exe"},
        {L"WorkBuddy", L"Tencent WorkBuddy"}, {L"Programs\\WorkBuddy\\WorkBuddy.exe",
            L"Tencent\\WorkBuddy\\WorkBuddy.exe", L"WorkBuddy\\WorkBuddy.exe"},
        {L"Tencent\\WorkBuddy\\WorkBuddy.exe", L"WorkBuddy\\WorkBuddy.exe"}, true},
    [CLAUDE_CODE] = {"claude-code", false, L"HJPOST_BIN_CLAUDE_CODE", {L"claude.exe"},
        {0}, {0}, {0}, true},
    [CLAUDE_DESKTOP] = {"claude-desktop", true, L"HJPOST_BIN_CLAUDE_DESKTOP", {L"Claude.exe"},
        {L"Claude Desktop", L"Claude"}, {L"AnthropicClaude\\Claude.exe"},
        {L"AnthropicClaude\\Claude.exe"}, false},
    [ZCODE] = {"zcode", true, L"HJPOST_BIN_ZCODE", {L"ZCode.exe"}, {L"ZCode", L"Z Code"},
        {L"Programs\\ZCode\\ZCode.exe", L"ZCode\\ZCode.exe"}, {L"ZCode\\ZCode.exe"}, true},
    [GROK_BUILD] = {"grok-build", false, L"HJPOST_BIN_GROK_BUILD", {L"grok.exe"},
        {0}, {0}, {0}, true},
    [GROK_DESKTOP] = {"grok-desktop", true, L"HJPOST_BIN_GROK_DESKTOP", {0},
        {0}, {0}, {0}, false},
    [CLAUDE_CAGE] = {"claude-cage", true, L"HJPOST_BIN_CLAUDE_CAGE", {L"Cage.exe"},
        {L"Claude Cage", L"Cage"}, {L"Programs\\Claude Cage\\Cage.exe", L"Programs\\Cage\\Cage.exe"},
        {L"Claude Cage\\Cage.exe", L"Cage\\Cage.exe"}, true},
    [CLAUDE_CAGE_CODE] = {"claude-cage-code", false, L"HJPOST_BIN_CLAUDE_CAGE_CODE", {L"Cage.exe"},
        {0}, {0}, {0}, true},
    [ZCODE_CLI] = {"zcode-cli", false, L"HJPOST_BIN_ZCODE_CLI", {L"zcode.cjs"},
        {0}, {0}, {0}, true},
};

typedef struct {
    wchar_t *entry;
    const char *source;
    bool found;
} candidate;

static bool separator(wchar_t c) {
    return c == L'\\' || c == L'/';
}

static bool safe_absolute_path(const wchar_t *path) {
    if (!absolute_path(path) || wcslen(path) >= 32767) return false;
    const wchar_t *drive = wcsncmp(path, L"\\\\?\\", 4) == 0 ? path + 4 : path;
    const wchar_t root[] = {drive[0], L':', L'\\', L'\0'};
    if (GetDriveTypeW(root) == DRIVE_REMOTE) return false;
    const wchar_t *part = drive + 3;
    for (const wchar_t *p = part;; p++) {
        if (*p == L'\0' || separator(*p)) {
            if (p > part && (p[-1] == L'.' || p[-1] == L' ')) return false;
            if (!*p) return true;
            part = p + 1;
        } else if (*p < L' ' || wcschr(L":\"<>|?*", *p)) {
            return false;
        }
    }
}

static const wchar_t *file_name(const wchar_t *path) {
    const wchar_t *name = path;
    for (const wchar_t *p = path; *p; p++) {
        if (separator(*p)) name = p + 1;
    }
    return name;
}

static wchar_t *parent_path(const wchar_t *path) {
    const wchar_t *name = file_name(path);
    if (name == path) return NULL;
    size_t length = (size_t)(name - path);
    wchar_t *parent = malloc((length + 1) * sizeof *parent);
    if (parent) {
        wmemcpy(parent, path, length);
        parent[length] = L'\0';
    }
    return parent;
}

static void accept(candidate *result, wchar_t *path, const char *source) {
    result->entry = path;
    result->source = source;
    result->found = true;
}

static bool named_path(const wchar_t *path, const wchar_t *component) {
    size_t len = wcslen(component);
    for (const wchar_t *part = path; *part;) {
        const wchar_t *end = part;
        while (*end && !separator(*end)) end++;
        if ((size_t)(end - part) == len && _wcsnicmp(part, component, len) == 0) return true;
        part = *end ? end + 1 : end;
    }
    return false;
}

static bool same_path(const wchar_t *first, const wchar_t *second) {
    if (!first || !second) return false;
    if (wcsncmp(first, L"\\\\?\\", 4) == 0) first += 4;
    if (wcsncmp(second, L"\\\\?\\", 4) == 0) second += 4;
    while (*first && *second && ((separator(*first) && separator(*second)) || towlower(*first) == towlower(*second))) {
        first++;
        second++;
    }
    return *first == *second;
}

static bool desktop_bundle(const wchar_t *path) {
    if (named_path(path, L"WindowsApps") || named_path(path, L"AnthropicClaude")) return true;
    wchar_t *parent = parent_path(path);
    wchar_t *bundle = parent ? join_path(parent, L"resources\\app.asar") : NULL;
    const bool exists = bundle && regular_file(bundle);
    free(bundle);
    free(parent);
    return exists;
}

static bool cage_resource(const wchar_t *path, const wchar_t *name) {
    const wchar_t *end = name;
    while (end > path && separator(end[-1])) end--;
    const wchar_t *parent = end;
    while (parent > path && !separator(parent[-1])) parent--;
    const size_t length = (size_t)(end - parent);
    return length == wcslen(L"resources") && _wcsnicmp(parent, L"resources", length) == 0;
}

static bool matches_binary(enum platform_index index, const wchar_t *path, bool explicit,
                           const candidate *results) {
    if (!safe_absolute_path(path) || !regular_file(path)) return false;
    const platform_definition *def = &platforms[index];
    const wchar_t *name = file_name(path);
    if (index == CLAUDE_CAGE || index == CLAUDE_CAGE_CODE) {
        return _wcsicmp(name, L"Cage.exe") == 0 && cage_resource(path, name) == (index == CLAUDE_CAGE_CODE);
    }
    const wchar_t *suffix = wcsrchr(name, L'.');
    if (index == ZCODE_CLI) return _wcsicmp(name, L"zcode.cjs") == 0;
    if (def->desktop && explicit) return suffix && _wcsicmp(suffix, L".exe") == 0;
    bool matched = false;
    for (size_t i = 0; i < sizeof def->names / sizeof def->names[0] && def->names[i]; i++) {
        if (_wcsicmp(def->names[i], name) == 0) {
            matched = true;
            break;
        }
    }
    if (!matched) return false;

    if (index == WORKBUDDY_CODE) {
        if (named_path(path, L"app.asar.unpacked")) return false;
        if (_wcsicmp(name, L"codebuddy") == 0) {
            const size_t length = (size_t)(name - path);
            return length >= 5 && separator(path[length - 1]) && separator(path[length - 5])
                && _wcsnicmp(path + length - 4, L"bin", 3) == 0;
        }
    }
    if (!executable_path(path)) return false;
    if (index == CLAUDE_CODE || index == CODEX) {
        const enum platform_index other = index == CODEX ? CODEX_DESKTOP : CLAUDE_DESKTOP;
        if (same_path(path, results[other].entry)) return false;
        /* Codex's MSIX resource executable is distinct from the Electron launcher. */
        if (!(index == CODEX && named_path(path, L"resources")) && desktop_bundle(path)) return false;
    }
    return true;
}

static wchar_t *under(enum platform_index index, const wchar_t *root, const wchar_t *relative,
                      const candidate *results) {
    if (!safe_absolute_path(root)) return NULL;
    wchar_t *path = join_path(root, relative);
    if (path && matches_binary(index, path, false, results)) return path;
    free(path);
    return NULL;
}

static wchar_t *in_environment(enum platform_index index, const wchar_t *variable,
                               const wchar_t *const *names, size_t count, const candidate *results) {
    bool defined;
    wchar_t *root = wide_env(variable, &defined);
    wchar_t *path = NULL;
    for (size_t i = 0; root && i < count && names[i] && !path; i++) {
        path = under(index, root, names[i], results);
    }
    free(root);
    return path;
}

static wchar_t *on_path(enum platform_index index, const candidate *results) {
    const platform_definition *def = &platforms[index];
    if (!def->path_lookup) return NULL;
    bool defined;
    wchar_t *list = wide_env(L"PATH", &defined);
    wchar_t *found = NULL;
    for (wchar_t *dir = list; dir && !found;) {
        wchar_t *next = wcschr(dir, L';');
        if (next) *next++ = L'\0';
        const size_t length = wcslen(dir);
        if (length >= 2 && dir[0] == L'"' && dir[length - 1] == L'"') {
            dir[length - 1] = L'\0';
            dir++;
        }
        for (size_t i = 0; i < sizeof def->names / sizeof def->names[0] && def->names[i] && !found; i++) {
            found = under(index, dir, def->names[i], results);
        }
        dir = next;
    }
    free(list);
    return found;
}

static wchar_t *registered_value(HKEY key, const wchar_t *name) {
    DWORD bytes = 0;
    const DWORD flags = RRF_RT_REG_SZ | RRF_RT_REG_EXPAND_SZ;
    if (RegGetValueW(key, NULL, name, flags, NULL, NULL, &bytes) != ERROR_SUCCESS
        || bytes < sizeof(wchar_t) || bytes > 65536 || bytes % sizeof(wchar_t) != 0) return NULL;
    wchar_t *buffer = calloc((size_t)bytes + sizeof(wchar_t), 1);
    if (!buffer) return NULL;
    if (RegGetValueW(key, NULL, name, flags, NULL, buffer, &bytes) != ERROR_SUCCESS) {
        free(buffer);
        return NULL;
    }
    return buffer;
}

static struct {
    HKEY root;
    REGSAM view;
} registry_roots[] = {
    {HKEY_CURRENT_USER, 0}, {HKEY_LOCAL_MACHINE, KEY_WOW64_64KEY}, {HKEY_LOCAL_MACHINE, KEY_WOW64_32KEY},
};

static wchar_t *app_path(enum platform_index index, const candidate *results) {
    const platform_definition *def = &platforms[index];
    for (size_t r = 0; r < sizeof registry_roots / sizeof registry_roots[0]; r++) {
        for (size_t i = 0; i < sizeof def->names / sizeof def->names[0] && def->names[i]; i++) {
            wchar_t key_path[256];
            const int length = swprintf(key_path, sizeof key_path / sizeof key_path[0],
                L"Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\%ls", def->names[i]);
            HKEY key;
            if (length < 0 || RegOpenKeyExW(registry_roots[r].root, key_path, 0,
                KEY_QUERY_VALUE | registry_roots[r].view, &key) != ERROR_SUCCESS) continue;
            wchar_t *path = registered_value(key, NULL);
            RegCloseKey(key);
            if (path && matches_binary(index, path, false, results)) {
                if ((index != CLAUDE_DESKTOP || desktop_bundle(path))
                    && (index != CODEX_DESKTOP || desktop_bundle(path))) return path;
            }
            free(path);
        }
    }
    return NULL;
}

static bool display_matches(const platform_definition *def, const wchar_t *display) {
    for (size_t i = 0; i < sizeof def->display / sizeof def->display[0] && def->display[i]; i++) {
        if (_wcsicmp(def->display[i], display) == 0) return true;
    }
    return false;
}

static void installed_apps(candidate *results) {
    bool unresolved = false;
    for (int i = 0; i < PLATFORM_COUNT; i++) {
        if (!results[i].source && platforms[i].display[0]) unresolved = true;
    }
    if (!unresolved) return;

    const wchar_t *uninstall = L"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall";
    for (size_t r = 0; r < sizeof registry_roots / sizeof registry_roots[0]; r++) {
        HKEY keys;
        if (RegOpenKeyExW(registry_roots[r].root, uninstall, 0,
            KEY_ENUMERATE_SUB_KEYS | registry_roots[r].view, &keys) != ERROR_SUCCESS) continue;
        for (DWORD index = 0; index < 16384; index++) {
            wchar_t name[256];
            DWORD length = sizeof name / sizeof name[0];
            const LSTATUS status = RegEnumKeyExW(keys, index, name, &length, NULL, NULL, NULL, NULL);
            if (status == ERROR_MORE_DATA) continue;
            if (status != ERROR_SUCCESS) break;
            HKEY key;
            if (RegOpenKeyExW(keys, name, 0, KEY_QUERY_VALUE, &key) != ERROR_SUCCESS) continue;
            wchar_t *display = registered_value(key, L"DisplayName");
            for (int i = 0; display && i < PLATFORM_COUNT; i++) {
                const platform_definition *def = &platforms[i];
                if (results[i].source || !display_matches(def, display)) continue;
                wchar_t *root = registered_value(key, L"InstallLocation");
                for (size_t n = 0; root && n < sizeof def->names / sizeof def->names[0] && def->names[n]; n++) {
                    wchar_t *path = under((enum platform_index)i, root, def->names[n], results);
                    if (path) {
                        accept(&results[i], path, "installed_app");
                        break;
                    }
                }
                free(root);
            }
            free(display);
            RegCloseKey(key);
        }
        RegCloseKey(keys);
    }
}

typedef LONG (WINAPI *package_family_query)(PCWSTR, UINT32 *, PWSTR *, UINT32 *, WCHAR *);
typedef LONG (WINAPI *package_path_query)(PCWSTR, UINT32 *, PWSTR);

static bool packaged(enum platform_index index, const wchar_t *family, const wchar_t *relative,
                     candidate *results) {
    HMODULE kernel = GetModuleHandleW(L"kernel32.dll");
    if (!kernel) return false;
    FARPROC family_proc = GetProcAddress(kernel, "GetPackagesByPackageFamily");
    FARPROC path_proc = GetProcAddress(kernel, "GetPackagePathByFullName");
    if (!family_proc || !path_proc) return false;
    package_family_query get_family;
    package_path_query get_path;
    static_assert(sizeof get_family == sizeof family_proc && sizeof get_path == sizeof path_proc);
    memcpy(&get_family, &family_proc, sizeof get_family);
    memcpy(&get_path, &path_proc, sizeof get_path);

    UINT32 count = 0, size = 0;
    if (get_family(family, &count, NULL, &size, NULL) != ERROR_INSUFFICIENT_BUFFER
        || !count || count > 64 || !size || size > 65536) return false;
    PWSTR names[64];
    wchar_t *buffer = calloc(size, sizeof *buffer);
    if (!buffer) return false;
    bool installed = get_family(family, &count, names, &size, buffer) == ERROR_SUCCESS && count > 0;
    for (UINT32 i = 0; installed && i < count && !results[index].source; i++) {
        UINT32 length = 0;
        if (get_path(names[i], &length, NULL) != ERROR_INSUFFICIENT_BUFFER || !length || length > 32767) continue;
        wchar_t *root = calloc(length, sizeof *root);
        if (root && get_path(names[i], &length, root) == ERROR_SUCCESS) {
            wchar_t *path = under(index, root, relative, results);
            if (path) accept(&results[index], path, "installed_app");
        }
        free(root);
    }
    free(buffer);
    return installed;
}

static void desktop_package(enum platform_index index, candidate *results) {
    bool registered = false;
    if (index == CODEX_DESKTOP) {
        registered = packaged(index, L"OpenAI.Codex_2p2nqsd0c76g0", L"app\\Codex.exe", results);
    } else if (index == CLAUDE_DESKTOP) {
        registered = packaged(index, L"Claude_pzs8sxrjxfjjc", L"app\\Claude.exe", results);
        if (!results[index].source) {
            const bool alternate = packaged(index, L"AnthropicPBC.Claude_fnn82j28hfe8t", L"app\\Claude.exe", results);
            registered = registered || alternate;
        }
    }
    if (registered && !results[index].source) accept(&results[index], NULL, "installed_app");
}

static void override_candidate(enum platform_index index, candidate *results) {
    bool defined;
    wchar_t *path = wide_env(platforms[index].environment, &defined);
    if (!defined && index == CODEX) path = wide_env(L"HJPOST_CODEX", &defined);
    if (!defined) return;
    if (path && matches_binary(index, path, true, results)) {
        accept(&results[index], path, "override");
        return;
    }
    free(path);
    results[index].source = "invalid_override";
}

static wchar_t *cage_companion(enum platform_index index, const candidate *results) {
    if (index == CLAUDE_CAGE_CODE) {
        if (!results[CLAUDE_CAGE].entry) return NULL;
        wchar_t *root = parent_path(results[CLAUDE_CAGE].entry);
        wchar_t *path = under(index, root, L"resources\\cage.exe", results);
        free(root);
        return path;
    }

    wchar_t *cli = on_path(CLAUDE_CAGE_CODE, results);
    if (!cli) return NULL;
    wchar_t *resources = parent_path(cli);
    free(cli);
    if (!resources) return NULL;
    size_t length = wcslen(resources);
    while (length && separator(resources[length - 1])) resources[--length] = L'\0';
    wchar_t *root = parent_path(resources);
    free(resources);
    wchar_t *path = under(index, root, L"Cage.exe", results);
    free(root);
    return path;
}

static wchar_t *desktop_workbuddy(const candidate *results) {
    const HRESULT initialized = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    if (FAILED(initialized) && initialized != RPC_E_CHANGED_MODE) return NULL;
    PWSTR desktop = NULL;
    const HRESULT found = SHGetKnownFolderPath(&FOLDERID_Desktop, KF_FLAG_DONT_VERIFY, NULL, &desktop);
    wchar_t *path = SUCCEEDED(found) ? under(WORKBUDDY, desktop, L"WorkBuddy\\WorkBuddy.exe", results) : NULL;
    CoTaskMemFree(desktop);
    if (SUCCEEDED(initialized)) CoUninitialize();
    return path;
}

static void automatic(enum platform_index index, candidate *results) {
    if (results[index].source || index == GROK_DESKTOP) return;
    candidate *result = &results[index];
    const platform_definition *def = &platforms[index];
    wchar_t *path = on_path(index, results);
    if (path) {
        accept(result, path, "path");
        return;
    }

    const wchar_t *local_cli[] = {L".local\\bin\\claude.exe"};
    if (index == CLAUDE_CODE) path = in_environment(index, L"USERPROFILE", local_cli, 1, results);
    if (!path) path = in_environment(index, L"LOCALAPPDATA", def->user_apps,
        sizeof def->user_apps / sizeof def->user_apps[0], results);
    const wchar_t *machine_roots[] = {L"ProgramW6432", L"ProgramFiles", L"ProgramFiles(x86)"};
    for (size_t i = 0; i < sizeof machine_roots / sizeof machine_roots[0] && !path; i++) {
        path = in_environment(index, machine_roots[i], def->machine_apps,
            sizeof def->machine_apps / sizeof def->machine_apps[0], results);
    }
    if (!path && index == WORKBUDDY) path = desktop_workbuddy(results);
    if (path) {
        accept(result, path, "well_known");
        return;
    }
    if (index == CLAUDE_CAGE || index == CLAUDE_CAGE_CODE) {
        path = cage_companion(index, results);
        if (path) {
            accept(result, path, "companion");
            return;
        }
        if (index == CLAUDE_CAGE_CODE) return;
    }
    if (index == ZCODE_CLI) {
        if (results[ZCODE].entry) {
            wchar_t *root = parent_path(results[ZCODE].entry);
            path = under(index, root, L"resources\\glm\\zcode.cjs", results);
            free(root);
            if (path) accept(result, path, "companion");
        }
        return;
    }
    if (index == DSH && results[DSH_DESKTOP].entry) {
        wchar_t *root = parent_path(results[DSH_DESKTOP].entry);
        path = under(index, root, L"resources\\runtime\\cli\\bin\\dsh.cmd", results);
        free(root);
        if (path) {
            accept(result, path, "companion");
            return;
        }
    }
    if (index == CODEX) {
        packaged(index, L"OpenAI.Codex_2p2nqsd0c76g0", L"app\\resources\\codex.exe", results);
        if (result->source) return;
    }
    desktop_package(index, results);
    if (result->source) return;
    path = app_path(index, results);
    if (path) accept(result, path, "app_paths");
}

static bool zcode_provider_layout(const wchar_t *entry) {
    wchar_t *root = parent_path(entry);
    wchar_t *metadata = root ? join_path(root, L"provider\\zcode-builtin.json") : NULL;
    const bool present = metadata && regular_file(metadata);
    free(metadata);
    free(root);
    return present;
}

static int list_platforms(lua_State *L) {
    luaL_argcheck(L, lua_gettop(L) == 0, 1, "platforms takes no arguments");
    candidate results[PLATFORM_COUNT] = {0};
    /* Resolve desktop evidence before considering a shared executable name on PATH. */
    for (int i = 0; i < PLATFORM_COUNT; i++) {
        if (platforms[i].desktop) {
            override_candidate((enum platform_index)i, results);
            automatic((enum platform_index)i, results);
        }
    }
    installed_apps(results);
    for (int i = 0; i < PLATFORM_COUNT; i++) {
        if (!platforms[i].desktop) {
            override_candidate((enum platform_index)i, results);
            automatic((enum platform_index)i, results);
        }
    }
    lua_createtable(L, PLATFORM_COUNT, 0);
    for (int i = 0; i < PLATFORM_COUNT; i++) {
        const platform_definition *def = &platforms[i];
        candidate *result = &results[i];
        char *entry = result->entry ? utf8_text(result->entry) : NULL;
        lua_createtable(L, 0, 6);
        lua_pushstring(L, def->id);
        lua_setfield(L, -2, "platform");
        lua_pushstring(L, def->desktop ? "desktop" : "cli");
        lua_setfield(L, -2, "kind");
        lua_pushboolean(L, result->found && (!result->entry || entry));
        lua_setfield(L, -2, "found");
        lua_pushstring(L, result->entry && !entry ? "not_found" : (result->source ? result->source : "not_found"));
        lua_setfield(L, -2, "source");
        if (entry) {
            lua_pushstring(L, entry);
            lua_setfield(L, -2, "entry");
            if (i == ZCODE_CLI && !zcode_provider_layout(result->entry)) {
                lua_pushliteral(L, "zcode_provider_layout_unverified");
                lua_setfield(L, -2, "warning");
            }
        }
        free(entry);
        free(result->entry);
        lua_rawseti(L, -2, i + 1);
    }
    return 1;
}

#else

static const platform_definition platforms[PLATFORM_COUNT] = {
    {"codex", false}, {"codex-desktop", true}, {"antigravity", false}, {"antigravity-desktop", true},
    {"dsh", false}, {"dsh-desktop", true}, {"workbuddy-code", false}, {"workbuddy", true},
    {"claude-code", false}, {"claude-desktop", true}, {"zcode", true}, {"grok-build", false},
    {"grok-desktop", true}, {"claude-cage", true}, {"claude-cage-code", false}, {"zcode-cli", false},
};

static int list_platforms(lua_State *L) {
    luaL_argcheck(L, lua_gettop(L) == 0, 1, "platforms takes no arguments");
    lua_createtable(L, PLATFORM_COUNT, 0);
    for (int i = 0; i < PLATFORM_COUNT; i++) {
        lua_createtable(L, 0, 4);
        lua_pushstring(L, platforms[i].id);
        lua_setfield(L, -2, "platform");
        lua_pushstring(L, platforms[i].desktop ? "desktop" : "cli");
        lua_setfield(L, -2, "kind");
        lua_pushboolean(L, 0);
        lua_setfield(L, -2, "found");
        lua_pushliteral(L, "not_found");
        lua_setfield(L, -2, "source");
        lua_rawseti(L, -2, i + 1);
    }
    return 1;
}

#endif

void hj_register_platforms(lua_State *L) {
    lua_pushcfunction(L, list_platforms);
    lua_setfield(L, -2, "platforms");
}
