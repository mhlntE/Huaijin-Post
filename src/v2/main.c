#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif

#include "runtime.h"

#include <lauxlib.h>
#include <lualib.h>
#include <sqlite3.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bcrypt.h>
#include <shellapi.h>
#include <sddl.h>
#include <fcntl.h>
#include <io.h>
#else
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#endif

enum { PATH_BYTES = 32768, LUA_FILE_LIMIT = 1024 * 1024, SLEEP_LIMIT = 86400000 };

typedef struct {
    hj_runtime *runtime;
    int count;
    char **values;
    int command_index;
    const char *command;
    const char *seat_file;
} launch;

typedef enum { DIR_PRESENT, DIR_MISSING, DIR_INVALID } directory_status;

void hj_register_codex(lua_State *L);
void hj_register_policy(lua_State *L);
void hj_register_session(lua_State *L);

static char module_cache;
static char loading_module;

#ifdef _WIN32
static volatile LONG stop_requested;

static BOOL WINAPI signal_stop(DWORD signal)
{
    if (signal == CTRL_C_EVENT || signal == CTRL_BREAK_EVENT) {
        InterlockedExchange(&stop_requested, 1);
        return TRUE;
    }
    return FALSE;
}

bool hj_is_stopping(void)
{
    return InterlockedCompareExchange(&stop_requested, 0, 0) != 0;
}

wchar_t *hj_widen(const char *source)
{
    const int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, source, -1, NULL, 0);
    if (count == 0) {
        return NULL;
    }
    wchar_t *output = malloc((size_t)count * sizeof(*output));
    if (output == NULL || MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, source, -1, output, count) == 0) {
        free(output);
        return NULL;
    }
    return output;
}

static char *narrow(const wchar_t *source)
{
    const int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, source, -1, NULL, 0, NULL, NULL);
    if (count == 0) {
        return NULL;
    }
    char *output = malloc((size_t)count);
    if (output == NULL || WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, source, -1, output, count, NULL, NULL) == 0) {
        free(output);
        return NULL;
    }
    return output;
}

static char *environment(const char *key)
{
    wchar_t *wide_key = hj_widen(key);
    if (wide_key == NULL) {
        return NULL;
    }
    SetLastError(ERROR_SUCCESS);
    const DWORD length = GetEnvironmentVariableW(wide_key, NULL, 0);
    if (length == 0) {
        const DWORD status = GetLastError();
        free(wide_key);
        char *empty = status == ERROR_SUCCESS ? malloc(1) : NULL;
        if (empty != NULL) {
            empty[0] = '\0';
        }
        return empty;
    }
    wchar_t *value = malloc((size_t)length * sizeof(*value));
    if (value == NULL) {
        free(wide_key);
        return NULL;
    }
    const DWORD written = GetEnvironmentVariableW(wide_key, value, length);
    char *result = written > 0 && written < length ? narrow(value) : NULL;
    free(wide_key);
    free(value);
    return result;
}

static char *executable_path(void)
{
    wchar_t *path = malloc(PATH_BYTES * sizeof(*path));
    if (path == NULL) {
        return NULL;
    }
    const DWORD length = GetModuleFileNameW(NULL, path, PATH_BYTES);
    char *result = length > 0 && length < PATH_BYTES ? narrow(path) : NULL;
    free(path);
    return result;
}

static bool is_separator(char byte)
{
    return byte == '\\' || byte == '/';
}

static char *normalize_home(const char *source)
{
    const size_t length = strlen(source);
    const bool drive = length >= 3 &&
                       ((source[0] >= 'A' && source[0] <= 'Z') || (source[0] >= 'a' && source[0] <= 'z')) &&
                       source[1] == ':' && is_separator(source[2]);
    const bool unc = length > 4 && is_separator(source[0]) && is_separator(source[1]) &&
                     source[2] != '?' && source[2] != '.' && !is_separator(source[2]);
    if (!drive && !unc) {
        return NULL;
    }
    wchar_t *input = hj_widen(source);
    wchar_t *output = malloc(PATH_BYTES * sizeof(*output));
    if (input == NULL || output == NULL) {
        free(input);
        free(output);
        return NULL;
    }
    const DWORD count = GetFullPathNameW(input, PATH_BYTES, output, NULL);
    char *normalized = count > 0 && count < PATH_BYTES ? narrow(output) : NULL;
    free(input);
    free(output);
    return normalized;
}

