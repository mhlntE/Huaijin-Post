#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif

#include "runtime.h"

#include <lauxlib.h>
#include <sqlite3.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#endif

#define WRITER_WAIT_MS UINT64_C(5000)
#define STOP_CHECK_MS UINT64_C(25)

static uint64_t writer_clock(void)
{
#ifdef _WIN32
    return GetTickCount64();
#else
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) {
        return UINT64_MAX;
    }
    return (uint64_t)now.tv_sec * 1000 + (uint64_t)now.tv_nsec / 1000000;
#endif
}

static unsigned writer_delay(uint64_t started)
{
    const uint64_t now = writer_clock();
    if (hj_is_stopping() || started == UINT64_MAX || now < started || now - started >= WRITER_WAIT_MS) {
        return 0;
    }
    const uint64_t left = WRITER_WAIT_MS - (now - started);
    return (unsigned)(left < STOP_CHECK_MS ? left : STOP_CHECK_MS);
}

static void wait_slice(unsigned delay)
{
#ifdef _WIN32
    Sleep(delay);
#else
    poll(NULL, 0, (int)delay);
#endif
}

static int wait_for_database(void *context, int previous)
{
    hj_runtime *runtime = context;
    if (previous == 0) {
        runtime->database_busy_since = writer_clock();
    }
    const unsigned delay = writer_delay(runtime->database_busy_since);
    if (delay == 0) {
        return 0;
    }
    wait_slice(delay);
    return writer_delay(runtime->database_busy_since) != 0;
}

#ifdef _WIN32
static const char *wait_for_writer(HANDLE file, uint64_t started)
{
    OVERLAPPED request = {0};
    request.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (request.hEvent == NULL) {
        return "database_writer_lock";
    }
    const char *error = NULL;
    if (!LockFileEx(file, LOCKFILE_EXCLUSIVE_LOCK, 0, 1, 0, &request)) {
        error = "database_writer_lock";
        if (GetLastError() == ERROR_IO_PENDING) {
            DWORD bytes;
            for (;;) {
                const unsigned delay = writer_delay(started);
                if (delay == 0) {
                    error = "database_busy";
                    break;
                }
                const DWORD wake = WaitForSingleObject(request.hEvent, delay);
                if (wake == WAIT_TIMEOUT) {
                    continue;
                }
                if (wake == WAIT_OBJECT_0) {
                    error = GetOverlappedResult(file, &request, &bytes, FALSE) ? NULL : error;
                }
                break;
            }
            if (error != NULL) {
                // Drain the request before destroying OVERLAPPED or its event, including a late grant.
                CancelIoEx(file, &request);
                GetOverlappedResult(file, &request, &bytes, TRUE);
            }
        }
    }
    CloseHandle(request.hEvent);
    return error;
}
#endif

static const char *writer_acquire(hj_runtime *runtime)
{
    if (runtime->writer_held) {
        return NULL;
    }
    const uint64_t started = writer_clock();
    if (writer_delay(started) == 0) {
        return "database_busy";
    }
    char *path = hj_join_path(runtime->home, "writer.lock");
    if (path == NULL) {
        return "no_memory";
    }
#ifdef _WIN32
    wchar_t *wide = hj_widen(path);
    free(path);
    if (wide == NULL) {
        return "no_memory";
    }
    HANDLE file = CreateFileW(wide, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                              NULL, OPEN_ALWAYS, FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_OVERLAPPED, NULL);
    free(wide);
    if (file == INVALID_HANDLE_VALUE) {
        return "database_writer_lock";
    }
    BY_HANDLE_FILE_INFORMATION info;
    const char *error = "database_writer_lock";
    if (GetFileInformationByHandle(file, &info) && info.nNumberOfLinks == 1 &&
        (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)) == 0) {
        error = wait_for_writer(file, started);
    }
    if (error != NULL || hj_is_stopping()) {
        CloseHandle(file);
        return error != NULL ? error : "database_busy";
    }
    runtime->writer_handle = file;
