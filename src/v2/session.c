#include <lua.h>
#include <lauxlib.h>
#include <cJSON.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include "codex_win.h"
#endif

#define SESSION_NAME "hjpost.codex.session"
#define TERMINAL_NAME "hjpost.terminal.input"
#define FRAME_LIMIT (2u * 1024u * 1024u)
#define PENDING_LIMIT (FRAME_LIMIT * 2u)
#define TERMINAL_LIMIT (64u * 1024u)

static int session_error(lua_State *L, const char *code) {
    lua_pushstring(L, code);
    return lua_error(L);
}

static bool json_frame(const char *text, size_t size) {
    if (!text || !size || size > FRAME_LIMIT) return false;
    for (size_t i = 0; i < size; i++)
        if ((unsigned char)text[i] < 32u) return false;
#ifdef _WIN32
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, (int)size, NULL, 0))
        return false;
#endif
    cJSON *decoded = cJSON_ParseWithLengthOpts(text, size + 1, NULL, true);
    bool valid = cJSON_IsObject(decoded);
    cJSON_Delete(decoded);
    return valid;
}

static int lua_emit(lua_State *L) {
    size_t size = 0;
    const char *text = lua_type(L, 1) == LUA_TSTRING ? lua_tolstring(L, 1, &size) : NULL;
    if (!json_frame(text, size)) return session_error(L, "terminal_invalid_frame");
#ifdef _WIN32
    HANDLE output = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD mode = 0;
    if (GetConsoleMode(output, &mode)) {
        wchar_t *wide = wide_text(text);
        if (!wide) return session_error(L, "terminal_output_failed");
        size_t total = wcslen(wide), offset = 0;
        bool ok = fflush(stdout) == 0;
        while (ok && offset < total) {
            DWORD length = (DWORD)((total - offset) > 1024 ? 1024 : total - offset);
            if (offset + length < total && wide[offset + length - 1] >= 0xd800 &&
                wide[offset + length - 1] <= 0xdbff) length--;
            DWORD used = 0;
            ok = WriteConsoleW(output, wide + offset, length, &used, NULL) && used > 0;
            offset += used;
        }
        DWORD written = 0;
        if (ok) ok = WriteConsoleW(output, L"\r\n", 2, &written, NULL) && written == 2;
        free(wide);
        if (!ok) return session_error(L, "terminal_output_failed");
        return 0;
    }
#endif
    if (fwrite(text, 1, size, stdout) != size || fputc('\n', stdout) == EOF || fflush(stdout))
        return session_error(L, "terminal_output_failed");
    return 0;
}

#ifdef _WIN32

typedef struct {
    char *bytes;
    size_t start, end, examined, capacity;
} stream_buffer;

static void release_buffer(stream_buffer *buffer) {
    free(buffer->bytes);
    memset(buffer, 0, sizeof *buffer);
}

static bool append_bytes(stream_buffer *buffer, const char *source, size_t count, size_t bound) {
    if (count > bound - (buffer->end - buffer->start)) return false;
    if (buffer->end + count > buffer->capacity && buffer->start) {
        memmove(buffer->bytes, buffer->bytes + buffer->start, buffer->end - buffer->start);
        buffer->end -= buffer->start;
        buffer->examined -= buffer->start;
        buffer->start = 0;
    }
    if (buffer->end + count > buffer->capacity) {
        size_t size = buffer->capacity ? buffer->capacity : 8192;
        while (size < buffer->end + count) size *= 2;
        if (size > bound) size = bound;
        char *expanded = realloc(buffer->bytes, size);
        if (!expanded) return false;
        buffer->bytes = expanded;
        buffer->capacity = size;
    }
    memcpy(buffer->bytes + buffer->end, source, count);
    buffer->end += count;
    return true;
}

static char *next_line(stream_buffer *buffer, size_t *size) {
    if (buffer->examined == buffer->end) return NULL;
    char *newline = memchr(buffer->bytes + buffer->examined, '\n', buffer->end - buffer->examined);
    if (!newline) {
        buffer->examined = buffer->end;
        return NULL;
    }
    char *line = buffer->bytes + buffer->start;
    *size = (size_t)(newline - line);
    if (*size && line[*size - 1] == '\r') (*size)--;
    line[*size] = '\0';
    buffer->start = (size_t)(newline - buffer->bytes) + 1;
    buffer->examined = buffer->start;
    return line;
}

