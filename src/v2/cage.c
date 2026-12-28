/* One local, single-use Cage channel in a newly created shared directory.
   A zero-byte .ready commits one closed, single-line .data file. */
#ifdef HJPOST_CAGE_GUEST
#define _GNU_SOURCE
#endif
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CAGE_HOST "hjpost-cage-v1.host"
#define CAGE_GUEST "hjpost-cage-v1.guest"
#define CAGE_CLI "hjpost-cage-v1.cli"
#define CAGE_HOST_END "hjpost-cage-v1.host-closed"
#define CAGE_GUEST_END "hjpost-cage-v1.guest-closed"
#define CAGE_LINE_LIMIT (1024u * 1024u)
#define CAGE_STDIN_LIMIT (CAGE_LINE_LIMIT + 2u)
#define CAGE_SEQ_LIMIT 1000000u

#if defined(HJPOST_CAGE_GUEST) || defined(_WIN32)

enum file_state { FILE_BAD = -1, FILE_ABSENT, FILE_READY, FILE_BUSY, FILE_OVERSIZE };

static void frame_name(char result[24], char channel, unsigned seq, const char *kind) {
    (void)snprintf(result, 24, "%c-%08x.%s", channel, seq, kind);
}

static bool utf8_valid(const unsigned char *start, size_t length) {
    for (size_t i = 0; i < length;) {
        unsigned lead = start[i++];
        if (lead < 128) continue;
        if (lead < 0xc2 || lead > 0xf4) return false;
        unsigned tail = lead < 0xe0 ? 1u : lead < 0xf0 ? 2u : 3u;
        if (tail > length - i) return false;
        unsigned next = start[i];
        if ((lead == 0xe0 && next < 0xa0) || (lead == 0xed && next > 0x9f) ||
            (lead == 0xf0 && next < 0x90) || (lead == 0xf4 && next > 0x8f)) return false;
        while (tail--) if ((start[i++] & 0xc0u) != 0x80u) return false;
    }
    return true;
}

typedef struct {
    const unsigned char *at, *end;
} json_input;

static void whitespace(json_input *input) {
    while (input->at < input->end && (*input->at == ' ' || *input->at == '\t'))
        input->at++;
}

static bool take_char(json_input *input, unsigned c) {
    if (input->at == input->end || *input->at != c) return false;
    input->at++;
    return true;
}

static bool four_hex(json_input *input, unsigned *value) {
    if (input->end - input->at < 4) return false;
    *value = 0;
    for (unsigned i = 0; i < 4; i++) {
        unsigned c = *input->at++;
        unsigned n;
        if (c >= '0' && c <= '9') n = c - '0';
        else if (c >= 'a' && c <= 'f') n = c - 'a' + 10;
        else if (c >= 'A' && c <= 'F') n = c - 'A' + 10;
        else return false;
        *value = *value * 16 + n;
    }
    return true;
}

static bool json_string(json_input *input) {
    if (!take_char(input, '"')) return false;
    while (input->at < input->end) {
        unsigned c = *input->at++;
        if (c == '"') return true;
        if (c < 32) return false;
        if (c != '\\') continue;
        if (input->at == input->end) return false;
        c = *input->at++;
        if (c != 'u') {
            if (!c || !strchr("\"\\/bfnrt", (int)c)) return false;
            continue;
        }
        unsigned scalar;
        if (!four_hex(input, &scalar)) return false;
        if (scalar >= 0xdc00 && scalar <= 0xdfff) return false;
        if (scalar >= 0xd800 && scalar <= 0xdbff) {
            if (!take_char(input, '\\') || !take_char(input, 'u') ||
                !four_hex(input, &scalar) || scalar < 0xdc00 || scalar > 0xdfff)
                return false;
        }
    }
    return false;
}

static bool consume_digits(json_input *input) {
    const unsigned char *first = input->at;
    while (input->at < input->end && *input->at >= '0' && *input->at <= '9')
        input->at++;
    return input->at != first;
}

static bool json_number(json_input *input) {
    (void)take_char(input, '-');
    if (!take_char(input, '0') && !consume_digits(input)) return false;
    if (take_char(input, '.') && !consume_digits(input)) return false;
    if (take_char(input, 'e') || take_char(input, 'E')) {
        if (!take_char(input, '+')) (void)take_char(input, '-');
        if (!consume_digits(input)) return false;
    }
    return true;
}