#else
    const int file = open(path, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    free(path);
    if (file < 0) {
        return "database_writer_lock";
    }
    struct stat info;
    if (fstat(file, &info) != 0 || !S_ISREG(info.st_mode) || info.st_nlink != 1) {
        close(file);
        return "database_writer_lock";
    }
    struct flock range = {.l_type = F_WRLCK, .l_whence = SEEK_SET, .l_len = 1};
    for (;;) {
        const unsigned delay = writer_delay(started);
        if (delay == 0) {
            close(file);
            return "database_busy";
        }
        if (fcntl(file, F_SETLK, &range) == 0) {
            break;
        }
        if (errno != EACCES && errno != EAGAIN && errno != EINTR) {
            close(file);
            return "database_writer_lock";
        }
        // POSIX has no timed record-lock call. Sleep in the kernel between attempts.
        wait_slice(delay);
    }
    if (hj_is_stopping()) {
        close(file);
        return "database_busy";
    }
    runtime->writer_fd = file;
#endif
    runtime->writer_held = true;
    return NULL;
}

static void writer_release(hj_runtime *runtime)
{
    if (!runtime->writer_held) {
        return;
    }
#ifdef _WIN32
    OVERLAPPED range = {0};
    UnlockFileEx(runtime->writer_handle, 0, 1, 0, &range);
    CloseHandle(runtime->writer_handle);
    runtime->writer_handle = NULL;
#else
    close(runtime->writer_fd);
#endif
    runtime->writer_held = false;
}

static const char *sql_error(int result)
{
    switch (result & 0xff) {
    case SQLITE_AUTH: return "sql_denied";
    case SQLITE_BUSY:
    case SQLITE_LOCKED: return "database_busy";
    case SQLITE_CONSTRAINT: return "sql_constraint";
    case SQLITE_NOMEM: return "no_memory";
    default: return "sql_error";
    }
}

static int wal_enabled(void *enabled, int argc, char **values, char **columns)
{
    (void)columns;
    *(bool *)enabled = argc == 1 && values[0] != NULL && strcmp(values[0], "wal") == 0;
    return 0;
}

static int authorize_sql(void *unused, int action, const char *first, const char *second,
                         const char *database, const char *caller)
{
    (void)unused;
    (void)database;
    (void)caller;
    if (action == SQLITE_ATTACH || action == SQLITE_DETACH) {
        return SQLITE_DENY;
    }
    if (action == SQLITE_FUNCTION && second != NULL && sqlite3_stricmp(second, "load_extension") == 0) {
        return SQLITE_DENY;
    }
    if (action == SQLITE_PRAGMA) {
        if (first == NULL) {
            return SQLITE_DENY;
        }
        if (sqlite3_stricmp(first, "user_version") == 0) {
            return SQLITE_OK;
        }
        if (sqlite3_stricmp(first, "table_info") == 0 || sqlite3_stricmp(first, "table_xinfo") == 0 ||
            sqlite3_stricmp(first, "foreign_key_check") == 0) {
            return SQLITE_OK;
        }
        if (second == NULL && (sqlite3_stricmp(first, "journal_mode") == 0 ||
                               sqlite3_stricmp(first, "synchronous") == 0 ||
                               sqlite3_stricmp(first, "foreign_keys") == 0 ||
                               sqlite3_stricmp(first, "quick_check") == 0 ||
                               sqlite3_stricmp(first, "integrity_check") == 0)) {
            return SQLITE_OK;
        }
        return SQLITE_DENY;
    }
    return SQLITE_OK;
}

static int read_integer(sqlite3 *database, const char *query, int *value)
{
    sqlite3_stmt *statement = NULL;
    int result = sqlite3_prepare_v2(database, query, -1, &statement, NULL);
    if (result == SQLITE_OK) {
        result = sqlite3_step(statement);
        if (result == SQLITE_ROW) {
            *value = sqlite3_column_int(statement, 0);
            result = SQLITE_OK;
        }
    }
    sqlite3_finalize(statement);
    return result;
}

static const char *verify_schema(sqlite3 *database, hj_store_mode mode)
{
    int version = -1;
    int result = read_integer(database, "PRAGMA user_version", &version);
    if (result != SQLITE_OK) {
        return sql_error(result);
    }
    if (version == HJPOST_SCHEMA_VERSION) {
        return NULL;
    }
    if (version >= HJPOST_EARLIEST_UPGRADE_SCHEMA_VERSION && version < HJPOST_SCHEMA_VERSION) {
        return mode == HJ_DB_UPGRADE ? NULL : "upgrade_required";
    }
    if (version != 0 || mode != HJ_DB_INIT) {
        return "schema_incompatible";
    }
    int occupied = 1;
    result = read_integer(database, "SELECT EXISTS(SELECT 1 FROM sqlite_schema)", &occupied);
    if (result != SQLITE_OK) {
        return sql_error(result);
    }
    return occupied != 0 ? "schema_incompatible" : NULL;
}