typedef struct {
    host_child child;
    stream_buffer inbox;
    bool eof;
} codex_session;

static void session_clear(codex_session *session) {
    host_close(&session->child);
    release_buffer(&session->inbox);
}

static int lua_session_close(lua_State *L) {
    codex_session *session = luaL_testudata(L, 1, SESSION_NAME);
    if (!session) return session_error(L, "codex_session_invalid");
    session_clear(session);
    return 0;
}

static int closed_error(lua_State *L, codex_session *session, const char *code) {
    session_clear(session);
    return session_error(L, code);
}

static int lua_session_open(lua_State *L) {
    codex_session *session = lua_newuserdatauv(L, sizeof *session, 0);
    memset(session, 0, sizeof *session);
    luaL_setmetatable(L, SESSION_NAME);
    size_t length = 0;
    const char *path = lua_type(L, 1) == LUA_TSTRING ? lua_tolstring(L, 1, &length) : NULL;
    wchar_t *program = path && !memchr(path, '\0', length) ? wide_text(path) : NULL;
    const wchar_t *args[] = {L"app-server", L"--stdio", NULL};
    bool started = program && executable_path(program) && host_start(&session->child, program, args);
    free(program);
    if (!started) return session_error(L, "codex_session_unavailable");
    return 1;
}

static host_io session_pump(codex_session *session) {
    if (session->eof) return HOST_EOF;
    size_t used = 0;
    char bytes[8192];
    host_io outcome = host_pipe_poll(session->child.output, bytes, sizeof bytes, &used);
    if (outcome == HOST_TIMEOUT && WaitForSingleObject(session->child.process, 0) == WAIT_OBJECT_0)
        outcome = HOST_EOF;
    if (outcome == HOST_EOF) session->eof = true;
    if (outcome == HOST_OK && !append_bytes(&session->inbox, bytes, used, PENDING_LIMIT))
        return HOST_IO;
    return outcome;
}

static int lua_session_write(lua_State *L) {
    codex_session *session = luaL_testudata(L, 1, SESSION_NAME);
    if (!session) return session_error(L, "codex_session_invalid");
    if (!session->child.process) return session_error(L, "codex_session_closed");
    size_t size = 0;
    const char *text = lua_type(L, 2) == LUA_TSTRING ? lua_tolstring(L, 2, &size) : NULL;
    if (!json_frame(text, size)) return session_error(L, "codex_session_invalid_frame");
    char *line = malloc(size + 1);
    if (!line) return session_error(L, "codex_session_io");
    memcpy(line, text, size);
    line[size] = '\n';
    HANDLE thread = NULL;
    host_writer *writer = host_write_start(&session->child, line, size + 1, &thread);
    free(line);
    if (!writer) return closed_error(L, session, "codex_session_io");
    ULONGLONG deadline = GetTickCount64() + 5000;
    DWORD wait;
    while ((wait = WaitForSingleObject(thread, 0)) == WAIT_TIMEOUT && remaining(deadline)) {
        host_io read = session_pump(session);
        if (read == HOST_IO || read == HOST_EOF) {
            wait = WAIT_FAILED;
            break;
        }
        if (read == HOST_TIMEOUT) Sleep(1);
    }
    host_io state = host_write_finish(&session->child, writer, thread, wait);
    if (state == HOST_TIMEOUT) return closed_error(L, session, "codex_session_write_timeout");
    if (state != HOST_OK)
        return closed_error(L, session, session->eof ? "codex_session_closed" : "codex_session_io");
    return 0;
}

