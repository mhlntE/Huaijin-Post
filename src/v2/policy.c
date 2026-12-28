#ifndef _WIN32
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#endif

#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <lua.h>
#include <lauxlib.h>
#include <lualib.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>
#else
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#endif

enum {
    POLICY_SOURCE_BYTES = 64 * 1024,
    POLICY_MEMORY_BYTES = 512 * 1024,
    POLICY_HOOK_INTERVAL = 1000,
    POLICY_HOOK_LIMIT = 100,
    POLICY_TIME_MS = 250
};

struct policy_run {
    const char *source;
    size_t source_length;
    const char *kind;
    lua_Integer age_ms;
    lua_Integer attempts;
    size_t memory_used;
    uint64_t start_ms;
    unsigned hook_calls;
    bool memory_failed;
    bool timed_out;
    const char *error;
    const char *decision;
};

static int policy_failure(lua_State *L, const char *code)
{
    lua_pushnil(L);
    lua_pushstring(L, code);
    return 2;
}

#ifdef _WIN32
static wchar_t *policy_path(const char *dir)
{
    static const wchar_t suffix[] = L"\\lua\\policy.lua";
    const wchar_t *prefix = L"";
    if ((dir[0] == '\\' || dir[0] == '/') && (dir[1] == '\\' || dir[1] == '/')) {
        if (dir[2] != '?' || (dir[3] != '\\' && dir[3] != '/')) {
            prefix = L"\\\\?\\UNC\\";
            dir += 2;
        }
    } else if (dir[0] && dir[1] == ':' && (dir[2] == '\\' || dir[2] == '/')) {
        prefix = L"\\\\?\\";
    }

    int length = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, dir, -1, NULL, 0);
    if (length <= 0) return NULL;
    size_t prefix_length = wcslen(prefix);
    size_t capacity = prefix_length + (size_t)length + wcslen(suffix);
    if (capacity > 32767) return NULL;
    wchar_t *path = malloc(capacity * sizeof(*path));
    if (!path) return NULL;
    wmemcpy(path, prefix, prefix_length);
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, dir, -1,
                             path + prefix_length, length)) {
        free(path);
        return NULL;
    }
    size_t end = prefix_length + (size_t)length - 1;
    for (size_t i = prefix_length; i < end; ++i) {
        if (path[i] == L'/') path[i] = L'\\';
    }
    if (end && path[end - 1] == L'\\') --end;
    wcscpy(path + end, suffix);
    return path;
}

