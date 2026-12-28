#ifndef HJPOST_RUNTIME_H
#define HJPOST_RUNTIME_H

#include <lua.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#define HJPOST_SCHEMA_VERSION 4
#define HJPOST_EARLIEST_UPGRADE_SCHEMA_VERSION 2

struct sqlite3;

typedef enum { HJ_DB_OPEN, HJ_DB_INIT, HJ_DB_UPGRADE, HJ_DB_INSPECT } hj_store_mode;

typedef struct {
    char *home;
    char *exe_dir;
    char *thread_id;
    const char *home_source;
    struct sqlite3 *db;
    hj_store_mode db_mode;
    bool mcp_requested;
    bool mcp_mode;
    bool writer_held;
    uint64_t database_busy_since;
#ifdef _WIN32
    void *lock_handle;
    void *writer_handle;
#else
    int lock_fd;
    int writer_fd;
#endif
} hj_runtime;

int hj_error(lua_State *L, const char *code);
bool hj_is_stopping(void);
FILE *hj_fopen_read(const char *path);
bool hj_path_missing(const char *path);
char *hj_join_path(const char *dir, const char *name);

#ifdef _WIN32
#include <wchar.h>
wchar_t *hj_widen(const char *source);
void hj_register_cage(lua_State *L);
#endif

const char *hj_store_open(hj_runtime *runtime);
const char *hj_store_check_complete(const hj_runtime *runtime);
void hj_store_close(hj_runtime *runtime);
void hj_register_store(lua_State *L, hj_runtime *runtime);
void hj_guard_store_io(lua_State *L, hj_runtime *runtime);
void hj_register_adapter(lua_State *L, hj_runtime *runtime);
void hj_register_platforms(lua_State *L);
void hj_register_json(lua_State *L);
void hj_json_mark_array(lua_State *L, int index);
int hj_encode_json(lua_State *L);

#endif