static bool json_value(json_input *input, unsigned depth) {
    if (depth > 64 || input->at == input->end) return false;
    unsigned opening = *input->at;
    if (opening == '{' || opening == '[') {
        unsigned closing = opening == '{' ? '}' : ']';
        input->at++;
        whitespace(input);
        if (take_char(input, closing)) return true;
        for (;;) {
            if (opening == '{') {
                if (!json_string(input)) return false;
                whitespace(input);
                if (!take_char(input, ':')) return false;
                whitespace(input);
            }
            if (!json_value(input, depth + 1)) return false;
            whitespace(input);
            if (take_char(input, closing)) return true;
            if (!take_char(input, ',')) return false;
            whitespace(input);
        }
    }
    if (opening == '"') return json_string(input);
    const char *literal = opening == 't' ? "true" : opening == 'f' ? "false" :
                          opening == 'n' ? "null" : NULL;
    if (!literal) return json_number(input);
    size_t length = strlen(literal);
    if ((size_t)(input->end - input->at) < length || memcmp(input->at, literal, length))
        return false;
    input->at += length;
    return true;
}

static bool valid_frame(const char *line, size_t length) {
    if (!line || !length || length > CAGE_LINE_LIMIT ||
        memchr(line, '\r', length) || memchr(line, '\n', length)) return false;
    const unsigned char *bytes = (const unsigned char *)line;
    if (!utf8_valid(bytes, length)) return false;
    json_input input = {bytes, bytes + length};
    whitespace(&input);
    if (input.at == input.end || *input.at != '{' || !json_value(&input, 0)) return false;
    whitespace(&input);
    return input.at == input.end;
}

#endif

#if defined(_WIN32) && !defined(HJPOST_CAGE_GUEST)

#include <lua.h>
#include <lauxlib.h>
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

#define CAGE_METATABLE "hjpost.cage.channel"
#define MAX_DIRECTORY 4096
#define MAX_ANCESTORS 256

typedef struct {
    wchar_t path[MAX_DIRECTORY];
    HANDLE ancestors[MAX_ANCESTORS];
    size_t num_ancestors;
    HANDLE pending_data, pending_ready;
    char *buffer;
    unsigned incoming, outgoing, pending;
    bool active, eof;
} cage;

static int cage_error(lua_State *L, const char *code) {
    lua_pushstring(L, code);
    return lua_error(L);
}

static bool info_by_handle(HANDLE file, BY_HANDLE_FILE_INFORMATION *info) {
    return GetFileInformationByHandle(file, info) &&
           !(info->dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT);
}

static bool regular_file(HANDLE file, BY_HANDLE_FILE_INFORMATION *info) {
    return info_by_handle(file, info) && !(info->dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) &&
           info->nNumberOfLinks == 1;
}