static int lua_session_read(lua_State *L) {
    codex_session *session = luaL_testudata(L, 1, SESSION_NAME);
    if (!session) return session_error(L, "codex_session_invalid");
    if (!session->child.process) return session_error(L, "codex_session_closed");
    if (!lua_isinteger(L, 2)) return session_error(L, "codex_session_invalid_timeout");
    lua_Integer requested = lua_tointeger(L, 2);
    if (requested < 0 || requested > 10000) return session_error(L, "codex_session_invalid_timeout");
    ULONGLONG deadline = GetTickCount64() + (ULONGLONG)requested;
    bool polled = false;
    for (;;) {
        size_t size = 0;
        char *line = next_line(&session->inbox, &size);
        if (line) {
            if (size > FRAME_LIMIT)
                return closed_error(L, session, "codex_session_frame_too_large");
            if (!json_frame(line, size))
                return closed_error(L, session, "codex_session_invalid_frame");
            lua_pushlstring(L, line, size);
            return 1;
        }
        if (session->inbox.end - session->inbox.start > FRAME_LIMIT + 1)
            return closed_error(L, session, "codex_session_frame_too_large");
        if (session->eof)
            return closed_error(L, session, session->inbox.end > session->inbox.start ?
                                "codex_session_invalid_frame" : "codex_session_closed");
        if (polled && !remaining(deadline)) {
            lua_pushnil(L);
            return 1;
        }
        host_io state = session_pump(session);
        polled = true;
        if (state == HOST_IO) return closed_error(L, session, "codex_session_io");
        if (state == HOST_TIMEOUT && remaining(deadline)) Sleep(1);
    }
}

typedef struct {
    HANDLE input;
    LONG owners;
    LONG canceled;
    DWORD count;
    bool ok;
    wchar_t wide[4096];
} console_read;

typedef struct {
    stream_buffer pending;
    console_read *read;
    HANDLE worker;
    wchar_t high_surrogate;
    bool eof;
} terminal_input;

static void console_release(console_read *read) {
    if (InterlockedDecrement(&read->owners) == 0) free(read);
}

static DWORD WINAPI console_main(LPVOID data) {
    console_read *read = data;
    if (!InterlockedCompareExchange(&read->canceled, 0, 0)) {
        read->ok = ReadConsoleW(read->input, read->wide, sizeof read->wide / sizeof *read->wide,
                                &read->count, NULL) != 0;
    }
    close_handle(&read->input);
    console_release(read);
    return 0;
}

static int terminal_close(lua_State *L) {
    terminal_input *terminal = luaL_testudata(L, 1, TERMINAL_NAME);
    if (!terminal) return 0;
    if (terminal->worker) {
        InterlockedExchange(&terminal->read->canceled, 1);
        ULONGLONG deadline = GetTickCount64() + 25;
        do {
            CancelSynchronousIo(terminal->worker);
        } while (WaitForSingleObject(terminal->worker, 1) == WAIT_TIMEOUT && remaining(deadline));
        close_handle(&terminal->worker);
        console_release(terminal->read);
        terminal->read = NULL;
    }
    release_buffer(&terminal->pending);
    return 0;
}

static host_io terminal_console(terminal_input *terminal, HANDLE input, char *out, size_t *count) {
    if (!terminal->worker) {
        console_read *read = calloc(1, sizeof *read);
        if (!read) return HOST_IO;
        if (!DuplicateHandle(GetCurrentProcess(), input, GetCurrentProcess(), &read->input,
                             0, FALSE, DUPLICATE_SAME_ACCESS)) {
            free(read);
            return HOST_IO;
        }
        read->owners = 2;
        terminal->worker = CreateThread(NULL, 0, console_main, read, 0, NULL);
        if (!terminal->worker) {
            close_handle(&read->input);
            free(read);
            return HOST_IO;
        }
        terminal->read = read;
    }
    DWORD wait = WaitForSingleObject(terminal->worker, 0);
    if (wait == WAIT_TIMEOUT) return HOST_TIMEOUT;
    console_read *read = terminal->read;
    close_handle(&terminal->worker);
    terminal->read = NULL;
    host_io outcome = HOST_EOF;
    if (wait == WAIT_OBJECT_0 && read->ok && read->count) {
        wchar_t combined[4097];
        size_t offset = 0;
        if (terminal->high_surrogate) combined[offset++] = terminal->high_surrogate;
        wmemcpy(combined + offset, read->wide, read->count);
        size_t length = offset + read->count;
        terminal->high_surrogate = 0;
        if (combined[length - 1] >= 0xd800 && combined[length - 1] <= 0xdbff)
            terminal->high_surrogate = combined[--length];
        int bytes = length ? WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, combined,
                                                  (int)length, out, 16388, NULL, NULL) : 0;
        if (bytes > 0 || !length) {
            *count = (size_t)bytes;
            outcome = HOST_OK;
        } else outcome = HOST_IO;
    }
    console_release(read);
    return outcome;
}