static const char *ensure_wal(hj_runtime *runtime)
{
    bool wal = false;
    int result = sqlite3_exec(runtime->db, "PRAGMA journal_mode", wal_enabled, &wal, NULL);
    if (result != SQLITE_OK || wal) {
        return result == SQLITE_OK ? NULL : sql_error(result);
    }

    const char *error = writer_acquire(runtime);
    if (error != NULL) {
        return error;
    }
    // Another process might have enabled WAL while we were waiting for write admission.
    result = sqlite3_exec(runtime->db, "PRAGMA journal_mode", wal_enabled, &wal, NULL);
    if (result == SQLITE_OK && !wal) {
        result = sqlite3_exec(runtime->db, "PRAGMA journal_mode=WAL", wal_enabled, &wal, NULL);
    }
    writer_release(runtime);
    if (result != SQLITE_OK) {
        return sql_error(result);
    }
    return wal ? NULL : "database_wal_unavailable";
}

static int database_sidecars_present(const char *path, bool *present)
{
    static const char *const suffixes[] = {"-wal", "-shm", "-journal"};
    sqlite3_vfs *vfs = sqlite3_vfs_find(NULL);
    if (vfs == NULL) {
        return SQLITE_CANTOPEN;
    }
    *present = false;
    for (size_t index = 0; index < sizeof(suffixes) / sizeof(suffixes[0]); index++) {
        char *sidecar = sqlite3_mprintf("%s%s", path, suffixes[index]);
        if (sidecar == NULL) {
            return SQLITE_NOMEM;
        }
        int exists = 0;
        const int result = vfs->xAccess(vfs, sidecar, SQLITE_ACCESS_EXISTS, &exists);
        sqlite3_free(sidecar);
        if (result != SQLITE_OK) {
            return result;
        }
        if (exists) {
            *present = true;
            break;
        }
    }
    return SQLITE_OK;
}

static char *immutable_uri(const char *path)
{
    static const char hex[] = "0123456789ABCDEF";
    static const char scheme[] = "file://";
    static const char query[] = "?immutable=1";
    const size_t length = strlen(path);
    if (length > (SIZE_MAX - sizeof(scheme) - sizeof(query) - 1) / 3) {
        return NULL;
    }
    char *uri = malloc(sizeof(scheme) + length * 3 + sizeof(query) + 1);
    if (uri == NULL) {
        return NULL;
    }
    memcpy(uri, scheme, sizeof(scheme) - 1);
    char *output = uri + sizeof(scheme) - 1;
#ifdef _WIN32
    if (path[0] != '/' && path[0] != '\\') {
        *output++ = '/';
    }
#endif
    for (size_t index = 0; index < length; index++) {
        unsigned char byte = (unsigned char)path[index];
#ifdef _WIN32
        if (byte == '\\') {
            byte = '/';
        }
#endif
        if ((byte >= 'a' && byte <= 'z') || (byte >= 'A' && byte <= 'Z') ||
            (byte >= '0' && byte <= '9') || byte == '/' || byte == ':' ||
            byte == '-' || byte == '_' || byte == '.' || byte == '~') {
            *output++ = (char)byte;
        } else {
            *output++ = '%';
            *output++ = hex[byte >> 4];
            *output++ = hex[byte & 15];
        }
    }
    memcpy(output, query, sizeof(query));
    return uri;
}

static int open_schema_preview(const char *path, sqlite3 **database)
{
    int flags = SQLITE_OPEN_READONLY | SQLITE_OPEN_NOFOLLOW;
    bool sidecars = false;
    int result = database_sidecars_present(path, &sidecars);
    if (result != SQLITE_OK) {
        return result;
    }
    if (sidecars) {
        return sqlite3_open_v2(path, database, flags, NULL);
    }

    /* A standard read-only opener can create WAL sidecars on a closed database. */
    char *uri = immutable_uri(path);
    if (uri == NULL) {
        return SQLITE_NOMEM;
    }
    flags |= SQLITE_OPEN_URI;
    result = sqlite3_open_v2(uri, database, flags, NULL);
    free(uri);
    return result;
}

