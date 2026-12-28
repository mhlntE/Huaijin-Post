#include "runtime.h"

#include <lauxlib.h>
#include <sqlite3.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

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
    if (version == HJPOST_PREVIOUS_SCHEMA_VERSION) {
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
    sqlite3 *preview = NULL;
    int result = open_schema_preview(path, &preview);
    const char *schema_error = NULL;
    if (result == SQLITE_OK) {
        sqlite3_busy_timeout(preview, 5000);
        schema_error = verify_schema(preview, runtime->db_mode);
    } else if (result != SQLITE_CANTOPEN || !initializing) {
        schema_error = result == SQLITE_CANTOPEN ? "database_unavailable" : sql_error(result);
    }
    sqlite3_close(preview);
    if (schema_error != NULL) {
        free(path);
        return schema_error;
    }

    int flags = SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW;
    if (initializing) {
        flags |= SQLITE_OPEN_CREATE;
    }
    result = sqlite3_open_v2(path, &runtime->db, flags, NULL);
    free(path);
    if (result != SQLITE_OK) {
        return result == SQLITE_CANTOPEN ? "database_unavailable" : sql_error(result);
    }
    sqlite3_extended_result_codes(runtime->db, 1);
    result = sqlite3_busy_timeout(runtime->db, 5000);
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
        result = sqlite3_exec(runtime->db,
                              "PRAGMA temp_store=MEMORY; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL",
                              NULL, NULL, NULL);
    }
    if (result != SQLITE_OK) {
        return sql_error(result);
    }
    if (runtime->db_mode != HJ_DB_UPGRADE) {
        bool wal = false;
        result = sqlite3_exec(runtime->db, "PRAGMA journal_mode=WAL", wal_enabled, &wal, NULL);
        if (result != SQLITE_OK) {
            return sql_error(result);
        }
        if (!wal) {
            return "database_wal_unavailable";
        }
    }
    result = sqlite3_set_authorizer(runtime->db, authorize_sql, NULL);
    return result == SQLITE_OK ? NULL : sql_error(result);
}

const char *hj_store_check_complete(const hj_runtime *runtime)
{
    if (runtime->db == NULL || runtime->db_mode == HJ_DB_OPEN) {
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

static const char *bind_parameters(lua_State *L, sqlite3_stmt *statement)
{
    const int count = sqlite3_bind_parameter_count(statement);
    if (count != lua_gettop(L) - 1) {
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

    sqlite3_stmt *statement = NULL;
    const char *tail = NULL;
    int result = sqlite3_prepare_v2(runtime->db, query, (int)length, &statement, &tail);
    const char *error = result == SQLITE_OK ? NULL : sql_error(result);
    if (error == NULL) {
        if (statement == NULL) {
            error = "sql_parameters";
        } else if (!only_space(tail)) {
            error = "sql_multiple_statements";
        } else {
            error = bind_parameters(L, statement);
        }
    }
    if (error != NULL) {
        sqlite3_finalize(statement);
        return hj_error(L, error);
    }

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
                sqlite3_finalize(statement);
                return hj_error(L, "no_memory");
            }
            push_column(L, statement, column);
            lua_setfield(L, -2, name);
        }
        lua_rawseti(L, -2, row_index++);
    }
    const int finalize_result = sqlite3_finalize(statement);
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
    lua_pushlightuserdata(L, runtime);
    lua_pushcclosure(L, sql_query, 1);
    lua_setfield(L, -2, "sql");
}
