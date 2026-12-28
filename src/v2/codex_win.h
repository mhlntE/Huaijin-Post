#ifndef HJPOST_CODEX_WIN_H
#define HJPOST_CODEX_WIN_H

#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

typedef struct {
    HANDLE process, job, input, output;
} host_child;

typedef enum { HOST_OK, HOST_EOF, HOST_TIMEOUT, HOST_IO } host_io;

typedef struct {
    char data[8192];
    size_t start, end;
} host_buffer;

static inline void close_handle(HANDLE *handle) {
    if (*handle && *handle != INVALID_HANDLE_VALUE) CloseHandle(*handle);
    *handle = NULL;
}

static inline wchar_t *wide_text(const char *text) {
    if (!text) return NULL;
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, NULL, 0);
    if (!count) return NULL;
    wchar_t *wide = malloc((size_t)count * sizeof *wide);
    if (wide && !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, wide, count)) {
        free(wide);
        return NULL;
    }
    return wide;
}

static inline char *utf8_text(const wchar_t *wide) {
    int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, NULL, 0, NULL, NULL);
    if (!count) return NULL;
    char *text = malloc((size_t)count);
    if (text && !WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, text, count, NULL, NULL)) {
        free(text);
        return NULL;
    }
    return text;
}

static inline wchar_t *system_file(const wchar_t *name) {
    wchar_t directory[MAX_PATH];
    UINT count = GetSystemDirectoryW(directory, MAX_PATH);
    if (!count || count >= MAX_PATH) return NULL;
    size_t size = count + wcslen(name) + 2;
    wchar_t *path = malloc(size * sizeof *path);
    if (path) swprintf(path, size, L"%ls\\%ls", directory, name);
    return path;
}

/* Absolute local disk paths, including Win32 extended-length drive syntax. */
static inline bool absolute_path(const wchar_t *path) {
    if (!path) return false;
    if (wcsncmp(path, L"\\\\?\\", 4) == 0) path += 4;
    const wchar_t drive = path[0];
    return ((drive >= L'A' && drive <= L'Z') || (drive >= L'a' && drive <= L'z')) &&
           path[1] == L':' && (path[2] == L'\\' || path[2] == L'/');
}

static inline wchar_t *wide_env(const wchar_t *name, bool *defined) {
    SetLastError(ERROR_SUCCESS);
    DWORD count = GetEnvironmentVariableW(name, NULL, 0);
    *defined = count != 0 || GetLastError() != ERROR_ENVVAR_NOT_FOUND;
    if (!*defined) return NULL;
    if (!count) return calloc(1, sizeof(wchar_t));
    wchar_t *value = malloc((size_t)count * sizeof *value);
    if (!value) return NULL;
    if (GetEnvironmentVariableW(name, value, count) >= count) {
        free(value);
        return NULL;
    }
    return value;
}

static inline bool regular_file(const wchar_t *path) {
    DWORD attrs = GetFileAttributesW(path);
    return attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY);
}

static inline bool cmd_path(const wchar_t *path) {
    const wchar_t *suffix = wcsrchr(path, L'.');
    return suffix && _wcsicmp(suffix, L".cmd") == 0;
}

static inline bool executable_path(const wchar_t *path) {
    if (!absolute_path(path) || wcschr(path, L'"')) return false;
    const wchar_t *suffix = wcsrchr(path, L'.');
    if (!suffix) return false;
    if (cmd_path(path)) {
        for (const wchar_t *p = path; *p; p++)
            if (*p < L' ' || wcschr(L"%!^&|<>", *p)) return false;
    } else if (_wcsicmp(suffix, L".exe") != 0) return false;
    return regular_file(path);
}

static inline wchar_t *join_path(const wchar_t *dir, const wchar_t *name) {
    size_t size = wcslen(dir) + wcslen(name) + 2;
    wchar_t *combined = malloc(size * sizeof *combined);
    if (combined) swprintf(combined, size, L"%ls\\%ls", dir, name);
    return combined;
}

static inline wchar_t *append_quote(wchar_t *out, const wchar_t *text) {
    *out++ = L'"';
    size_t length = wcslen(text);
    wmemcpy(out, text, length);
    out += length;
    *out++ = L'"';
    *out = 0;
    return out;
}

static inline wchar_t *command_line(const wchar_t *program, const wchar_t *shell, const wchar_t *const args[]) {
    size_t size = wcslen(program) + 3;
    if (shell) size += wcslen(shell) + 32;
    for (size_t i = 0; args[i]; i++) {
        if (wcschr(args[i], L'"')) return NULL;
        if (shell && (wcspbrk(args[i], L"%!^&|<>\r\n") || !*args[i])) return NULL;
        size += wcslen(args[i]) + 3;
    }
    if (size > 32767) return NULL;
    wchar_t *line = malloc(size * sizeof *line);
    if (!line) return NULL;
    wchar_t *out = line;
    if (shell) {
        out = append_quote(out, shell);
        const wchar_t switches[] = L" /d /v:off /s /c \"";
        wcscpy(out, switches);
        out += wcslen(switches);
    }
    out = append_quote(out, program);
    for (size_t i = 0; args[i]; i++) {
        *out++ = L' ';
        out = append_quote(out, args[i]);
    }
    if (shell) *out++ = L'"';
    *out = 0;
    return line;
}

