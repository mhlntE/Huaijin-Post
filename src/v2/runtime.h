#ifndef HJPOST_RUNTIME_H
#define HJPOST_RUNTIME_H

#include <lua.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>

#define HJPOST_SCHEMA_VERSION 3
#define HJPOST_PREVIOUS_SCHEMA_VERSION 2

struct sqlite3;

typedef enum { HJ_DB_OPEN, HJ_DB_INIT, HJ_DB_UPGRADE } hj_store_mode;

typedef struct {
    char *home;
    char *exe_dir;
    char *thread_id;
    const char *home_source;
    struct sqlite3 *db;
    hj_store_mode db_mode;
#ifdef _WIN32
    void *lock_handle;
#else
    int lock_fd;
#endif
} hj_runtime;

int hj_error(lua_State *L, const char *code);
FILE *hj_fopen_read(const char *path);
char *hj_join_path(const char *dir, const char *name);

#ifdef _WIN32
#include <wchar.h>
wchar_t *hj_widen(const char *source);
#endif

const char *hj_store_open(hj_runtime *runtime);
const char *hj_store_check_complete(const hj_runtime *runtime);
void hj_store_close(hj_runtime *runtime);
void hj_register_store(lua_State *L, hj_runtime *runtime);
void hj_register_json(lua_State *L);
void hj_json_mark_array(lua_State *L, int index);
int hj_encode_json(lua_State *L);

#endif
