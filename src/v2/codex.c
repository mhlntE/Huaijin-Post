#include <lua.h>
#include <lauxlib.h>

static int codex_error(lua_State *L, const char *code) {
    lua_pushstring(L, code);
    return lua_error(L);
}

#ifdef _WIN32

#include "codex_win.h"
#include <cJSON.h>
#include <stdio.h>

#define RPC_MAX_FRAME (2 * 1024 * 1024)
#define RPC_MAX_PARAMETERS (64 * 1024)

static const char *plain_string(lua_State *L, int index) {
    size_t length = 0;
    if (lua_type(L, index) != LUA_TSTRING) return NULL;
    const char *value = lua_tolstring(L, index, &length);
    return !memchr(value, '\0', length) ? value : NULL;
}

static bool lower_hex(char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
}

static bool canonical_uuid(const char *id) {
    if (!id || strlen(id) != 36) return false;
    for (size_t i = 0; i < 36; i++) {
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (id[i] != '-') return false;
        } else if (!lower_hex(id[i])) return false;
    }
    return true;
}

static bool envelope_token(const char *text) {
    if (!text || (strncmp(text, "HJPOST/1 BIND ", 14) != 0 &&
                  strncmp(text, "HJPOST/1 MAIL ", 14) != 0) || strlen(text) != 46)
        return false;
    for (size_t i = 14; i < 46; i++)
        if (!lower_hex(text[i])) return false;
    return true;
}

static wchar_t *locate_path(void) {
    bool defined;
    wchar_t *search = wide_env(L"PATH", &defined);
    if (!search) return NULL;
    wchar_t *directory = search;
    wchar_t *candidate = NULL;
    while (directory) {
        wchar_t *rest = wcschr(directory, L';');
        if (rest) *rest++ = L'\0';
        size_t length = wcslen(directory);
        if (length >= 2 && directory[0] == L'"' && directory[length - 1] == L'"') {
            directory[length - 1] = L'\0';
            directory++;
        }
        if (absolute_path(directory)) {
            const wchar_t *names[] = {L"codex.exe", L"codex.cmd"};
            for (size_t i = 0; i < sizeof names / sizeof names[0]; i++) {
                candidate = join_path(directory, names[i]);
                if (candidate && executable_path(candidate)) goto found;
                free(candidate);
                candidate = NULL;
            }
        }
        directory = rest;
    }
found:
    free(search);
    return candidate;
}

static bool json_matches(const cJSON *obj, const char *key, const char *expected) {
    const char *value = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(obj, key));
    return value && strcmp(value, expected) == 0;
}

static const wchar_t appx_command[] =
    L"$ErrorActionPreference = 'Stop';"
    L"[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false);"
    L"Import-Module (Join-Path $PSHome 'Modules\\Appx\\Appx.psd1');"
    L"$packages = @(Appx\\Get-AppxPackage -Name 'OpenAI.Codex' -PackageTypeFilter Main | "
    L"ForEach-Object { [pscustomobject]@{ "
    L"name=$_.Name; family=$_.PackageFamilyName; signature=[string]$_.SignatureKind;"
    L"status=[string]$_.Status; development=$_.IsDevelopmentMode;"
    L"partial=$_.IsPartiallyStaged; location=$_.InstallLocation } });"
    L"ConvertTo-Json -InputObject $packages -Compress";