static inline void host_close(host_child *child) {
    close_handle(&child->input);
    close_handle(&child->output);
    if (child->process) WaitForSingleObject(child->process, 25);
    /* A suspended launcher belongs to this job before any child can start. */
    close_handle(&child->job);
    if (child->process) WaitForSingleObject(child->process, 250);
    close_handle(&child->process);
}

static inline bool host_start(host_child *child, const wchar_t *program, const wchar_t *const args[]) {
    bool ok = false;
    bool wrapped = cmd_path(program);
    wchar_t *shell = wrapped ? system_file(L"cmd.exe") : NULL;
    if (wrapped && !shell) return false;
    wchar_t *line = command_line(program, shell, args);
    HANDLE read_in = NULL, write_out = NULL, drop_errors = NULL;
    PROCESS_INFORMATION process = {0};
    SECURITY_ATTRIBUTES inherit = {sizeof inherit, NULL, TRUE};
    STARTUPINFOEXW startup = {0};
    startup.StartupInfo.cb = sizeof startup;
    SIZE_T size = 0;
    bool attributes = false;
    if (!line) goto done;
    if (!CreatePipe(&read_in, &child->input, &inherit, 65536) ||
        !CreatePipe(&child->output, &write_out, &inherit, 65536) ||
        !SetHandleInformation(child->input, HANDLE_FLAG_INHERIT, 0) ||
        !SetHandleInformation(child->output, HANDLE_FLAG_INHERIT, 0)) goto done;
    drop_errors = CreateFileW(L"NUL", GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &inherit,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (drop_errors == INVALID_HANDLE_VALUE) goto done;

    child->job = CreateJobObjectW(NULL, NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {0};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!child->job ||
        !SetInformationJobObject(child->job, JobObjectExtendedLimitInformation, &limits, sizeof limits))
        goto done;

    InitializeProcThreadAttributeList(NULL, 1, 0, &size);
    if (!size) goto done;
    startup.lpAttributeList = HeapAlloc(GetProcessHeap(), 0, size);
    if (!startup.lpAttributeList ||
        !InitializeProcThreadAttributeList(startup.lpAttributeList, 1, 0, &size)) goto done;
    attributes = true;
    HANDLE handles[] = {read_in, write_out, drop_errors};
    if (!UpdateProcThreadAttribute(startup.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                   handles, sizeof handles, NULL, NULL)) goto done;
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = read_in;
    startup.StartupInfo.hStdOutput = write_out;
    startup.StartupInfo.hStdError = drop_errors;
    if (!CreateProcessW(shell ? shell : program, line, NULL, NULL, TRUE,
                        CREATE_SUSPENDED | CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT,
                        NULL, NULL, &startup.StartupInfo, &process)) goto done;
    child->process = process.hProcess;
    if (!AssignProcessToJobObject(child->job, child->process) || ResumeThread(process.hThread) == (DWORD)-1) {
        TerminateProcess(child->process, 1);
        goto done;
    }
    ok = true;

done:
    close_handle(&process.hThread);
    close_handle(&read_in);
    close_handle(&write_out);
    close_handle(&drop_errors);
    if (attributes) DeleteProcThreadAttributeList(startup.lpAttributeList);
    if (startup.lpAttributeList) HeapFree(GetProcessHeap(), 0, startup.lpAttributeList);
    free(line);
    free(shell);
    if (!ok) host_close(child);
    return ok;
}

static inline DWORD remaining(ULONGLONG deadline) {
    ULONGLONG now = GetTickCount64();
    return now >= deadline ? 0 : (DWORD)(deadline - now);
}

typedef struct {
    HANDLE output;
    LONG owners;
    DWORD size;
    bool ok;
    char content[];
} host_writer;

static inline void writer_release(host_writer *writer) {
    if (InterlockedDecrement(&writer->owners) == 0) free(writer);
}

static inline DWORD WINAPI host_writer_main(LPVOID arg) {
    host_writer *writer = arg;
    DWORD count = 0;
    writer->ok = WriteFile(writer->output, writer->content, writer->size, &count, NULL) &&
                 count == writer->size;
    close_handle(&writer->output);
    writer_release(writer);
    return 0;
}

static inline host_writer *host_write_start(host_child *child, const char *text, size_t length, HANDLE *thread) {
    if (length > UINT32_MAX) return NULL;
    host_writer *writer = calloc(1, sizeof *writer + length);
    if (!writer) return NULL;
    if (!DuplicateHandle(GetCurrentProcess(), child->input, GetCurrentProcess(), &writer->output,
                         0, FALSE, DUPLICATE_SAME_ACCESS)) {
        free(writer);
        return NULL;
    }
    writer->size = (DWORD)length;
    writer->owners = 2;
    memcpy(writer->content, text, length);
    *thread = CreateThread(NULL, 0, host_writer_main, writer, 0, NULL);
    if (!*thread) {
        close_handle(&writer->output);
        free(writer);
        return NULL;
    }
    return writer;
}

static inline host_io host_write_finish(host_child *child, host_writer *writer, HANDLE thread, DWORD wait) {
    host_io outcome;
    if (wait == WAIT_OBJECT_0) outcome = writer->ok ? HOST_OK : HOST_IO;
    else {
        TerminateJobObject(child->job, 1);
        CancelSynchronousIo(thread);
        outcome = wait == WAIT_TIMEOUT ? HOST_TIMEOUT : HOST_IO;
    }
    close_handle(&thread);
    writer_release(writer);
    return outcome;
}

static inline host_io host_write(host_child *child, const char *text, size_t length, ULONGLONG deadline) {
    if (!remaining(deadline)) return HOST_TIMEOUT;
    HANDLE thread = NULL;
    host_writer *writer = host_write_start(child, text, length, &thread);
    if (!writer) return HOST_IO;
    DWORD wait = WaitForSingleObject(thread, remaining(deadline));
    return host_write_finish(child, writer, thread, wait);
}

static inline host_io host_pipe_poll(HANDLE pipe, char *out, size_t capacity, size_t *count) {
    DWORD available = 0, read = 0;
    if (!PeekNamedPipe(pipe, NULL, 0, NULL, &available, NULL)) {
        DWORD error = GetLastError();
        return error == ERROR_BROKEN_PIPE || error == ERROR_PIPE_NOT_CONNECTED ? HOST_EOF : HOST_IO;
    }
    if (!available) return HOST_TIMEOUT;
    DWORD limit = capacity < available ? (DWORD)capacity : available;
    if (!ReadFile(pipe, out, limit, &read, NULL)) {
        DWORD error = GetLastError();
        return error == ERROR_BROKEN_PIPE || error == ERROR_PIPE_NOT_CONNECTED ? HOST_EOF : HOST_IO;
    }
    *count = read;
    return read ? HOST_OK : HOST_EOF;
}

static inline host_io host_read(host_child *child, char *out, size_t capacity, size_t *count, ULONGLONG deadline) {
    while (remaining(deadline)) {
        host_io state = host_pipe_poll(child->output, out, capacity, count);
        if (state != HOST_TIMEOUT) return state;
        Sleep(5);
    }
    return HOST_TIMEOUT;
}

static inline host_io host_line(host_child *child, host_buffer *buffer, char *line, size_t cap,
                         size_t *length, ULONGLONG deadline) {
    size_t total = 0;
    while (remaining(deadline)) {
        if (buffer->start == buffer->end) {
            buffer->start = buffer->end = 0;
            host_io state = host_read(child, buffer->data, sizeof buffer->data, &buffer->end, deadline);
            if (state != HOST_OK) return state;
        }
        const char *start = buffer->data + buffer->start;
        size_t length_here = buffer->end - buffer->start;
        const char *newline = memchr(start, '\n', length_here);
        if (newline) length_here = (size_t)(newline - start);
        if (length_here >= cap - total) return HOST_IO;
        memcpy(line + total, start, length_here);
        total += length_here;
        buffer->start += length_here;
        if (newline) {
            buffer->start++;
            line[total] = '\0';
            *length = total;
            return HOST_OK;
        }
    }
    return HOST_TIMEOUT;
}

static inline bool host_collect(const wchar_t *program, const wchar_t *const args[], char *output, size_t cap,
                         bool *launched) {
    host_child child = {0};
    if (!host_start(&child, program, args)) return false;
    if (launched) *launched = true;
    ULONGLONG deadline = GetTickCount64() + 6000;
    close_handle(&child.input);
    size_t total = 0;
    host_io state = HOST_OK;
    while (state == HOST_OK && total < cap) {
        size_t count = 0;
        state = host_read(&child, output + total, cap - total, &count, deadline);
        total += count;
    }
    DWORD exit_code = 1;
    bool ok = total < cap && state == HOST_EOF &&
              WaitForSingleObject(child.process, remaining(deadline)) == WAIT_OBJECT_0 &&
              GetExitCodeProcess(child.process, &exit_code) && exit_code == 0 &&
              memchr(output, '\0', total) == NULL;
    if (ok) output[total] = '\0';
    host_close(&child);
    return ok;
}

#endif