static bool keep_directory(cage *state, const wchar_t *path) {
    if (state->num_ancestors == MAX_ANCESTORS) return false;
    HANDLE directory = CreateFileW(path, FILE_READ_ATTRIBUTES, FILE_SHARE_READ, NULL,
                                   OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS |
                                   FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (directory == INVALID_HANDLE_VALUE) return false;
    BY_HANDLE_FILE_INFORMATION info;
    if (!info_by_handle(directory, &info) || !(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) {
        CloseHandle(directory);
        return false;
    }
    state->ancestors[state->num_ancestors++] = directory;
    return true;
}

static const char *new_directory(cage *state, const char *path, size_t length) {
    if (!path || length < 4 || length > MAX_DIRECTORY * 3u || memchr(path, '\0', length))
        return "cage_invalid_directory";
    wchar_t *wide = state->path;
    memcpy(wide, L"\\\\?\\", 4 * sizeof *wide);
    int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, (int)length,
                                   wide + 4, MAX_DIRECTORY - 64);
    if (size < 4) return "cage_invalid_directory";
    size_t end = (size_t)size + 4;
    wide[end] = L'\0';
    wchar_t drive = wide[4];
    if (!((drive >= L'A' && drive <= L'Z') || (drive >= L'a' && drive <= L'z')) ||
        wide[5] != L':' || (wide[6] != L'\\' && wide[6] != L'/'))
        return "cage_invalid_directory";
    for (size_t i = 6; i < end; i++) {
        if (wide[i] == L'/') wide[i] = L'\\';
        if (wide[i] < L' ' || wcschr(L":*?\"<>|", wide[i])) return "cage_invalid_directory";
    }
    wchar_t root[] = {drive, L':', L'\\', 0};
    if (GetDriveTypeW(root) != DRIVE_FIXED) return "cage_invalid_directory";
    for (size_t first = 7, i = 7; i <= end; i++) {
        if (wide[i] != L'\\' && i != end) continue;
        if (i == first || wide[i - 1] == L'.' || wide[i - 1] == L' ')
            return "cage_invalid_directory";
        first = i + 1;
    }

    wchar_t saved = wide[7];
    wide[7] = 0;
    bool safe = keep_directory(state, wide);
    wide[7] = saved;
    if (!safe) return "cage_unsafe_directory";
    for (size_t i = 7; i < end; i++) {
        if (wide[i] != L'\\') continue;
        wide[i] = 0;
        safe = keep_directory(state, wide);
        wide[i] = L'\\';
        if (!safe) return "cage_unsafe_directory";
    }
    if (!CreateDirectoryW(wide, NULL)) {
        DWORD error = GetLastError();
        return error == ERROR_ALREADY_EXISTS || error == ERROR_FILE_EXISTS ?
               "cage_directory_exists" : "cage_directory_unavailable";
    }
    return keep_directory(state, wide) ? NULL : "cage_unsafe_directory";
}

static void entry_path(const cage *state, const char *file, wchar_t path[MAX_DIRECTORY]) {
    size_t position = wcslen(state->path);
    wmemcpy(path, state->path, position);
    path[position++] = L'\\';
    while (*file) path[position++] = (wchar_t)(unsigned char)*file++;
    path[position] = 0;
}

static enum file_state open_slot(cage *state, const char *name, DWORD access, HANDLE *slot,
                                 size_t *length) {
    wchar_t path[MAX_DIRECTORY];
    entry_path(state, name, path);
    *slot = CreateFileW(path, access, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                        FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (*slot == INVALID_HANDLE_VALUE) {
        DWORD error = GetLastError();
        if (error == ERROR_FILE_NOT_FOUND) return FILE_ABSENT;
        if (error == ERROR_SHARING_VIOLATION || error == ERROR_LOCK_VIOLATION) return FILE_BUSY;
        return FILE_BAD;
    }
    BY_HANDLE_FILE_INFORMATION info;
    if (!regular_file(*slot, &info)) {
        CloseHandle(*slot);
        *slot = INVALID_HANDLE_VALUE;
        return FILE_BAD;
    }
    if (info.nFileSizeHigh || info.nFileSizeLow > CAGE_LINE_LIMIT + 1u) {
        CloseHandle(*slot);
        *slot = INVALID_HANDLE_VALUE;
        return FILE_OVERSIZE;
    }
    *length = (size_t)info.nFileSizeLow;
    return FILE_READY;
}

static bool remove_slot(HANDLE file) {
    FILE_DISPOSITION_INFO info = {TRUE};
    return SetFileInformationByHandle(file, FileDispositionInfo, &info, sizeof info) != 0;
}

static HANDLE create_open_slot(cage *state, const char *name, const char *data, size_t size) {
    wchar_t path[MAX_DIRECTORY];
    entry_path(state, name, path);
    HANDLE file = CreateFileW(path, GENERIC_WRITE | DELETE, FILE_SHARE_READ, NULL, CREATE_NEW,
                              FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (file == INVALID_HANDLE_VALUE) return NULL;
    DWORD written = 0;
    bool ok = !size || (WriteFile(file, data, (DWORD)size, &written, NULL) &&
                         written == size && FlushFileBuffers(file));
    if (!ok) {
        (void)remove_slot(file);
        CloseHandle(file);
        return NULL;
    }
    return file;
}

static bool create_slot(cage *state, const char *name, const char *data, size_t size) {
    HANDLE file = create_open_slot(state, name, data, size);
    return file && CloseHandle(file);
}

static enum file_state marker(cage *state, const char *name) {
    HANDLE file;
    size_t length;
    enum file_state result = open_slot(state, name, FILE_READ_ATTRIBUTES, &file, &length);
    if (result == FILE_OVERSIZE) return FILE_BAD;
    if (result != FILE_READY) return result;
    CloseHandle(file);
    return length == 0 ? FILE_READY : FILE_BAD;
}

static void release_pending(cage *state) {
    if (state->pending_data) CloseHandle(state->pending_data);
    if (state->pending_ready) CloseHandle(state->pending_ready);
    state->pending_data = state->pending_ready = NULL;
    state->pending = 0;
}

static enum file_state reap_output(cage *state) {
    if (!state->pending) return FILE_READY;
    char ack[24];
    frame_name(ack, 'h', state->pending, "ack");
    HANDLE confirmation;
    size_t size;
    enum file_state received = open_slot(state, ack, FILE_READ_ATTRIBUTES | DELETE, &confirmation, &size);
    if (received != FILE_READY) return received == FILE_OVERSIZE ? FILE_BAD : received;
    if (size) {
        CloseHandle(confirmation);
        return FILE_BAD;
    }
    /* The data and commit handles are those acquired at exclusive creation. */
    bool consumed = remove_slot(state->pending_data) && remove_slot(state->pending_ready) &&
                    remove_slot(confirmation);
    release_pending(state);
    CloseHandle(confirmation);
    return consumed ? FILE_READY : FILE_BAD;
}

static const char *consume_input(cage *state, size_t *read_length, bool *busy) {
    *read_length = 0;
    *busy = false;
    char ready[24], data[24];
    frame_name(ready, 'g', state->incoming, "ready");
    frame_name(data, 'g', state->incoming, "data");
    HANDLE commit, frame;
    size_t size;
    enum file_state opened = open_slot(state, ready, FILE_READ_ATTRIBUTES | DELETE, &commit, &size);
    if (opened == FILE_ABSENT || opened == FILE_BUSY) {
        *busy = opened == FILE_BUSY;
        return NULL;
    }
    if (opened != FILE_READY) return "cage_transport_error";
    const char *error = "cage_transport_error";
    enum file_state datum = !size ? open_slot(state, data, GENERIC_READ | DELETE, &frame, &size) : FILE_BAD;
    if (datum == FILE_BUSY) {
        *busy = true;
        error = NULL;
    }
    if (datum == FILE_OVERSIZE) error = "mcp_input_too_large";
    if (datum == FILE_READY) {
        DWORD got = 0;
        if (size && ReadFile(frame, state->buffer, (DWORD)size, &got, NULL) && got == size) {
            if (state->buffer[size - 1] == '\n' && valid_frame(state->buffer, size - 1)) {
                if (remove_slot(frame) && remove_slot(commit)) {
                    state->incoming++;
                    *read_length = size - 1;
                    error = NULL;
                }
            } else error = "mcp_input_invalid";
        } else if (!size) error = "mcp_input_invalid";
        CloseHandle(frame);
    }
    CloseHandle(commit);
    return error;
}

static int cage_gc(lua_State *L) {
    cage *state = luaL_testudata(L, 1, CAGE_METATABLE);
    if (!state) return 0;
    if (state->active) {
        (void)create_slot(state, CAGE_HOST_END, NULL, 0);
        ULONGLONG deadline = GetTickCount64() + 2000;
        while (state->pending) {
            enum file_state status = reap_output(state);
            if (status == FILE_READY || status == FILE_BAD || GetTickCount64() >= deadline) break;
            Sleep(10);
        }
        state->active = false;
    }
    release_pending(state);
    while (state->num_ancestors) CloseHandle(state->ancestors[--state->num_ancestors]);
    free(state->buffer);
    state->buffer = NULL;
    return 0;
}

static int cage_read(lua_State *L) {
    cage *state = lua_touserdata(L, lua_upvalueindex(1));
    if (!lua_isinteger(L, 1)) return cage_error(L, "cage_invalid_timeout");
    lua_Integer timeout = lua_tointeger(L, 1);
    if (timeout < 0 || timeout > 10000) return cage_error(L, "cage_invalid_timeout");
    ULONGLONG deadline = GetTickCount64() + (ULONGLONG)timeout;
    while (!state->eof) {
        if (reap_output(state) == FILE_BAD) return cage_error(L, "cage_transport_error");
        if (state->incoming > CAGE_SEQ_LIMIT) return cage_error(L, "cage_sequence_limit");
        enum file_state connected = marker(state, CAGE_GUEST);
        if (connected == FILE_BAD) return cage_error(L, "cage_transport_error");
        if (connected == FILE_READY) {
            size_t length;
            bool busy;
            const char *error = consume_input(state, &length, &busy);
            if (error) return cage_error(L, error);
            if (length) {
                lua_pushlstring(L, state->buffer, length);
                return 1;
            }
            enum file_state closed = marker(state, CAGE_GUEST_END);
            if (closed == FILE_BAD) return cage_error(L, "cage_transport_error");
            if (closed == FILE_READY) {
                /* The last commit precedes EOF. Recheck it after seeing the marker. */
                error = consume_input(state, &length, &busy);
                if (error) return cage_error(L, error);
                if (length) {
                    lua_pushlstring(L, state->buffer, length);
                    return 1;
                }
                if (!busy) {
                    state->eof = true;
                    break;
                }
            }
        }
        if (GetTickCount64() >= deadline) break;
        Sleep(10);
    }
    lua_pushnil(L);
    lua_pushstring(L, state->eof ? "eof" : "idle");
    return 2;
}

static int cage_emit(lua_State *L) {
    cage *state = lua_touserdata(L, lua_upvalueindex(1));
    size_t size = 0;
    const char *line = lua_type(L, 1) == LUA_TSTRING ? lua_tolstring(L, 1, &size) : NULL;
    if (!valid_frame(line, size)) return cage_error(L, "cage_invalid_frame");
    if (state->outgoing > CAGE_SEQ_LIMIT) return cage_error(L, "cage_sequence_limit");
    ULONGLONG deadline = GetTickCount64() + 5000;
    while (state->pending) {
        enum file_state status = reap_output(state);
        if (status == FILE_BAD) return cage_error(L, "cage_transport_error");
        if (status == FILE_READY) break;
        if (GetTickCount64() >= deadline) return cage_error(L, "cage_write_timeout");
        Sleep(10);
    }
    char ready[24], data[24];
    frame_name(ready, 'h', state->outgoing, "ready");
    frame_name(data, 'h', state->outgoing, "data");
    memcpy(state->buffer, line, size);
    state->buffer[size] = '\n';
    state->pending_data = create_open_slot(state, data, state->buffer, size + 1);
    if (!state->pending_data)
        return cage_error(L, "cage_transport_error");
    state->pending_ready = create_open_slot(state, ready, NULL, 0);
    if (!state->pending_ready) {
        (void)remove_slot(state->pending_data);
        release_pending(state);
        return cage_error(L, "cage_transport_error");
    }
    state->pending = state->outgoing++;
    return 0;
}

static int cage_open(lua_State *L) {
    const bool cli = lua_isboolean(L, 2) && lua_toboolean(L, 2);
    size_t length = 0;
    const char *path = lua_type(L, 1) == LUA_TSTRING ? lua_tolstring(L, 1, &length) : NULL;
    cage *state = lua_newuserdatauv(L, sizeof *state, 0);
    memset(state, 0, sizeof *state);
    luaL_setmetatable(L, CAGE_METATABLE);
    int resource = lua_gettop(L);
    const char *error = new_directory(state, path, length);
    if (error) return cage_error(L, error);
    state->buffer = malloc(CAGE_LINE_LIMIT + 1u);
    if (!state->buffer || !create_slot(state, CAGE_HOST, NULL, 0) ||
        (cli && !create_slot(state, CAGE_CLI, NULL, 0)))
        return cage_error(L, "cage_transport_error");
    state->incoming = state->outgoing = 1;
    state->active = true;
    lua_pushvalue(L, resource);
    lua_pushcclosure(L, cage_read, 1);
    lua_pushvalue(L, resource);
    lua_pushcclosure(L, cage_emit, 1);
    return 2;
}

void hj_register_cage(lua_State *L) {
    luaL_newmetatable(L, CAGE_METATABLE);
    lua_pushcfunction(L, cage_gc);
    lua_setfield(L, -2, "__gc");
    lua_pop(L, 1);
    lua_pushcfunction(L, cage_open);
    lua_setfield(L, -2, "cage_open");
}

#endif

#ifdef HJPOST_CAGE_GUEST

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t stopping;

static void on_signal(int number) {
    (void)number;
    stopping = 1;
}

static uint64_t now_ms(void) {
    struct timespec now = {0};
    (void)clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000u + (uint64_t)now.tv_nsec / 1000000u;
}

static int secure_folder(const char *name) {
    if (!name || name[0] != '/' || !name[1]) return -1;
    size_t length = strlen(name);
    if (length > 4096 || !utf8_valid((const unsigned char *)name, length)) return -1;
    char *path = strdup(name + 1);
    if (!path) return -1;
    int directory = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    char *component = path;
    while (directory >= 0) {
        char *next = strchr(component, '/');
        if (next) *next++ = 0;
        int child = -1;
        if (*component && strcmp(component, ".") && strcmp(component, ".."))
            child = openat(directory, component, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(directory);
        directory = child;
        if (!next) break;
        component = next;
    }
    free(path);
    return directory;
}
/* Shared Cage paths can retain a failed name lookup after the host creates it.
   Open a fresh directory stream, anchored to the already verified directory. */
static enum file_state visible_entry(int directory, const char *name) {
    int scan = openat(directory, ".", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (scan < 0) return FILE_BAD;
    DIR *entries = fdopendir(scan);
    if (!entries) {
        close(scan);
        return FILE_BAD;
    }
    enum file_state state = FILE_ABSENT;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(entries);
        if (!entry) {
            if (errno) state = FILE_BAD;
            break;
        }
        if (strcmp(entry->d_name, name) == 0) {
            state = FILE_READY;
            break;
        }
    }
    return closedir(entries) == 0 ? state : FILE_BAD;
}

static enum file_state read_entry(int directory, const char *name, int *file, size_t *length) {
    enum file_state state = visible_entry(directory, name);
    if (state != FILE_READY) return state;
    *file = openat(directory, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (*file < 0) return errno == ENOENT ? FILE_ABSENT : FILE_BAD;
    struct stat info;
    if (fstat(*file, &info)) {
        int error = errno;
        close(*file);
        return error == ENOENT ? FILE_ABSENT : FILE_BAD;
    }
    /* The receiver may unlink a consumed marker after we open it. */
    if (S_ISREG(info.st_mode) && info.st_nlink == 0) {
        close(*file);
        return FILE_ABSENT;
    }
    if (!S_ISREG(info.st_mode) || info.st_nlink != 1 ||
        info.st_size < 0 || info.st_size > (off_t)CAGE_LINE_LIMIT + 1) {
        close(*file);
        return FILE_BAD;
    }
    *length = (size_t)info.st_size;
    return FILE_READY;
}

static enum file_state guest_marker(int directory, const char *name) {
    size_t length;
    int file;
    enum file_state result = read_entry(directory, name, &file, &length);
    if (result != FILE_READY) return result;
    close(file);
    return length == 0 ? FILE_READY : FILE_BAD;
}

static enum file_state guest_pending_marker(int directory, const char *name) {
    enum file_state state = guest_marker(directory, name);
    /* A host deletion can also make the open fail before fstat. */
    if (state == FILE_BAD && visible_entry(directory, name) == FILE_ABSENT)
        return FILE_ABSENT;
    return state;
}

static bool make_entry(int directory, const char *name, const char *data, size_t length) {
    int file = openat(directory, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (file < 0) return false;
    size_t written = 0;
    while (written < length) {
        ssize_t count = write(file, data + written, length - written);
        if (count < 0 && errno == EINTR && !stopping) continue;
        if (count <= 0) break;
        written += (size_t)count;
    }
    bool ok = written == length && (!length || fsync(file) == 0);
    return close(file) == 0 && ok;
}

static enum file_state read_host_frame(int directory, unsigned seq, char *buffer, size_t *length) {
    char ready[24], data[24];
    frame_name(ready, 'h', seq, "ready");
    frame_name(data, 'h', seq, "data");
    enum file_state state = guest_marker(directory, ready);
    if (state != FILE_READY) return state;
    int file;
    size_t size;
    if (read_entry(directory, data, &file, &size) != FILE_READY) return FILE_BAD;
    size_t read_size = 0;
    while (read_size < size) {
        ssize_t count = read(file, buffer + read_size, size - read_size);
        if (count < 0 && errno == EINTR && !stopping) continue;
        if (count <= 0) break;
        read_size += (size_t)count;
    }
    close(file);
    if (read_size != size || !size || buffer[size - 1] != '\n' || !valid_frame(buffer, size - 1))
        return FILE_BAD;
    *length = size;
    return FILE_READY;
}

typedef struct {
    char *input, *output;
    size_t in_size, out_size, out_offset;
    unsigned sent, received;
    uint64_t send_deadline, output_deadline, close_deadline;
    bool stdin_eof, sent_eof;
} guest;

static const char *send_input(int directory, guest *state) {
    const char *newline = memchr(state->input, '\n', state->in_size);
    if (!newline) {
        if (state->in_size >= CAGE_STDIN_LIMIT ||
            (state->in_size == CAGE_LINE_LIMIT + 1u && state->input[state->in_size - 1] != '\r') ||
            (state->stdin_eof && state->in_size))
            return "cage_invalid_frame";
        return NULL;
    }
    if (state->sent >= CAGE_SEQ_LIMIT) return "cage_sequence_limit";
    if (state->sent) {
        char previous[24];
        frame_name(previous, 'g', state->sent, "ready");
        enum file_state pending = guest_pending_marker(directory, previous);
        if (pending == FILE_BAD) return "cage_transport_error";
        if (pending == FILE_READY) {
            if (!state->send_deadline) state->send_deadline = now_ms() + 5000;
            if (now_ms() >= state->send_deadline) return "cage_write_timeout";
            return NULL;
        }
    }
    state->send_deadline = 0;
    size_t position = (size_t)(newline - state->input), size = position;
    if (size && state->input[size - 1] == '\r') size--;
    if (!valid_frame(state->input, size)) return "cage_invalid_frame";
    state->input[size] = '\n';
    char ready[24], data[24];
    frame_name(ready, 'g', state->sent + 1, "ready");
    frame_name(data, 'g', state->sent + 1, "data");
    if (!make_entry(directory, data, state->input, size + 1) ||
        !make_entry(directory, ready, NULL, 0)) return "cage_transport_error";
    state->sent++;
    state->in_size -= position + 1;
    memmove(state->input, newline + 1, state->in_size);
    return NULL;
}

static const char *run_guest(int directory, guest *state) {
    while (!stopping) {
        const char *error = send_input(directory, state);
        if (error) return error;
        if (state->stdin_eof && !state->in_size && !state->sent_eof) {
            if (!make_entry(directory, CAGE_GUEST_END, NULL, 0)) return "cage_transport_error";
            state->sent_eof = true;
            state->close_deadline = now_ms() + 15000;
        }

        if (!state->out_size) {
            if (state->received >= CAGE_SEQ_LIMIT) return "cage_sequence_limit";
            enum file_state frame = read_host_frame(directory, state->received + 1, state->output,
                                                     &state->out_size);
            if (frame == FILE_ABSENT) {
                enum file_state closed = guest_marker(directory, CAGE_HOST_END);
                if (closed == FILE_BAD) return "cage_transport_error";
                if (closed == FILE_READY) {
                    frame = read_host_frame(directory, state->received + 1, state->output,
                                            &state->out_size);
                    if (frame == FILE_ABSENT) {
                        char last[24];
                        frame_name(last, 'g', state->sent, "ready");
                        enum file_state pending = state->sent ? guest_pending_marker(directory, last) : FILE_ABSENT;
                        if (pending == FILE_BAD) return "cage_transport_error";
                        return state->in_size || pending == FILE_READY ? "cage_peer_closed" : NULL;
                    }
                }
            }
            if (frame == FILE_BAD) return "cage_invalid_frame";
            if (frame == FILE_READY) state->output_deadline = now_ms() + 5000;
        }

        if (state->sent_eof && now_ms() >= state->close_deadline) return "cage_peer_timeout";
        if (state->out_size && now_ms() >= state->output_deadline) return "cage_write_timeout";
        bool read_input = !state->stdin_eof && state->in_size < CAGE_STDIN_LIMIT;
        struct pollfd pipes[] = {
            {read_input ? STDIN_FILENO : -1, POLLIN, 0},
            {state->out_size ? STDOUT_FILENO : -1, POLLOUT, 0},
        };
        int result = poll(pipes, 2, 20);
        if (result < 0) {
            if (errno == EINTR) continue;
            return "cage_transport_error";
        }
        if (pipes[0].revents & (POLLERR | POLLNVAL)) return "cage_stdin_error";
        if (pipes[1].revents & (POLLERR | POLLHUP | POLLNVAL)) return "cage_stdout_error";
        if (pipes[0].revents & (POLLIN | POLLHUP)) {
            ssize_t count = read(STDIN_FILENO, state->input + state->in_size,
                                 CAGE_STDIN_LIMIT - state->in_size);
            if (count > 0) state->in_size += (size_t)count;
            else if (!count) state->stdin_eof = true;
            else if (errno != EINTR && errno != EAGAIN) return "cage_stdin_error";
        }
        if (pipes[1].revents & POLLOUT) {
            size_t size = state->out_size - state->out_offset;
            if (size > 4096) size = 4096;
            ssize_t count = write(STDOUT_FILENO, state->output + state->out_offset, size);
            if (count < 0 && errno != EINTR && errno != EAGAIN) return "cage_stdout_error";
            if (count > 0) state->out_offset += (size_t)count;
            if (state->out_offset == state->out_size) {
                char ack[24];
                frame_name(ack, 'h', state->received + 1, "ack");
                if (!make_entry(directory, ack, NULL, 0)) return "cage_transport_error";
                state->received++;
                state->out_offset = state->out_size = 0;
            }
        }
    }
    return NULL;
}

/* A CLI channel belongs to one trusted, isolated shared project. Each
 * invocation is a short-lived process. Exclusive per-sequence slots prevent
 * a stale client from overwriting, replaying or taking a previous response.
 * Only empty sequencing markers remain after an acknowledged exchange. */
static unsigned next_cli_slot(int directory) {
    int fd = openat(directory, ".", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return 0;
    DIR *entries = fdopendir(fd);
    if (!entries) { close(fd); return 0; }
    unsigned latest = 0;
    bool valid = true;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(entries);
        if (!entry) { valid = errno == 0; break; }
        const char *name = entry->d_name;
        if (strncmp(name, "q-", 2)) continue;
        unsigned number;
        if (sscanf(name, "q-%8x", &number) != 1 || !number || number > CAGE_SEQ_LIMIT) {
            valid = false;
            break;
        }
        char done[24], lock[24];
        frame_name(done, 'q', number, "done");
        frame_name(lock, 'q', number, "lock");
        if (!strcmp(name, done)) {
            if (number > latest) latest = number;
        } else if (strcmp(name, lock)) {
            valid = false;
            break;
        }
    }
    if (closedir(entries) || !valid || latest >= CAGE_SEQ_LIMIT) return 0;
    if (latest) {
        char done[24];
        frame_name(done, 'q', latest, "done");
        if (guest_marker(directory, done) != FILE_READY) return 0;
    }
    return latest + 1;
}

static size_t cli_request(char *frame, int argc, char **argv) {
    if (argc < 2 || argc > 5) return 0;
    size_t used = 0;
    const char start[] = "{\"argv\":[";
    memcpy(frame, start, sizeof(start) - 1);
    used = sizeof(start) - 1;
    for (int i = 1; i < argc; ++i) {
        size_t n = strlen(argv[i]);
        const unsigned char *s = (const unsigned char *)argv[i];
        if (!n || n > 8192 || !utf8_valid(s, n) || used + 6*n + 6 > CAGE_LINE_LIMIT) return 0;
        if (i != 1) frame[used++] = ',';
        frame[used++] = '"';
        for (size_t j = 0; j < n; ++j) {
            if (s[j] < 32) {
                static const char hex[] = "0123456789abcdef";
                memcpy(frame + used, "\\u00", 4);
                used += 4;
                frame[used++] = hex[s[j] >> 4];
                frame[used++] = hex[s[j] & 15];
            } else {
                if (s[j] == '"' || s[j] == '\\') frame[used++] = '\\';
                frame[used++] = (char)s[j];
            }
        }
        frame[used++] = '"';
    }
    memcpy(frame + used, "]}\n", 3);
    return used + 3;
}

static const char *cli_exchange(int directory, char *frame, size_t size, bool *accepted) {
    if (guest_marker(directory, CAGE_HOST) != FILE_READY ||
        guest_marker(directory, CAGE_CLI) != FILE_READY ||
        guest_marker(directory, CAGE_HOST_END) != FILE_ABSENT ||
        guest_marker(directory, CAGE_GUEST_END) != FILE_ABSENT) return "cage_channel_unavailable";
    unsigned seq = next_cli_slot(directory);
    if (!seq) return "cage_channel_unavailable";
    char lock[24], data[24], ready[24], ack[24], done[24];
    frame_name(lock, 'q', seq, "lock");
    frame_name(done, 'q', seq, "done");
    frame_name(data, 'g', seq, "data");
    frame_name(ready, 'g', seq, "ready");
    frame_name(ack, 'h', seq, "ack");
    if (!make_entry(directory, lock, NULL, 0)) return "cage_cli_busy_or_interrupted";
    if (seq == 1 && !make_entry(directory, CAGE_GUEST, NULL, 0)) return "cage_channel_unavailable";
    if (!make_entry(directory, data, frame, size) || !make_entry(directory, ready, NULL, 0))
        return "cage_transport_error";
    uint64_t deadline = now_ms() + 30000;
    for (;;) {
        size_t count;
        enum file_state status = read_host_frame(directory, seq, frame, &count);
        if (status == FILE_READY) {
            const char success[] = "{\"ok\":true";
            const char error[] = "{\"ok\":false,";
            *accepted = count > sizeof(success) &&
                !memcmp(frame, success, sizeof(success)-1) &&
                (frame[sizeof(success)-1] == ',' || frame[sizeof(success)-1] == '}');
            if (!*accepted && (count <= sizeof(error) || memcmp(frame, error, sizeof(error)-1)))
                return "cage_invalid_response";
            if (!make_entry(directory, ack, NULL, 0) || !make_entry(directory, done, NULL, 0))
                return "cage_outcome_unknown";
            if (fwrite(frame, 1, count, stdout) != count || fflush(stdout)) return "cage_stdout_error";
            return NULL;
        }
        if (status != FILE_ABSENT || now_ms() >= deadline) return "cage_outcome_unknown";
        if (guest_marker(directory, CAGE_HOST_END) != FILE_ABSENT &&
            guest_marker(directory, ready) != FILE_READY) {
            char response[24];
            frame_name(response, 'h', seq, "ready");
            if (guest_marker(directory, response) != FILE_READY) return "cage_outcome_unknown";
        }
        (void)poll(NULL, 0, 20);
    }
}

static int run_cli_client(const char *path, int argc, char **argv) {
    int directory = secure_folder(path);
    char *frame = malloc(CAGE_LINE_LIMIT + 1u);
    size_t size = frame ? cli_request(frame, argc, argv) : 0;
    bool accepted = false;
    const char *error = directory < 0 ? "cage_invalid_directory" : !size ? "cage_invalid_arguments" :
                        cli_exchange(directory, frame, size, &accepted);
    free(frame);
    if (directory >= 0) close(directory);
    if (error) {
        (void)printf("{\"ok\":false,\"error\":\"%s\"}\n", error);
        return 1;
    }
    return accepted ? 0 : 1;
}

static int report_guest(const char *error) {
    if (!error) return 0;
    (void)fprintf(stderr, "%s\n", error);
    return 1;
}

int main(int argc, char **argv) {
    const char *cli_channel = getenv("HJPOST_CAGE_CLI");
    if (cli_channel) return run_cli_client(cli_channel, argc, argv);
    if (argc != 2) return report_guest("cage_invalid_arguments");
    int directory = secure_folder(argv[1]);
    if (directory < 0) return report_guest("cage_invalid_directory");
    if (guest_marker(directory, CAGE_HOST) != FILE_READY ||
        guest_marker(directory, CAGE_CLI) != FILE_ABSENT ||
        guest_marker(directory, CAGE_HOST_END) != FILE_ABSENT ||
        !make_entry(directory, CAGE_GUEST, NULL, 0)) {
        close(directory);
        return report_guest("cage_channel_unavailable");
    }
    struct sigaction action = {0};
    action.sa_handler = on_signal;
    sigemptyset(&action.sa_mask);
    (void)sigaction(SIGTERM, &action, NULL);
    (void)sigaction(SIGINT, &action, NULL);
    action.sa_handler = SIG_IGN;
    (void)sigaction(SIGPIPE, &action, NULL);
    guest state = {0};
    state.input = malloc(CAGE_STDIN_LIMIT);
    state.output = malloc(CAGE_LINE_LIMIT + 1u);
    const char *error = state.input && state.output ? run_guest(directory, &state) : "cage_memory_error";
    if (!state.sent_eof && !make_entry(directory, CAGE_GUEST_END, NULL, 0) && !error)
        error = "cage_transport_error";
    free(state.input);
    free(state.output);
    close(directory);
    return report_guest(error);
}

#endif