static wchar_t *locate_appx(const char **error) {
    wchar_t *shell = system_file(L"WindowsPowerShell\\v1.0\\powershell.exe");
    const wchar_t *args[] = {L"-NoLogo", L"-NoProfile", L"-NonInteractive", L"-Command",
                             appx_command, NULL};
    char output[8192];
    wchar_t *cli = NULL;
    *error = "codex_appx_unavailable";
    if (!shell) return NULL;
    bool read = host_collect(shell, args, output, sizeof output, NULL);
    free(shell);
    if (!read) return NULL;
    cJSON *items = cJSON_ParseWithOpts(output, NULL, true);
    if (!cJSON_IsArray(items)) goto done;
    int count = cJSON_GetArraySize(items);
    *error = count == 0 ? "codex_not_found" : "codex_appx_ambiguous";
    if (count != 1) goto done;
    *error = "codex_appx_untrusted";
    const cJSON *item = cJSON_GetArrayItem(items, 0);
    if (!cJSON_IsObject(item) || !json_matches(item, "name", "OpenAI.Codex") ||
        !json_matches(item, "family", "OpenAI.Codex_2p2nqsd0c76g0") ||
        !json_matches(item, "signature", "Store") || !json_matches(item, "status", "Ok") ||
        !cJSON_IsFalse(cJSON_GetObjectItemCaseSensitive(item, "development")) ||
        !cJSON_IsFalse(cJSON_GetObjectItemCaseSensitive(item, "partial"))) goto done;
    wchar_t *location = wide_text(cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(item, "location")));
    if (absolute_path(location)) {
        cli = join_path(location, L"app\\resources\\codex.exe");
        if (cli && !executable_path(cli)) {
            *error = "codex_not_executable";
            free(cli);
            cli = NULL;
        }
    }
    free(location);
done:
    cJSON_Delete(items);
    return cli;
}

static int lua_locate(lua_State *L) {
    wchar_t *candidate = NULL;
    const char *error = "codex_path_not_absolute";
    bool defined = !lua_isnoneornil(L, 1);
    if (defined) candidate = wide_text(plain_string(L, 1));
    else candidate = wide_env(L"HJPOST_CODEX", &defined);
    if (defined) {
        if (!absolute_path(candidate) || !executable_path(candidate)) {
            if (absolute_path(candidate)) error = "codex_not_executable";
            free(candidate);
            return codex_error(L, error);
        }
    } else {
        candidate = locate_path();
        if (!candidate) candidate = locate_appx(&error);
        if (!candidate) return codex_error(L, error);
    }
    char *path = utf8_text(candidate);
    free(candidate);
    if (!path) return codex_error(L, "codex_path_encoding");
    lua_pushstring(L, path);
    free(path);
    return 1;
}

static void drop_line_ending(char *text) {
    size_t length = strlen(text);
    if (length && text[length - 1] == '\n') {
        text[--length] = '\0';
        if (length && text[length - 1] == '\r') text[length - 1] = '\0';
    }
}

static int lua_queue(lua_State *L) {
    const char *id = plain_string(L, 2), *text = plain_string(L, 3);
    if (!canonical_uuid(id) || !envelope_token(text)) {
        lua_pushliteral(L, "unavailable");
        return 1;
    }
    wchar_t *program = wide_text(plain_string(L, 1)), *target = wide_text(id), *message = wide_text(text);
    bool launched = false, received = false;
    char receipt[256];
    if (program && target && message && executable_path(program)) {
        const wchar_t *args[] = {L"queue", L"--thread", target, L"--message", message, NULL};
        received = host_collect(program, args, receipt, sizeof receipt, &launched);
    }
    free(program);
    free(target);
    free(message);
    if (received) {
        const char prefix[] = "Queued message ";
        const char middle[] = " for thread ";
        const size_t message_at = sizeof prefix - 1;
        const size_t target_at = message_at + 36 + sizeof middle - 1;
        drop_line_ending(receipt);
        if (strlen(receipt) == target_at + 37 && memcmp(receipt, prefix, message_at) == 0 &&
            memcmp(receipt + message_at + 36, middle, sizeof middle - 1) == 0 &&
            memcmp(receipt + target_at, id, 36) == 0 && receipt[target_at + 36] == '.') {
            receipt[message_at + 36] = '\0';
            if (canonical_uuid(receipt + message_at)) {
                lua_pushliteral(L, "accepted");
                lua_pushlstring(L, receipt + message_at, 36);
                return 2;
            }
        }
    }
    lua_pushstring(L, launched ? "unknown" : "unavailable");
    return 1;
}

static void raw_field(lua_State *L, int table, const char *name) {
    lua_pushstring(L, name);
    lua_rawget(L, table);
}