const char *hj_store_open(hj_runtime *runtime)
{
    char *path = hj_join_path(runtime->home, "post.sqlite3");
    if (path == NULL) {
        return "no_memory";
    }
    const bool initializing = runtime->db_mode == HJ_DB_INIT;
    const bool inspecting = runtime->db_mode == HJ_DB_INSPECT;
    if (inspecting && hj_path_missing(path)) {
        bool sidecars = false;
        const int result = database_sidecars_present(path, &sidecars);
        free(path);
        if (result != SQLITE_OK) {
            return sql_error(result);
        }
        return sidecars ? "database_unavailable" : NULL;
    }
    sqlite3 *preview = NULL;
    int result = open_schema_preview(path, &preview);
    const char *schema_error = NULL;
    if (result == SQLITE_OK) {
        sqlite3_busy_handler(preview, wait_for_database, runtime);
        schema_error = verify_schema(preview, runtime->db_mode);
    } else if (result != SQLITE_CANTOPEN || !initializing) {
        schema_error = result == SQLITE_CANTOPEN ? "database_unavailable" : sql_error(result);
    }
    if (schema_error != NULL) {
        sqlite3_close(preview);
        free(path);
        return schema_error;
    }

    if (inspecting) {
        runtime->db = preview;
    } else {
        sqlite3_close(preview);
        int flags = SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW;
        if (initializing) {
            flags |= SQLITE_OPEN_CREATE;
        }
        result = sqlite3_open_v2(path, &runtime->db, flags, NULL);
    }
    free(path);
    if (result != SQLITE_OK) {
        return result == SQLITE_CANTOPEN ? "database_unavailable" : sql_error(result);
    }
    sqlite3_extended_result_codes(runtime->db, 1);
    result = sqlite3_busy_handler(runtime->db, wait_for_database, runtime);
    if (result != SQLITE_OK) {
        return sql_error(result);
    }
    schema_error = verify_schema(runtime->db, runtime->db_mode);
    if (schema_error != NULL) {
        return schema_error;
    }
    result = sqlite3_db_config(runtime->db, SQLITE_DBCONFIG_DEFENSIVE, 1, NULL);
    if (result == SQLITE_OK) {
        result = sqlite3_db_config(runtime->db, SQLITE_DBCONFIG_TRUSTED_SCHEMA, 0, NULL);
    }
    if (result == SQLITE_OK) {
        const char *settings = inspecting ? "PRAGMA temp_store=MEMORY; PRAGMA query_only=ON" :
            "PRAGMA temp_store=MEMORY; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL";
        result = sqlite3_exec(runtime->db, settings, NULL, NULL, NULL);
    }
    if (result != SQLITE_OK) {
        return sql_error(result);
    }
    if (runtime->db_mode == HJ_DB_OPEN || runtime->db_mode == HJ_DB_INIT) {
        const char *wal_error = ensure_wal(runtime);
        if (wal_error != NULL) {
            return wal_error;
        }
    }
    result = sqlite3_set_authorizer(runtime->db, authorize_sql, NULL);
    return result == SQLITE_OK ? NULL : sql_error(result);
}

const char *hj_store_check_complete(const hj_runtime *runtime)
{
    if (runtime->db == NULL || (runtime->db_mode != HJ_DB_INIT && runtime->db_mode != HJ_DB_UPGRADE)) {
        return NULL;
    }
    int version = -1;
    const int result = read_integer(runtime->db, "PRAGMA user_version", &version);
    if (result != SQLITE_OK) {
        return sql_error(result);
    }
    if (version != HJPOST_SCHEMA_VERSION) {
        return runtime->db_mode == HJ_DB_UPGRADE ? "upgrade_incomplete" : "init_incomplete";
    }
    return NULL;
}

void hj_store_close(hj_runtime *runtime)
{
    if (runtime->db == NULL) {
        writer_release(runtime);
        return;
    }
    for (sqlite3_stmt *statement; (statement = sqlite3_next_stmt(runtime->db, NULL)) != NULL;) {
        sqlite3_finalize(statement);
    }
    if (!sqlite3_get_autocommit(runtime->db)) {
        sqlite3_exec(runtime->db, "ROLLBACK", NULL, NULL, NULL);
    }
    sqlite3_close(runtime->db);
    runtime->db = NULL;
    writer_release(runtime);
}