static const char *read_source(const char *dir, char *buffer, size_t *length)
{
    wchar_t *path = policy_path(dir);
    if (!path) return "policy_unavailable";
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                              NULL, OPEN_EXISTING,
                              FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN, NULL);
    free(path);
    if (file == INVALID_HANDLE_VALUE) return "policy_unavailable";

    BY_HANDLE_FILE_INFORMATION info;
    const char *error = NULL;
    if (GetFileType(file) != FILE_TYPE_DISK || !GetFileInformationByHandle(file, &info) ||
        (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT))) {
        error = "policy_unavailable";
    }
    while (!error && *length <= POLICY_SOURCE_BYTES) {
        DWORD count = 0;
        DWORD remaining = (DWORD)(POLICY_SOURCE_BYTES + 1 - *length);
        if (!ReadFile(file, buffer + *length, remaining, &count, NULL)) {
            error = "policy_unavailable";
            break;
        }
        if (!count) break;
        *length += count;
    }
    CloseHandle(file);
    if (*length > POLICY_SOURCE_BYTES) return "policy_load_failed";
    return error;
}
#else
static const char *read_source(const char *dir, char *buffer, size_t *length)
{
    int install = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (install < 0) return "policy_unavailable";
    int scripts = openat(install, "lua", O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    close(install);
    if (scripts < 0) return "policy_unavailable";
    int file = openat(scripts, "policy.lua", O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    close(scripts);
    if (file < 0) return "policy_unavailable";

    struct stat info;
    const char *error = NULL;
    if (fstat(file, &info) != 0 || !S_ISREG(info.st_mode)) error = "policy_unavailable";
    while (!error && *length <= POLICY_SOURCE_BYTES) {
        ssize_t count = read(file, buffer + *length, POLICY_SOURCE_BYTES + 1 - *length);
        if (count < 0) {
            if (errno == EINTR) continue;
            error = "policy_unavailable";
            break;
        }
        if (!count) break;
        *length += (size_t)count;
    }
    close(file);
    if (*length > POLICY_SOURCE_BYTES) return "policy_load_failed";
    return error;
}
#endif

static uint64_t monotonic_ms(void)
{
#ifdef _WIN32
    return GetTickCount64();
#else
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return UINT64_MAX;
    return (uint64_t)now.tv_sec * 1000 + (uint64_t)now.tv_nsec / 1000000;
#endif
}

static bool time_expired(const struct policy_run *run)
{
    uint64_t now = monotonic_ms();
    return now == UINT64_MAX || now - run->start_ms >= POLICY_TIME_MS;
}

static void *policy_alloc(void *userdata, void *ptr, size_t old_size, size_t new_size)
{
    struct policy_run *run = userdata;
    /* Lua supplies a type tag in old_size for a fresh allocation. */
    size_t remaining = run->memory_used - (ptr ? old_size : 0);
    if (!new_size) {
        free(ptr);
        run->memory_used = remaining;
        return NULL;
    }
    if (new_size > POLICY_MEMORY_BYTES - remaining) {
        run->memory_failed = true;
        return NULL;
    }
    void *next = realloc(ptr, new_size);
    if (next) {
        run->memory_used = remaining + new_size;
    } else {
        run->memory_failed = true;
    }
    return next;
}

static struct policy_run *get_run(lua_State *L)
{
    void *userdata = NULL;
    (void)lua_getallocf(L, &userdata);
    return userdata;
}

static void policy_hook(lua_State *L, lua_Debug *event)
{
    (void)event;
    struct policy_run *run = get_run(L);
    if (++run->hook_calls >= POLICY_HOOK_LIMIT || time_expired(run)) {
        run->timed_out = true;
        lua_pushliteral(L, "policy_timeout");
        lua_error(L);
    }
}

static void open_policy_libraries(lua_State *L)
{
    static const char *const allowed[] = {
        "assert", "error", "ipairs", "next", "pairs", "rawequal", "rawget",
        "rawlen", "select", "tonumber", "type"
    };

    /* Only the new globals table is reachable when the script is loaded. */
    luaopen_base(L);
    lua_createtable(L, 0, (int)(sizeof(allowed) / sizeof(*allowed)) + 1);
    for (size_t i = 0; i < sizeof(allowed) / sizeof(*allowed); ++i) {
        lua_getfield(L, -2, allowed[i]);
        lua_setfield(L, -2, allowed[i]);
    }
    luaopen_math(L);
    lua_pushnil(L);
    lua_setfield(L, -2, "random");
    lua_pushnil(L);
    lua_setfield(L, -2, "randomseed");
    lua_setfield(L, -2, "math");
    lua_rawseti(L, LUA_REGISTRYINDEX, LUA_RIDX_GLOBALS);
    lua_pop(L, 1);
}

static int run_policy(lua_State *L)
{
    struct policy_run *run = get_run(L);
    open_policy_libraries(L);
    lua_sethook(L, policy_hook, LUA_MASKCOUNT, POLICY_HOOK_INTERVAL);

    int status = luaL_loadbufferx(L, run->source, run->source_length, "@policy.lua", "t");
    if (status != LUA_OK) {
        run->error = status == LUA_ERRMEM ? "policy_memory_limit" : "policy_load_failed";
        return 0;
    }

    lua_call(L, 0, LUA_MULTRET);
    if (lua_gettop(L) != 1 || !lua_isfunction(L, 1)) {
        run->error = "policy_invalid_result";
        return 0;
    }

    lua_pushstring(L, run->kind);
    lua_pushinteger(L, run->age_ms);
    lua_pushinteger(L, run->attempts);
    lua_call(L, 3, LUA_MULTRET);
    if (lua_gettop(L) == 1 && lua_type(L, 1) == LUA_TSTRING) {
        size_t length;
        const char *decision = lua_tolstring(L, 1, &length);
        if (length == 6 && memcmp(decision, "notify", 6) == 0) run->decision = "notify";
        if (length == 4 && memcmp(decision, "hold", 4) == 0) run->decision = "hold";
    }
    if (!run->decision) run->error = "policy_invalid_result";
    return 0;
}

static const char *evaluate(struct policy_run *run)
{
    run->start_ms = monotonic_ms();
    if (run->start_ms == UINT64_MAX) return "policy_timeout";
    lua_State *sandbox = lua_newstate(policy_alloc, run, luaL_makeseed(NULL));
    if (!sandbox) return "policy_memory_limit";
    lua_pushcfunction(sandbox, run_policy);
    int status = lua_pcall(sandbox, 0, 0, 0);
    lua_close(sandbox);

    if (run->timed_out || time_expired(run)) return "policy_timeout";
    if (run->memory_failed || status == LUA_ERRMEM) return "policy_memory_limit";
    if (status != LUA_OK) return "policy_runtime_error";
    return run->error;
}

static int policy(lua_State *L)
{
    struct policy_run run = {0};
    const char *error = NULL;
    size_t kind_length = 0;
    if (lua_gettop(L) != 3 || lua_type(L, 1) != LUA_TSTRING ||
        !lua_isinteger(L, 2) || !lua_isinteger(L, 3)) {
        error = "policy_invalid_arguments";
    } else {
        run.kind = lua_tolstring(L, 1, &kind_length);
        run.age_ms = lua_tointeger(L, 2);
        run.attempts = lua_tointeger(L, 3);
        bool mail = kind_length == 4 && memcmp(run.kind, "mail", 4) == 0;
        bool binding = kind_length == 7 && memcmp(run.kind, "binding", 7) == 0;
        if ((!mail && !binding) || run.age_ms < 0 || run.attempts < 0) {
            error = "policy_invalid_arguments";
        }
    }
    if (error) return policy_failure(L, error);

    const char *dir = lua_tostring(L, lua_upvalueindex(1));
    if (!dir || !*dir) return policy_failure(L, "policy_unavailable");

    char *source = malloc(POLICY_SOURCE_BYTES + 1);
    if (!source) return policy_failure(L, "policy_memory_limit");
    run.source = source;
    error = read_source(dir, source, &run.source_length);
    if (!error) error = evaluate(&run);
    free(source);

    if (error) return policy_failure(L, error);
    lua_pushstring(L, run.decision);
    return 1;
}

void hj_register_policy(lua_State *L)
{
    lua_getfield(L, -1, "exe_dir");
    lua_pushcclosure(L, policy, 1);
    lua_setfield(L, -2, "policy");
}