static bool rpc_allowed(lua_State *L, const char *method) {
    if (!method || !lua_istable(L, 3)) return false;
    if (strcmp(method, "thread/list") == 0) return true;
    bool read = strcmp(method, "thread/read") == 0;
    bool items = strcmp(method, "thread/items/list") == 0;
    if (!read && !items && strcmp(method, "thread/turns/list") != 0) return false;
    raw_field(L, 3, "threadId");
    bool allowed = canonical_uuid(plain_string(L, -1));
    lua_pop(L, 1);
    if (!allowed) return false;
    if (read) {
        raw_field(L, 3, "includeTurns");
        allowed = lua_isboolean(L, -1) && !lua_toboolean(L, -1);
        lua_pop(L, 1);
    } else if (items) {
        raw_field(L, 3, "turnId");
        const char *turn_id = plain_string(L, -1);
        allowed = turn_id && *turn_id && strlen(turn_id) <= 128;
        lua_pop(L, 1);
    }
    return allowed;
}

static const char version_check_key;

static bool semver_number(const char **text, unsigned *number) {
    const char *p = *text;
    if (*p < '0' || *p > '9') return false;
    *number = 0;
    while (*p >= '0' && *p <= '9') {
        if (*number > 99999) return false;
        *number = *number * 10 + (unsigned)(*p++ - '0');
    }
    *text = p;
    return true;
}

static bool supports_rpc(lua_State *L, const wchar_t *program) {
    lua_rawgetp(L, LUA_REGISTRYINDEX, &version_check_key);
    bool verified = lua_rawequal(L, 1, -1);
    lua_pop(L, 1);
    if (verified) return true;
    const wchar_t *args[] = {L"--version", NULL};
    char output[256];
    if (!host_collect(program, args, output, sizeof output, NULL)) return false;
    drop_line_ending(output);
    const char prefix[] = "codex-cli ";
    const char *version = output + sizeof prefix - 1;
    unsigned major, minor, patch;
    if (strncmp(output, prefix, sizeof prefix - 1) != 0 ||
        !semver_number(&version, &major) || *version++ != '.' ||
        !semver_number(&version, &minor) || *version++ != '.' ||
        !semver_number(&version, &patch)) return false;
    if (major == 0 && (minor < 178 || (minor == 178 && patch == 0 && *version == '-'))) return false;
    if (*version) {
        if ((*version != '-' && *version != '+') || !*++version) return false;
        for (; *version; version++)
            if (!strchr("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-+", *version))
                return false;
    }
    lua_pushvalue(L, 1);
    lua_rawsetp(L, LUA_REGISTRYINDEX, &version_check_key);
    return true;
}

static const char *io_error(host_io state) {
    return state == HOST_TIMEOUT ? "codex_rpc_timeout" : "codex_rpc_invalid_reply";
}

static cJSON *read_reply(host_child *child, host_buffer *buffer, char *frame, int request_id,
                         ULONGLONG deadline, const char **error) {
    for (size_t i = 0; i < 256; i++) {
        size_t length = 0;
        host_io state = host_line(child, buffer, frame, RPC_MAX_FRAME, &length, deadline);
        if (state != HOST_OK) {
            *error = io_error(state);
            return NULL;
        }
        *error = "codex_rpc_invalid_reply";
        if (memchr(frame, '\0', length)) return NULL;
        cJSON *reply = cJSON_ParseWithLengthOpts(frame, length + 1, NULL, true);
        if (!cJSON_IsObject(reply)) {
            cJSON_Delete(reply);
            return NULL;
        }
        const cJSON *id = cJSON_GetObjectItemCaseSensitive(reply, "id");
        const cJSON *method = cJSON_GetObjectItemCaseSensitive(reply, "method");
        if (cJSON_IsString(method) && !id) {
            cJSON_Delete(reply);
            continue;
        }
        cJSON *result = NULL;
        if (cJSON_IsNumber(id) && id->valuedouble == request_id && !method) {
            if (cJSON_GetObjectItemCaseSensitive(reply, "error")) *error = "codex_rpc_failed";
            else if (cJSON_IsObject(cJSON_GetObjectItemCaseSensitive(reply, "result")))
                result = cJSON_DetachItemFromObjectCaseSensitive(reply, "result");
        }
        cJSON_Delete(reply);
        return result;
    }
    *error = "codex_rpc_invalid_reply";
    return NULL;
}