static int bind_value(lua_State *L, sqlite3_stmt *statement, int parameter)
{
    const int argument = parameter + 1;
    switch (lua_type(L, argument)) {
    case LUA_TNIL:
        return sqlite3_bind_null(statement, parameter);
    case LUA_TBOOLEAN:
        return sqlite3_bind_int(statement, parameter, lua_toboolean(L, argument));
    case LUA_TSTRING: {
        size_t length;
        const char *text = lua_tolstring(L, argument, &length);
        return sqlite3_bind_text64(statement, parameter, text, length, SQLITE_TRANSIENT, SQLITE_UTF8);
    }
    case LUA_TNUMBER:
        return lua_isinteger(L, argument) ?
               sqlite3_bind_int64(statement, parameter, (sqlite3_int64)lua_tointeger(L, argument)) :
               SQLITE_MISMATCH;
    default:
        return SQLITE_MISMATCH;
    }
}

static const char *bind_parameters(lua_State *L, sqlite3_stmt *statement, int arguments)
{
    const int count = sqlite3_bind_parameter_count(statement);
    if (count != arguments) {
        return "sql_parameters";
    }
    for (int parameter = 1; parameter <= count; parameter++) {
        if (sqlite3_bind_parameter_name(statement, parameter) != NULL) {
            return "sql_parameters";
        }
        const int result = bind_value(L, statement, parameter);
        if (result != SQLITE_OK) {
            return result == SQLITE_MISMATCH ? "sql_parameters" : sql_error(result);
        }
    }
    return NULL;
}

static bool only_space(const char *tail)
{
    for (; *tail != '\0'; tail++) {
        if (*tail != ' ' && *tail != '\t' && *tail != '\n' && *tail != '\r' && *tail != '\f') {
            return false;
        }
    }
    return true;
}

static void push_column(lua_State *L, sqlite3_stmt *statement, int column)
{
    switch (sqlite3_column_type(statement, column)) {
    case SQLITE_NULL:
        lua_pushnil(L);
        break;
    case SQLITE_INTEGER:
        lua_pushinteger(L, (lua_Integer)sqlite3_column_int64(statement, column));
        break;
    case SQLITE_FLOAT:
        lua_pushnumber(L, (lua_Number)sqlite3_column_double(statement, column));
        break;
    default: {
        const char *text = sqlite3_column_blob(statement, column);
        const int length = sqlite3_column_bytes(statement, column);
        lua_pushlstring(L, text == NULL ? "" : text, (size_t)length);
        break;
    }
    }
}

typedef struct {
    hj_runtime *runtime;
    sqlite3_stmt *statement;
    bool rollback_on_unwind;
} sql_scope;

static int close_sql_scope(lua_State *L)
{
    sql_scope *scope = lua_touserdata(L, 1);
    hj_runtime *runtime = scope->runtime;
    sqlite3_finalize(scope->statement);
    scope->statement = NULL;
    if (scope->rollback_on_unwind && !sqlite3_get_autocommit(runtime->db)) {
        sqlite3_exec(runtime->db, "ROLLBACK", NULL, NULL, NULL);
        if (!sqlite3_get_autocommit(runtime->db)) {
            hj_store_close(runtime);
            return 0;
        }
    }
    if (sqlite3_get_autocommit(runtime->db)) {
        writer_release(runtime);
    }
    return 0;
}