static const char terminal_key;

static terminal_input *terminal_state(lua_State *L) {
    lua_rawgetp(L, LUA_REGISTRYINDEX, &terminal_key);
    terminal_input *terminal = lua_touserdata(L, -1);
    if (!terminal) {
        lua_pop(L, 1);
        terminal = lua_newuserdatauv(L, sizeof *terminal, 0);
        memset(terminal, 0, sizeof *terminal);
        luaL_setmetatable(L, TERMINAL_NAME);
        lua_pushvalue(L, -1);
        lua_rawsetp(L, LUA_REGISTRYINDEX, &terminal_key);
    }
    return terminal;
}

static int lua_terminal_read(lua_State *L) {
    terminal_input *terminal = terminal_state(L);
    size_t length = 0;
    char *line = next_line(&terminal->pending, &length);
    if (!line && !terminal->eof) {
        HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
        DWORD mode = 0;
        char bytes[16388];
        size_t used = 0;
        host_io state = HOST_EOF;
        if (GetConsoleMode(input, &mode)) state = terminal_console(terminal, input, bytes, &used);
        else if (GetFileType(input) == FILE_TYPE_PIPE) state = host_pipe_poll(input, bytes, sizeof bytes, &used);
        else if (GetFileType(input) == FILE_TYPE_DISK) {
            DWORD count = 0;
            if (ReadFile(input, bytes, sizeof bytes, &count, NULL) && count) {
                used = count;
                state = HOST_OK;
            }
        }
        if (state == HOST_EOF || state == HOST_IO) terminal->eof = true;
        if (used && !append_bytes(&terminal->pending, bytes, used, TERMINAL_LIMIT * 2u)) {
            release_buffer(&terminal->pending);
            terminal->eof = true;
            return session_error(L, "terminal_input_too_large");
        }
        line = next_line(&terminal->pending, &length);
    }
    if (!line && terminal->pending.end - terminal->pending.start > TERMINAL_LIMIT) {
        release_buffer(&terminal->pending);
        terminal->eof = true;
        return session_error(L, "terminal_input_too_large");
    }
    if (!line) {
        lua_pushnil(L);
        return 1;
    }
    if (length > TERMINAL_LIMIT) return session_error(L, "terminal_input_too_large");
    if (memchr(line, '\0', length) || (length && !MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, line, (int)length, NULL, 0)))
        return session_error(L, "terminal_input_invalid");
    lua_pushlstring(L, line, length);
    return 1;
}

static void session_metatables(lua_State *L) {
    luaL_newmetatable(L, SESSION_NAME);
    lua_pushcfunction(L, lua_session_close);
    lua_setfield(L, -2, "__gc");
    lua_pop(L, 1);
    luaL_newmetatable(L, TERMINAL_NAME);
    lua_pushcfunction(L, terminal_close);
    lua_setfield(L, -2, "__gc");
    lua_pop(L, 1);
}

#else

static int session_unsupported(lua_State *L) { return session_error(L, "codex_host_unsupported"); }
static int lua_terminal_read(lua_State *L) { lua_pushnil(L); return 1; }

#define lua_session_open session_unsupported
#define lua_session_read session_unsupported
#define lua_session_write session_unsupported
#define lua_session_close session_unsupported

static void session_metatables(lua_State *L) { (void)L; }

#endif

void hj_register_session(lua_State *L) {
    session_metatables(L);
    const luaL_Reg functions[] = {
        {"session_open", lua_session_open}, {"session_read", lua_session_read},
        {"session_write", lua_session_write}, {"session_close", lua_session_close},
        {"terminal_read", lua_terminal_read}, {"emit", lua_emit}, {NULL, NULL},
    };
    luaL_setfuncs(L, functions, 0);
}