static char *rpc_exchange(const wchar_t *program, const char *request, const char **error) {
    const wchar_t *arguments[] = {L"app-server", L"--stdio", NULL};
    host_child child = {0};
    char *frame = malloc(RPC_MAX_FRAME), *output = NULL;
    *error = "codex_rpc_unavailable";
    if (!frame) return NULL;
    if (!host_start(&child, program, arguments)) goto done;
    ULONGLONG deadline = GetTickCount64() + 7000;
    host_buffer buffer = {0};
    const char initialize[] =
        "{\"id\":0,\"method\":\"initialize\",\"params\":{\"clientInfo\":{\"name\":\"huaijin-post\","
        "\"version\":\"2.0\"},\"capabilities\":{\"experimentalApi\":true,\"explicitGatewayOauth\":true}}}\n";
    const char initialized[] = "{\"method\":\"initialized\"}\n";
    host_io state = host_write(&child, initialize, sizeof initialize - 1, deadline);
    if (state != HOST_OK) {
        *error = io_error(state);
        goto done;
    }
    cJSON *hello = read_reply(&child, &buffer, frame, 0, deadline, error);
    if (!hello) goto done;
    cJSON_Delete(hello);
    state = host_write(&child, initialized, sizeof initialized - 1, deadline);
    if (state == HOST_OK) state = host_write(&child, request, strlen(request), deadline);
    if (state != HOST_OK) {
        *error = io_error(state);
        goto done;
    }
    cJSON *reply = read_reply(&child, &buffer, frame, 1, deadline, error);
    if (reply) {
        output = cJSON_PrintUnformatted(reply);
        cJSON_Delete(reply);
    }
done:
    free(frame);
    host_close(&child);
    return output;
}

static void push_codec(lua_State *L, const char *name) {
    lua_getglobal(L, "hj");
    lua_getfield(L, -1, name);
    lua_remove(L, -2);
}

static int lua_rpc(lua_State *L) {
    const char *method = plain_string(L, 2);
    if (!rpc_allowed(L, method)) return codex_error(L, "codex_rpc_not_allowed");
    push_codec(L, "json");
    lua_pushvalue(L, 3);
    if (lua_pcall(L, 1, 1, 0) != LUA_OK) return codex_error(L, "codex_rpc_invalid_parameters");
    const char *params = plain_string(L, -1);
    if (!params || strlen(params) > RPC_MAX_PARAMETERS || params[0] != '{')
        return codex_error(L, "codex_rpc_invalid_parameters");
    wchar_t *program = wide_text(plain_string(L, 1));
    if (!program || !executable_path(program)) {
        free(program);
        return codex_error(L, "codex_rpc_unavailable");
    }
    if (!supports_rpc(L, program)) {
        free(program);
        return codex_error(L, "codex_rpc_unsupported_version");
    }
    size_t size = strlen(method) + strlen(params) + 48;
    char *request = malloc(size);
    if (!request) {
        free(program);
        return codex_error(L, "codex_rpc_unavailable");
    }
    snprintf(request, size, "{\"id\":1,\"method\":\"%s\",\"params\":%s}\n", method, params);
    const char *error;
    char *response = rpc_exchange(program, request, &error);
    free(request);
    free(program);
    if (!response) return codex_error(L, error);
    push_codec(L, "decode");
    lua_pushstring(L, response);
    cJSON_free(response);
    if (lua_pcall(L, 1, 1, 0) != LUA_OK || !lua_istable(L, -1))
        return codex_error(L, "codex_rpc_invalid_reply");
    return 1;
}

#else

static int lua_locate(lua_State *L) { return codex_error(L, "codex_host_unsupported"); }
static int lua_rpc(lua_State *L) { return codex_error(L, "codex_host_unsupported"); }

static int lua_queue(lua_State *L) {
    lua_pushliteral(L, "unavailable");
    return 1;
}

#endif

void hj_register_codex(lua_State *L) {
    const luaL_Reg functions[] = {
        {"locate", lua_locate}, {"rpc", lua_rpc}, {"queue", lua_queue}, {NULL, NULL},
    };
    luaL_setfuncs(L, functions, 0);
}