static int sql_query(lua_State *L)
{
    hj_runtime *runtime = lua_touserdata(L, lua_upvalueindex(1));
    if (runtime->db == NULL) {
        return hj_error(L, "database_unavailable");
    }
    if (lua_type(L, 1) != LUA_TSTRING) {
        return hj_error(L, "sql_parameters");
    }
    size_t length;
    const char *query = lua_tolstring(L, 1, &length);
    if (length == 0 || length > (size_t)INT_MAX || memchr(query, '\0', length) != NULL) {
        return hj_error(L, "sql_parameters");
    }

    const int arguments = lua_gettop(L) - 1;
    sql_scope *scope = lua_newuserdatauv(L, sizeof *scope, 0);
    *scope = (sql_scope){.runtime = runtime};
    luaL_setmetatable(L, "hjpost.sql_scope");
    const int scope_index = lua_gettop(L);
    lua_toclose(L, scope_index);

    const char *tail = NULL;
    int result = sqlite3_prepare_v2(runtime->db, query, (int)length, &scope->statement, &tail);
    sqlite3_stmt *statement = scope->statement;
    const char *error = result == SQLITE_OK ? NULL : sql_error(result);
    if (error == NULL) {
        if (statement == NULL) {
            error = "sql_parameters";
        } else if (!only_space(tail)) {
            error = "sql_multiple_statements";
        } else {
            error = bind_parameters(L, statement, arguments);
        }
    }
    if (error != NULL) {
        return hj_error(L, error);
    }

    if (!sqlite3_stmt_readonly(statement) && !sqlite3_stmt_isexplain(statement)) {
        if (runtime->db_mode == HJ_DB_INSPECT) {
            return hj_error(L, sql_error(SQLITE_READONLY));
        }
        if (!runtime->writer_held && !sqlite3_get_autocommit(runtime->db)) {
            return hj_error(L, "sql_read_transaction");
        }
        error = writer_acquire(runtime);
        if (error != NULL) {
            return hj_error(L, error);
        }
    }
    // Allocation failures in result marshalling can cross this C frame via Lua's longjmp.
    scope->rollback_on_unwind = runtime->writer_held;
    lua_newtable(L);
    hj_json_mark_array(L, -1);
    lua_Integer row_index = 1;
    const sqlite3_int64 before = sqlite3_total_changes64(runtime->db);
    const int columns = sqlite3_column_count(statement);
    while ((result = sqlite3_step(statement)) == SQLITE_ROW) {
        lua_createtable(L, 0, columns);
        for (int column = 0; column < columns; column++) {
            const char *name = sqlite3_column_name(statement, column);
            if (name == NULL) {
                return hj_error(L, "no_memory");
            }
            push_column(L, statement, column);
            lua_setfield(L, -2, name);
        }
        lua_rawseti(L, -2, row_index++);
    }
    const int finalize_result = sqlite3_finalize(statement);
    scope->statement = NULL;
    scope->rollback_on_unwind = false;
    lua_closeslot(L, scope_index);
    if (result != SQLITE_DONE || finalize_result != SQLITE_OK) {
        return hj_error(L, sql_error(result != SQLITE_DONE ? result : finalize_result));
    }
    const sqlite3_int64 changed = sqlite3_total_changes64(runtime->db) == before ?
                                  0 : sqlite3_changes64(runtime->db);
    lua_pushinteger(L, (lua_Integer)changed);
    return 2;
}

void hj_register_store(lua_State *L, hj_runtime *runtime)
{
    luaL_newmetatable(L, "hjpost.sql_scope");
    lua_pushcfunction(L, close_sql_scope);
    lua_setfield(L, -2, "__close");
    lua_pop(L, 1);
    lua_pushlightuserdata(L, runtime);
    lua_pushcclosure(L, sql_query, 1);
    lua_setfield(L, -2, "sql");
}

static void wrap_io(lua_State *L, hj_runtime *runtime, int index, bool wrap_results);

static int guarded_io(lua_State *L)
{
    hj_runtime *runtime = lua_touserdata(L, lua_upvalueindex(1));
    if (runtime->writer_held) {
        return hj_error(L, "database_write_in_progress");
    }
    const int arguments = lua_gettop(L);
    lua_pushvalue(L, lua_upvalueindex(2));
    lua_insert(L, 1);
    lua_call(L, arguments, LUA_MULTRET);
    const int results = lua_gettop(L);
    if (lua_toboolean(L, lua_upvalueindex(3))) {
        for (int index = 1; index <= results; index++) {
            if (lua_isfunction(L, index)) {
                wrap_io(L, runtime, index, false);
            }
        }
    }
    return results;
}

static void wrap_io(lua_State *L, hj_runtime *runtime, int index, bool wrap_results)
{
    index = lua_absindex(L, index);
    lua_pushlightuserdata(L, runtime);
    lua_pushvalue(L, index);
    lua_pushboolean(L, wrap_results);
    lua_pushcclosure(L, guarded_io, 3);
    lua_replace(L, index);
}

void hj_guard_store_io(lua_State *L, hj_runtime *runtime)
{
    static const char *const operations[] = {
        "locate", "rpc", "queue", "session_open", "session_read", "session_write", "session_close",
        "terminal_read", "client_run", "mcp_read", "platforms", "cage_open",
    };
    for (size_t index = 0; index < sizeof operations / sizeof *operations; index++) {
        const char *name = operations[index];
        if (lua_getfield(L, -1, name) == LUA_TFUNCTION) {
            // The Cage transport also returns closures for its two subsequent I/O operations.
            wrap_io(L, runtime, -1, strcmp(name, "cage_open") == 0);
        }
        lua_setfield(L, -2, name);
    }
}