static directory_status inspect_directory(const char *path, bool real_directory_only)
{
    wchar_t *wide = hj_widen(path);
    if (wide == NULL) {
        return DIR_INVALID;
    }
    const DWORD attributes = GetFileAttributesW(wide);
    const DWORD error = GetLastError();
    free(wide);
    if (attributes == INVALID_FILE_ATTRIBUTES) {
        return error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND ? DIR_MISSING : DIR_INVALID;
    }
    if ((attributes & FILE_ATTRIBUTE_DIRECTORY) == 0 ||
        (real_directory_only && (attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0)) {
        return DIR_INVALID;
    }
    return DIR_PRESENT;
}

static bool create_directory(const char *path)
{
    wchar_t *wide = hj_widen(path);
    if (wide == NULL) {
        return false;
    }
    const bool created = CreateDirectoryW(wide, NULL) != 0;
    free(wide);
    return created || inspect_directory(path, false) == DIR_PRESENT;
}

FILE *hj_fopen_read(const char *path)
{
    wchar_t *wide = hj_widen(path);
    if (wide == NULL) {
        return NULL;
    }
    HANDLE file = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                              NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    free(wide);
    if (file == INVALID_HANDLE_VALUE) {
        return NULL;
    }
    BY_HANDLE_FILE_INFORMATION info;
    if (!GetFileInformationByHandle(file, &info) ||
        (info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY)) != 0) {
        CloseHandle(file);
        return NULL;
    }
    const int descriptor = _open_osfhandle((intptr_t)file, _O_RDONLY | _O_BINARY);
    if (descriptor < 0) {
        CloseHandle(file);
        return NULL;
    }
    FILE *stream = _fdopen(descriptor, "rb");
    if (stream == NULL) {
        _close(descriptor);
    }
    return stream;
}

static const char *take_lock(hj_runtime *runtime, const char *path)
{
    if (runtime->lock_handle != NULL) {
        return NULL;
    }
    wchar_t *wide = hj_widen(path);
    if (wide == NULL) {
        return "lock_error";
    }
    HANDLE file = CreateFileW(wide, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                              NULL, OPEN_ALWAYS, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    free(wide);
    if (file == INVALID_HANDLE_VALUE) {
        return "lock_error";
    }
    BY_HANDLE_FILE_INFORMATION info;
    if (!GetFileInformationByHandle(file, &info) || (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) {
        CloseHandle(file);
        return "lock_error";
    }
    OVERLAPPED range = {0};
    if (!LockFileEx(file, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &range)) {
        const DWORD status = GetLastError();
        CloseHandle(file);
        return status == ERROR_LOCK_VIOLATION ? "already_running" : "lock_error";
    }
    runtime->lock_handle = file;
    return NULL;
}

static void release_lock(const hj_runtime *runtime)
{
    if (runtime->lock_handle != NULL) {
        CloseHandle(runtime->lock_handle);
    }
}

static bool random_bytes(unsigned char *bytes, size_t count)
{
    return BCryptGenRandom(NULL, bytes, (ULONG)count, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0;
}
#else
static volatile sig_atomic_t stop_requested;

static void signal_stop(int signal)
{
    (void)signal;
    stop_requested = 1;
}

bool hj_is_stopping(void)
{
    return stop_requested != 0;
}

static char *environment(const char *key)
{
    const char *value = getenv(key);
    return value == NULL ? NULL : strdup(value);
}

static bool is_separator(char byte)
{
    return byte == '/';
}

static char *executable_path(void)
{
    char *path = malloc(PATH_BYTES);
    if (path == NULL) {
        return NULL;
    }
#ifdef __APPLE__
    uint32_t count = PATH_BYTES;
    if (_NSGetExecutablePath(path, &count) != 0) {
#else
    const ssize_t count = readlink("/proc/self/exe", path, PATH_BYTES - 1);
    if (count <= 0 || count == PATH_BYTES - 1) {
#endif
        free(path);
        return NULL;
    }
#ifndef __APPLE__
    path[count] = '\0';
#endif
    return path;
}

static char *normalize_home(const char *source)
{
    return source[0] == '/' ? strdup(source) : NULL;
}

static directory_status inspect_directory(const char *path, bool real_directory_only)
{
    struct stat info;
    const int result = real_directory_only ? lstat(path, &info) : stat(path, &info);
    if (result != 0) {
        return errno == ENOENT ? DIR_MISSING : DIR_INVALID;
    }
    return S_ISDIR(info.st_mode) ? DIR_PRESENT : DIR_INVALID;
}

static bool create_directory(const char *path)
{
    return mkdir(path, 0700) == 0 || inspect_directory(path, false) == DIR_PRESENT;
}

FILE *hj_fopen_read(const char *path)
{
    const int descriptor = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (descriptor < 0) {
        return NULL;
    }
    struct stat info;
    if (fstat(descriptor, &info) != 0 || !S_ISREG(info.st_mode)) {
        close(descriptor);
        return NULL;
    }
    FILE *stream = fdopen(descriptor, "rb");
    if (stream == NULL) {
        close(descriptor);
    }
    return stream;
}

static const char *take_lock(hj_runtime *runtime, const char *path)
{
    if (runtime->lock_fd >= 0) {
        return NULL;
    }
    const int file = open(path, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0600);
    if (file < 0) {
        return "lock_error";
    }
    struct stat info;
    if (fstat(file, &info) != 0 || !S_ISREG(info.st_mode)) {
        close(file);
        return "lock_error";
    }
    struct flock lease = {.l_type = F_WRLCK, .l_whence = SEEK_SET, .l_start = 0, .l_len = 1};
    if (fcntl(file, F_SETLK, &lease) != 0) {
        const int result = errno;
        close(file);
        return result == EACCES || result == EAGAIN ? "already_running" : "lock_error";
    }
    runtime->lock_fd = file;
    return NULL;
}

static void release_lock(const hj_runtime *runtime)
{
    if (runtime->lock_fd >= 0) {
        close(runtime->lock_fd);
    }
}

static bool random_bytes(unsigned char *bytes, size_t count)
{
    const int source = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (source < 0) {
        return false;
    }
    size_t obtained = 0;
    while (obtained < count) {
        const ssize_t result = read(source, bytes + obtained, count - obtained);
        if (result > 0) {
            obtained += (size_t)result;
        } else if (result == 0 || errno != EINTR) {
            break;
        }
    }
    close(source);
    return obtained == count;
}
#endif

char *hj_join_path(const char *dir, const char *name)
{
    const size_t first = strlen(dir);
    const size_t second = strlen(name);
    const bool separator = first != 0 && !is_separator(dir[first - 1]);
    if (first + 2 >= PATH_BYTES || second >= PATH_BYTES - first - 2) {
        return NULL;
    }
    char *path = malloc(first + (size_t)separator + second + 1);
    if (path != NULL) {
        memcpy(path, dir, first);
        if (separator) {
            path[first] = '/';
        }
        memcpy(path + first + (size_t)separator, name, second + 1);
    }
    return path;
}

bool hj_path_missing(const char *path)
{
#ifdef _WIN32
    wchar_t *wide = hj_widen(path);
    if (wide == NULL) {
        return false;
    }
    const DWORD attributes = GetFileAttributesW(wide);
    const DWORD error = GetLastError();
    free(wide);
    return attributes == INVALID_FILE_ATTRIBUTES && (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND);
#else
    struct stat info;
    return lstat(path, &info) != 0 && errno == ENOENT;
#endif
}

int hj_error(lua_State *L, const char *code)
{
    lua_pushstring(L, code);
    return lua_error(L);
}

static int report_error(FILE *stream, const char *code)
{
    fprintf(stream, "{\"ok\":false,\"error\":\"%s\"}\n", code);
    return EXIT_FAILURE;
}

static const char *safe_error(lua_State *L)
{
    if (lua_type(L, -1) != LUA_TSTRING) {
        return "lua_runtime";
    }
    size_t length;
    const char *code = lua_tolstring(L, -1, &length);
    if (length == 0 || length > 63 || code[0] < 'a' || code[0] > 'z') {
        return "lua_runtime";
    }
    for (size_t index = 1; index < length; index++) {
        const char byte = code[index];
        if ((byte < 'a' || byte > 'z') && (byte < '0' || byte > '9') && byte != '_') {
            return "lua_runtime";
        }
    }
    return code;
}

static hj_runtime *lua_runtime(lua_State *L)
{
    return lua_touserdata(L, lua_upvalueindex(1));
}

static int lua_now(lua_State *L)
{
    struct timespec now;
    if (timespec_get(&now, TIME_UTC) != TIME_UTC) {
        return hj_error(L, "clock_unavailable");
    }
    lua_pushinteger(L, (lua_Integer)now.tv_sec * 1000 + now.tv_nsec / 1000000);
    return 1;
}

static int lua_mcp_mode(lua_State *L)
{
    hj_runtime *runtime = lua_runtime(L);
    if (!runtime->mcp_requested) {
        return hj_error(L, "mcp_mode_denied");
    }
    runtime->mcp_mode = true;
    return 0;
}

static int lua_sleep(lua_State *L)
{
    int integer;
    const lua_Integer requested = lua_tointegerx(L, 1, &integer);
    if (!integer || requested < 0 || requested > SLEEP_LIMIT) {
        return hj_error(L, "invalid_sleep");
    }
    lua_Integer remaining = requested;
    while (remaining > 0 && !hj_is_stopping()) {
        const long slice = remaining > 100 ? 100 : (long)remaining;
#ifdef _WIN32
        Sleep((DWORD)slice);
#else
        struct timespec duration = {.tv_sec = 0, .tv_nsec = slice * 1000000L};
        while (nanosleep(&duration, &duration) != 0 && errno == EINTR && !hj_is_stopping()) {}
#endif
        remaining -= slice;
    }
    return 0;
}

static int lua_stopping(lua_State *L)
{
    lua_pushboolean(L, hj_is_stopping());
    return 1;
}

static int lua_lock(lua_State *L)
{
    hj_runtime *runtime = lua_runtime(L);
    if (runtime->db == NULL) {
        return hj_error(L, "database_unavailable");
    }
    char *path = hj_join_path(runtime->home, "service.lock");
    if (path == NULL) {
        return hj_error(L, "no_memory");
    }
    const char *error = take_lock(runtime, path);
    free(path);
    return error == NULL ? 0 : hj_error(L, error);
}

static int lua_random(lua_State *L)
{
    static const char alphabet[] = "0123456789abcdef";
    unsigned char random[16];
    char hex[32];
    if (!random_bytes(random, sizeof(random))) {
        return hj_error(L, "random_unavailable");
    }
    for (size_t index = 0; index < sizeof(random); index++) {
        hex[index * 2] = alphabet[random[index] >> 4];
        hex[index * 2 + 1] = alphabet[random[index] & 15];
    }
    lua_pushlstring(L, hex, sizeof(hex));
    return 1;
}

static int load_source(lua_State *L, hj_runtime *runtime, const char *name, const char *error)
{
    char *dir = hj_join_path(runtime->exe_dir, "lua");
    if (dir == NULL) {
        return hj_error(L, "no_memory");
    }
    if (inspect_directory(dir, true) != DIR_PRESENT) {
        free(dir);
        return hj_error(L, error);
    }
    char *path = hj_join_path(dir, name);
    free(dir);
    if (path == NULL) {
        return hj_error(L, "no_memory");
    }
    FILE *file = hj_fopen_read(path);
    free(path);
    if (file == NULL) {
        return hj_error(L, error);
    }
    const int seek_result = fseek(file, 0, SEEK_END);
    const long length = seek_result == 0 ? ftell(file) : -1;
    if (length < 0 || length > LUA_FILE_LIMIT || fseek(file, 0, SEEK_SET) != 0) {
        fclose(file);
        return hj_error(L, "lua_source_error");
    }
    char *source = malloc((size_t)length + 1);
    if (source == NULL) {
        fclose(file);
        return hj_error(L, "no_memory");
    }
    const size_t obtained = fread(source, 1, (size_t)length, file);
    const int next = fgetc(file);
    const bool read_ok = obtained == (size_t)length && next == EOF && !ferror(file);
    fclose(file);
    if (!read_ok) {
        free(source);
        return hj_error(L, "lua_source_error");
    }
    const size_t bom = obtained >= 3 && memcmp(source, "\xef\xbb\xbf", 3) == 0 ? 3u : 0u;
    const int result = luaL_loadbufferx(L, source + bom, obtained - bom, name, "t");
    free(source);
    return result == LUA_OK ? 0 : hj_error(L, "lua_compile");
}

static const char *permitted_module(const char *name, size_t length)
{
    static const struct { const char *name; const char *file; } modules[] = {
        {"common", "common.lua"}, {"service", "service.lua"}, {"registry", "registry.lua"},
        {"mail", "mail.lua"}, {"codex", "codex.lua"}, {"cli", "cli.lua"}, {"hosts", "hosts.lua"},
        {"bridge", "bridge.lua"}, {"provider", "provider.lua"}, {"station", "station.lua"}, {"mcp", "mcp.lua"},
        {"gui", "gui.lua"}, {"gui_app", "gui_app.lua"}, {"gui_status", "gui_status.lua"},
        {"cage_gui", "cage_gui.lua"},
    };
    for (size_t index = 0; index < sizeof(modules) / sizeof(modules[0]); index++) {
        if (length == strlen(modules[index].name) && memcmp(name, modules[index].name, length) == 0) {
            return modules[index].file;
        }
    }
    return NULL;
}

static int safe_require(lua_State *L)
{
    if (lua_type(L, 1) != LUA_TSTRING) {
        return hj_error(L, "lua_module_denied");
    }
    size_t length;
    const char *name = lua_tolstring(L, 1, &length);
    const char *file = permitted_module(name, length);
    if (file == NULL) {
        return hj_error(L, "lua_module_denied");
    }
    lua_rawgetp(L, LUA_REGISTRYINDEX, &module_cache);
    const int cache = lua_gettop(L);
    lua_getfield(L, cache, name);
    if (!lua_isnil(L, -1)) {
        if (lua_touserdata(L, -1) == &loading_module) {
            return hj_error(L, "lua_module_cycle");
        }
        return 1;
    }
    lua_pop(L, 1);
    load_source(L, lua_runtime(L), file, "lua_module_missing");
    lua_pushlightuserdata(L, &loading_module);
    lua_setfield(L, cache, name);
    if (lua_pcall(L, 0, 1, 0) != LUA_OK) {
        lua_pushnil(L);
        lua_setfield(L, cache, name);
        return lua_error(L);
    }
    if (lua_isnil(L, -1)) {
        lua_pop(L, 1);
        lua_pushboolean(L, 1);
    }
    lua_pushvalue(L, -1);
    lua_setfield(L, cache, name);
    return 1;
}

static void open_safe_libraries(lua_State *L, hj_runtime *runtime)
{
    static const luaL_Reg libs[] = {
        {"_G", luaopen_base}, {LUA_MATHLIBNAME, luaopen_math}, {LUA_STRLIBNAME, luaopen_string},
        {LUA_TABLIBNAME, luaopen_table}, {LUA_UTF8LIBNAME, luaopen_utf8}, {NULL, NULL}
    };
    static const char *const disabled[] = {"dofile", "loadfile", "load", "print", "warn", "collectgarbage"};
    for (const luaL_Reg *lib = libs; lib->name != NULL; lib++) {
        luaL_requiref(L, lib->name, lib->func, 1);
        lua_pop(L, 1);
    }
    for (size_t index = 0; index < sizeof(disabled) / sizeof(disabled[0]); index++) {
        lua_pushnil(L);
        lua_setglobal(L, disabled[index]);
    }
    lua_newtable(L);
    lua_rawsetp(L, LUA_REGISTRYINDEX, &module_cache);
    lua_pushlightuserdata(L, runtime);
    lua_pushcclosure(L, safe_require, 1);
    lua_setglobal(L, "require");
}

/* A seat is an opaque local capability. Lua may create just the operator's
 * explicitly named new file. Neither the token nor the path goes into JSON. */
static char *seat_path(const char *path)
{
    if (!path || !*path || strlen(path) >= PATH_BYTES) return NULL;
#ifdef _WIN32
    if (is_separator(path[0]) || strchr(path + 1, ':') != path + 1 || strchr(path + 2, ':')) return NULL;
#endif
    return normalize_home(path);
}

enum { SEAT_BYTES = 36 + 1 + 32 + 1 };

#ifndef _WIN32
/* On shared mounts which do not implement POSIX modes, a launcher may
 * instead pass a private anonymous descriptor. Never touch stdio, devices,
 * named files or a pre-existing payload through this interface. */
static int seat_descriptor(const char *name)
{
    if (strncmp(name, "fd:", 3) || name[3] < '1' || name[3] > '9') return -1;
    int fd = 0;
    for (const char *s = name + 3; *s; ++s) {
        if (*s < '0' || *s > '9' || fd > (INT_MAX - (*s - '0')) / 10) return -1;
        fd = fd * 10 + (*s - '0');
    }
    return fd > 2 ? fd : -1;
}

static bool private_seat(int fd, bool anonymous, off_t expected)
{
    struct stat info;
    return fstat(fd, &info) == 0 && S_ISREG(info.st_mode) && info.st_uid == geteuid() &&
           (info.st_mode & 077) == 0 && info.st_nlink == (anonymous ? 0u : 1u) &&
           info.st_size == expected;
}
#endif

static const char *create_seat_file(const char *path, const char *bytes)
{
    const char *failure = "cli_seat_create_failed";
#ifdef _WIN32
    wchar_t *wide = hj_widen(path);
    PSECURITY_DESCRIPTOR descriptor = NULL;
    if (wide == NULL || !ConvertStringSecurityDescriptorToSecurityDescriptorW(
            L"D:P(A;;FA;;;OW)", SDDL_REVISION_1, &descriptor, NULL)) {
        free(wide);
        return failure;
    }
    SECURITY_ATTRIBUTES access = {sizeof(access), descriptor, FALSE};
    HANDLE file = CreateFileW(wide, GENERIC_WRITE, 0, &access, CREATE_NEW,
                              FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    LocalFree(descriptor);
    free(wide);
    if (file == INVALID_HANDLE_VALUE) return failure;
    DWORD written = 0;
    bool ok = GetFileType(file) == FILE_TYPE_DISK &&
              WriteFile(file, bytes, SEAT_BYTES, &written, NULL) && written == SEAT_BYTES &&
              FlushFileBuffers(file);
    return CloseHandle(file) && ok ? NULL : failure;
#else
    int fd = seat_descriptor(path);
    bool anonymous = fd >= 0;
    if (!anonymous) fd = open(path, O_CREAT | O_WRONLY | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) return failure;
    if (!private_seat(fd, anonymous, 0)) {
        if (!anonymous) close(fd);
        return "cli_seat_permissions";
    }
    size_t used = 0;
    while (used < SEAT_BYTES) {
        ssize_t n = pwrite(fd, bytes + used, SEAT_BYTES - used, (off_t)used);
        if (n == -1 && errno == EINTR) continue;
        if (n <= 0) break;
        used += (size_t)n;
    }
    bool ok = used == SEAT_BYTES && fsync(fd) == 0;
    if (!anonymous && close(fd)) ok = false;
    return ok ? NULL : failure;
#endif
}

static int lua_write_seat(lua_State *L)
{
    size_t size = 0;
    const char *bytes = luaL_checklstring(L, 1, &size);
    const char *target = lua_tostring(L, lua_upvalueindex(1));
    char *path = seat_path(target);
#ifndef _WIN32
    if (!path && seat_descriptor(target) >= 0) path = strdup(target);
#endif
    const char *error = path && size == SEAT_BYTES && bytes[36] == '\n' && bytes[69] == '\n'
                        ? create_seat_file(path, bytes) : "cli_seat_create_failed";
    free(path);
    if (error) return hj_error(L, error);
    return 0;
}

static void register_seat(lua_State *L, const launch *args)
{
    if (args->command_index == 1 && args->count == 7 &&
        (strcmp(args->command, "pair-cli") == 0 || strcmp(args->command, "gui") == 0)) {
        lua_pushstring(L, args->values[6]);
        lua_pushcclosure(L, lua_write_seat, 1);
        lua_setfield(L, -2, "write_seat");
    }
    if (!args->seat_file) return;
#ifndef _WIN32
    int fd = seat_descriptor(args->seat_file);
    if (fd >= 0) {
        char value[SEAT_BYTES];
        if (!private_seat(fd, true, SEAT_BYTES) || pread(fd, value, sizeof(value), 0) != SEAT_BYTES)
            hj_error(L, "cli_seat_unavailable");
        lua_pushlstring(L, value, sizeof(value));
        lua_setfield(L, -2, "seat");
        return;
    }
#endif
    char *path = seat_path(args->seat_file);
    FILE *file = path ? hj_fopen_read(path) : NULL;
    free(path);
    if (!file) hj_error(L, "cli_seat_unavailable");
    char bytes[SEAT_BYTES + 1];
#ifndef _WIN32
    if (!private_seat(fileno(file), false, SEAT_BYTES)) {
        fclose(file);
        hj_error(L, "cli_seat_unavailable");
    }
#endif
    bool ok = fread(bytes, 1, sizeof(bytes), file) == SEAT_BYTES && feof(file) && !ferror(file);
    if (fclose(file) != 0 || !ok) hj_error(L, "cli_seat_unavailable");
    lua_pushlstring(L, bytes, SEAT_BYTES);
    lua_setfield(L, -2, "seat");
}

static void register_hj(lua_State *L, const launch *args)
{
    hj_runtime *runtime = args->runtime;
    static const luaL_Reg functions[] = {
        {"now", lua_now}, {"sleep", lua_sleep}, {"stopping", lua_stopping}, {"random", lua_random}, {NULL, NULL}
    };
    luaL_newlib(L, functions);
    register_seat(L, args);
    lua_pushstring(L, runtime->home);
    lua_setfield(L, -2, "home");
    lua_pushstring(L, runtime->home_source);
    lua_setfield(L, -2, "home_source");
    lua_pushstring(L, runtime->exe_dir);
    lua_setfield(L, -2, "exe_dir");
    lua_pushstring(L, runtime->thread_id);
    lua_setfield(L, -2, "thread_id");
    lua_pushinteger(L, HJPOST_SCHEMA_VERSION);
    lua_setfield(L, -2, "schema_version");
    lua_pushboolean(L, runtime->db != NULL);
    lua_setfield(L, -2, "database_open");
    lua_pushlightuserdata(L, runtime);
    lua_pushcclosure(L, lua_lock, 1);
    lua_setfield(L, -2, "lock");
    lua_pushlightuserdata(L, runtime);
    lua_pushcclosure(L, lua_mcp_mode, 1);
    lua_setfield(L, -2, "mcp_mode");
    hj_register_store(L, runtime);
    hj_register_json(L);
    hj_register_codex(L);
    hj_register_policy(L);
    hj_register_session(L);
    hj_register_adapter(L, runtime);
    hj_register_platforms(L);
#ifdef _WIN32
    hj_register_cage(L);
#endif
    hj_guard_store_io(L, runtime);
    lua_setglobal(L, "hj");
}

static int run_lua(lua_State *L)
{
    const launch *args = lua_touserdata(L, lua_upvalueindex(1));
    hj_runtime *runtime = args->runtime;
    open_safe_libraries(L, runtime);
    register_hj(L, args);
    load_source(L, runtime, "main.lua", "lua_missing");
    lua_call(L, 0, 1);
    if (!lua_isfunction(L, -1)) {
        return hj_error(L, "lua_entry_required");
    }
    lua_createtable(L, args->count, 0);
    for (int index = 0; index < args->count; index++) {
        lua_pushstring(L, index == args->command_index ? args->command : args->values[index]);
        lua_rawseti(L, -2, (lua_Integer)index + 1);
    }
    lua_call(L, 1, LUA_MULTRET);
    if (runtime->mcp_requested) {
        if (!runtime->mcp_mode) {
            return hj_error(L, "mcp_mode_required");
        }
    } else if (lua_gettop(L) != 1 || !lua_istable(L, 1)) {
        return hj_error(L, "lua_result_required");
    }
    if (runtime->db != NULL && !sqlite3_get_autocommit(runtime->db)) {
        return hj_error(L, "transaction_open");
    }
    const char *database_error = hj_store_check_complete(runtime);
    if (database_error != NULL) {
        return hj_error(L, database_error);
    }
    if (runtime->mcp_mode) {
        return 0;
    }
    lua_pushliteral(L, "ok");
    lua_pushboolean(L, 1);
    lua_rawset(L, 1);
    return hj_encode_json(L);
}

static char *directory_of_executable(void)
{
    char *path = executable_path();
    if (path == NULL) {
        return NULL;
    }
    char *end = path + strlen(path);
    while (end > path && !is_separator(end[-1])) {
        end--;
    }
    if (end == path) {
        free(path);
        return NULL;
    }
#ifdef _WIN32
    if (end - path == 3 && path[1] == ':') {
        *end = '\0';
    } else
#endif
    if (end == path + 1) {
        *end = '\0';
    } else {
        end[-1] = '\0';
    }
    return path;
}

static const char *configure_home(hj_runtime *runtime, const char *explicit_home, const char *command)
{
    char *fallback = NULL;
    runtime->home_source = "explicit";
    if (explicit_home == NULL) {
        fallback = environment("HJPOST_HOME");
        runtime->home_source = "environment";
        if (fallback == NULL) {
            fallback = hj_join_path(runtime->exe_dir, "data");
            runtime->home_source = "default";
        }
        explicit_home = fallback;
    }
    runtime->home = explicit_home == NULL ? NULL : normalize_home(explicit_home);
    free(fallback);
    if (runtime->home == NULL) {
        return "invalid_home";
    }
    const directory_status status = inspect_directory(runtime->home, false);
    if (status == DIR_INVALID) {
        return "invalid_home";
    }
    if (strcmp(command, "help") == 0 || strcmp(command, "version") == 0) {
        return NULL;
    }
    const bool initializing = strcmp(command, "init") == 0;
    const bool inspecting = strcmp(command, "platforms") == 0 || strcmp(command, "gui-status") == 0;
    runtime->db_mode = initializing ? HJ_DB_INIT : inspecting ? HJ_DB_INSPECT :
                       strcmp(command, "upgrade") == 0 ? HJ_DB_UPGRADE : HJ_DB_OPEN;
    if (status == DIR_MISSING) {
        if (inspecting) {
            return NULL;
        }
        if (!initializing || !create_directory(runtime->home)) {
            return initializing ? "invalid_home" : "database_unavailable";
        }
    }
    return hj_store_open(runtime);
}

static int execute(int argc, char **argv)
{
    int first = 1;
    const char *home = NULL;
    if (argc > 1 && strcmp(argv[1], "--home") == 0) {
        if (argc < 4) {
            return report_error(stdout, "usage");
        }
        home = argv[2];
        first = 3;
    }
    char *help_args[] = {"help"};
    char **values = argc > first ? argv + first : help_args;
    const int count = argc > first ? argc - first : 1;
    const int command_index = strcmp(values[0], "--operator") == 0 ? 1 : 0;
    if (command_index >= count) {
        return report_error(stdout, "usage");
    }
    const char *command = values[command_index];
    if (strcmp(command, "--help") == 0) {
        command = "help";
    } else if (strcmp(command, "--version") == 0) {
        command = "version";
    }
    const bool stdio_command = strcmp(command, "mcp") == 0 || strcmp(command, "gui") == 0 ||
                               strcmp(command, "gui-app") == 0;
    if (command_index == 0 && (stdio_command || strcmp(command, "upgrade") == 0 ||
                               strcmp(command, "platforms") == 0 || strcmp(command, "gui-status") == 0 ||
                               strcmp(command, "gui-cage") == 0)) {
        return report_error(stdout, "operator_required");
    }
    FILE *error_stream = stdio_command ? stderr : stdout;
    hj_runtime runtime = {
        .exe_dir = directory_of_executable(), .thread_id = environment("CODEX_THREAD_ID"),
        .mcp_requested = stdio_command,
#ifndef _WIN32
        .lock_fd = -1,
#endif
    };
    char *seat_file = environment("HJPOST_SEAT_FILE");
    const bool conflicting_seat = seat_file != NULL && (runtime.thread_id != NULL || command_index != 0 ||
                                  strcmp(command, "init") == 0);
    const char *startup = conflicting_seat ? "cli_seat_conflict" :
                          runtime.exe_dir == NULL ? "executable_path_unavailable" :
                          configure_home(&runtime, home, command);
    int status;
    if (startup != NULL) {
        status = report_error(error_stream, startup);
    } else {
        lua_State *L = luaL_newstate();
        if (L == NULL) {
            status = report_error(error_stream, "no_memory");
        } else {
            const launch args = {
                .runtime = &runtime, .count = count, .values = values,
                .command_index = command_index, .command = command, .seat_file = seat_file
            };
            lua_pushlightuserdata(L, (void *)&args);
            lua_pushcclosure(L, run_lua, 1);
            if (lua_pcall(L, 0, 1, 0) != LUA_OK) {
                status = report_error(error_stream, safe_error(L));
            } else if (runtime.mcp_mode) {
                status = EXIT_SUCCESS;
            } else {
                size_t length;
                const char *output = lua_tolstring(L, -1, &length);
                status = fwrite(output, 1, length, stdout) == length && putchar('\n') != EOF &&
                         fflush(stdout) != EOF ? EXIT_SUCCESS : EXIT_FAILURE;
            }
            lua_close(L);
        }
    }
    hj_store_close(&runtime);
    release_lock(&runtime);
    free(runtime.home);
    free(runtime.exe_dir);
    free(runtime.thread_id);
    free(seat_file);
    return status;
}

#ifdef _WIN32
int main(void)
{
    _setmode(_fileno(stdout), _O_BINARY);
    SetConsoleCtrlHandler(signal_stop, TRUE);
    int count;
    wchar_t **wide = CommandLineToArgvW(GetCommandLineW(), &count);
    if (wide == NULL) {
        return report_error(stdout, "invalid_arguments");
    }
    char **args = calloc((size_t)count, sizeof(*args));
    if (args == NULL) {
        LocalFree(wide);
        return report_error(stdout, "no_memory");
    }
    int copied = 0;
    while (copied < count && (args[copied] = narrow(wide[copied])) != NULL) {
        copied++;
    }
    const int status = copied == count ? execute(count, args) : report_error(stdout, "invalid_arguments");
    for (int index = 0; index < copied; index++) {
        free(args[index]);
    }
    free(args);
    LocalFree(wide);
    return status;
}
#else
int main(int argc, char **argv)
{
    struct sigaction action = {.sa_handler = signal_stop};
    sigemptyset(&action.sa_mask);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    return execute(argc, argv);
}
#endif
