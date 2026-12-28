"""Synthetic C host coverage for CDX-01/04, SAFE-01, and PATH-01/02."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid


PROJECT = Path(__file__).resolve().parents[1]
SCRATCH = PROJECT / ".local" / "v2" / "probe_sol"
THREAD = str(uuid.uuid5(uuid.NAMESPACE_OID, "huaijin-post host driver target"))
OTHER = str(uuid.uuid5(uuid.NAMESPACE_OID, "huaijin-post host driver unrelated"))
MESSAGE_ID = str(uuid.uuid5(uuid.NAMESPACE_OID, "huaijin-post host driver receipt"))
NOTICE = "HJPOST/1 MAIL " + "a" * 32
RPC = 'return hj.rpc(args[1], "thread/read", {threadId=args[2], includeTurns=false})'
QUEUE = 'local a,b=hj.queue(args[1],args[2],args[3]); return {status=a,receipt=b}'

DRIVER = '''
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <lua.h>
#include <lauxlib.h>
#include <lualib.h>

void hj_register_codex(lua_State *l);
void hj_register_json(lua_State *l);

int wmain(int argc, wchar_t **argv) {
    lua_State *l = luaL_newstate();
    if (!l) return 4;
    luaL_openlibs(l);
    lua_newtable(l);
    hj_register_json(l);
    hj_register_codex(l);
    lua_setglobal(l, "hj");
    lua_newtable(l);
    for (int i = 2; i < argc; i++) {
        int size = WideCharToMultiByte(CP_UTF8, 0, argv[i], -1, NULL, 0, NULL, NULL);
        char *value = malloc(size);
        if (!value) return 4;
        WideCharToMultiByte(CP_UTF8, 0, argv[i], -1, value, size, NULL, NULL);
        lua_pushstring(l, value);
        free(value);
        lua_rawseti(l, -2, i - 1);
    }
    lua_setglobal(l, "args");
    int size = WideCharToMultiByte(CP_UTF8, 0, argv[1], -1, NULL, 0, NULL, NULL);
    char *script = malloc(size);
    if (!script) return 4;
    WideCharToMultiByte(CP_UTF8, 0, argv[1], -1, script, size, NULL, NULL);
    int error = luaL_loadstring(l, script);
    free(script);
    if (error || lua_pcall(l, 0, 1, 0)) {
        puts(lua_tostring(l, -1));
        lua_close(l);
        return 1;
    }
    lua_getglobal(l, "hj");
    lua_getfield(l, -1, "json");
    lua_pushvalue(l, -3);
    if (lua_pcall(l, 1, 1, 0)) {
        puts(lua_tostring(l, -1));
        lua_close(l);
        return 2;
    }
    puts(lua_tostring(l, -1));
    lua_close(l);
    return 0;
}
'''

FAKE = r'''
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
args = sys.argv[1:]
mode = os.environ["HOST_MOCK_MODE"]

def record(value):
    with open(os.environ["HOST_MOCK_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(value) + "\n")

def read():
    value = json.loads(sys.stdin.buffer.readline())
    record(value)
    return value

def reply(value):
    print(json.dumps(value), flush=True)

record(args)
if mode == "timeout" and args != ["--version"]:
    with open(os.environ["HOST_MOCK_PID"], "w", encoding="ascii") as pid_log:
        pid_log.write(str(os.getpid()))
if args == ["--version"]:
    print("codex-cli 0.177.9" if mode == "old_version" else "codex-cli 0.178.0")
elif args == ["app-server", "--stdio"]:
    init = read()
    assert init["id"] == 0 and init["method"] == "initialize"
    reply({"method": "outside/testNotification", "params": {"ignored": True}})
    reply({"id": 0, "result": {}})
    assert read() == {"method": "initialized"}
    request = read()
    if mode == "timeout":
        time.sleep(30)
    if mode == "rpc_error":
        reply({"id": request["id"], "error": {"message": "synthetic-private-marker"}})
    elif mode == "wrong_rpc_id":
        reply({"id": 9876, "result": {"fake": "unrelated"}})
    else:
        reply({"id": request["id"], "result": {"thread": {"id": request["params"]["threadId"]}}})
elif args[:2] == ["queue", "--thread"] and len(args) == 5 and args[3] == "--message":
    if mode == "timeout":
        time.sleep(30)
    target = os.environ["HOST_MOCK_OTHER"] if mode == "wrong_queue_thread" else args[2]
    print(f'Queued message {os.environ["HOST_MOCK_RECEIPT"]} for thread {target}.')
else:
    sys.exit(4)
'''


@unittest.skipUnless(os.name == "nt", "C host currently targets Windows")
class HostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not SCRATCH.resolve().is_relative_to(PROJECT):
            raise RuntimeError("Host test directory points outside the project")
        SCRATCH.mkdir(parents=True, exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name).resolve()
        cls.env = os.environ | {key: str(cls.root) for key in ("TEMP", "TMP", "TMPDIR")}
        explicit = os.environ.get("HJPOST_HOST_TEST_DRIVER")
        if explicit:
            cls.driver = Path(explicit).resolve(strict=True)
            if not cls.driver.is_relative_to(SCRATCH):
                raise RuntimeError("Host test driver points outside the host test directory")
            return
        (cls.root / "driver.c").write_text(DRIVER, encoding="utf-8")
        root = PROJECT.as_posix()
        cmake_prefix = (PROJECT / "CMakeLists.txt").read_text(encoding="utf-8").split("project(", 1)[0]
        cmake = cmake_prefix + "\n".join((
            "project(HostDriver LANGUAGES C)",
            "set(CMAKE_C_STANDARD 23)",
            f'include("{root}/cmake/HuaijinDependencies.cmake")',
            f'hjpost_add_dependencies("{root}")',
            f'add_executable(driver driver.c "{root}/src/v2/codex.c" "{root}/src/v2/json.c")',
            "target_link_options(driver PRIVATE -municode)",
            "target_link_libraries(driver PRIVATE hjpost_lua hjpost_cjson)",
        ))
        (cls.root / "CMakeLists.txt").write_text(cmake, encoding="utf-8")
        build = cls.root / "build"
        for command in (
            ["cmake", "-S", str(cls.root), "-B", str(build), "-G", "Ninja",
             f"-DCMAKE_C_COMPILER={shutil.which('gcc.exe')}", "-DCMAKE_OBJECT_PATH_MAX=160"],
            ["cmake", "--build", str(build), "--target", "driver"],
        ):
            if command[0] == "cmake":
                exe = shutil.which("cmake.exe") or shutil.which("cmake")
                if exe is None:
                    raise RuntimeError("CMake is required for the C host regression")
                command[0] = exe
            result = subprocess.run(command, cwd=cls.root, env=cls.env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=90)
            if result.returncode:
                raise RuntimeError(result.stdout)
        cls.driver = build / "driver.exe"

    def setUp(self):
        self.case = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(self.case.cleanup)
        folder = Path(self.case.name)
        app = folder / "合成宿主 with spaces"
        app.mkdir()
        self.mock = app / "codex.cmd"
        self.log = folder / "calls.jsonl"
        self.cwd = folder / "unrelated cwd"
        self.cwd.mkdir()
        self.mock.write_text(f'@echo off\n@"{sys.executable}" -B "%~dp0fake.py" %*\n', encoding="utf-8")
        (app / "fake.py").write_text(FAKE, encoding="utf-8")
        self.case_env = self.env | {
            "HOST_MOCK_MODE": "ok", "HOST_MOCK_LOG": str(self.log),
            "HOST_MOCK_OTHER": OTHER, "HOST_MOCK_RECEIPT": MESSAGE_ID,
            "HOST_MOCK_PID": str(folder / "child.pid"),
        }
        self.case_env.pop("HJPOST_CODEX", None)

    def run_host(self, script, *args, status=0):
        result = subprocess.run(
            [str(self.driver), script, str(self.mock), *args],
            cwd=self.cwd, env=self.case_env, capture_output=True, encoding="utf-8", timeout=18,
        )
        self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
        self.assertFalse(result.stderr, result.stderr)
        return result.stdout.strip() if status else json.loads(result.stdout)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def assert_mock_stopped(self):
        pid = int(Path(self.case_env["HOST_MOCK_PID"]).read_text(encoding="ascii"))
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if handle:
            try:
                self.assertEqual(kernel.WaitForSingleObject(handle, 0), 0)
            finally:
                kernel.CloseHandle(handle)
        else:
            self.assertEqual(ctypes.get_last_error(), 87)

    def test_path_01_unicode_explicit_and_path_from_foreign_cwd(self):
        self.case_env["PATH"] = str(self.mock.parent)
        self.assertEqual(self.run_host("return {path=hj.locate()}")["path"], str(self.mock))
        self.assertEqual(self.run_host("return {path=hj.locate(args[1])}")["path"], str(self.mock))
        self.assertEqual(self.calls(), [])

    def test_path_02_bad_explicit_does_not_fall_back_to_path(self):
        self.case_env["PATH"] = str(self.mock.parent)
        result = self.run_host('return {path=hj.locate("relative.exe")}', status=1)
        self.assertEqual(result, "codex_path_not_absolute")
        self.assertEqual(self.calls(), [])

    def test_cdx_01_queue_exact_argv_and_receipt(self):
        result = self.run_host(QUEUE, THREAD, NOTICE)
        self.assertEqual(result, {"status": "accepted", "receipt": MESSAGE_ID})
        self.assertEqual(self.calls(), [["queue", "--thread", THREAD, "--message", NOTICE]])

    def test_cdx_01_queue_rejects_arbitrary_body_and_bad_uuid_without_launch(self):
        for target,text in ((THREAD, "arbitrary"), (THREAD.upper(), NOTICE), (THREAD, NOTICE+"%")):
            with self.subTest(target=target, text=text):
                self.assertEqual(self.run_host(QUEUE, target, text), {"status": "unavailable"})
        self.assertEqual(self.calls(), [])

    def test_cdx_04_wrong_thread_receipt_is_unknown(self):
        self.case_env["HOST_MOCK_MODE"] = "wrong_queue_thread"
        self.assertEqual(self.run_host(QUEUE, THREAD, NOTICE), {"status": "unknown"})
        self.assertEqual(self.calls(), [["queue", "--thread", THREAD, "--message", NOTICE]])

    def test_safe_01_queue_timeout_remains_unknown_without_retry(self):
        self.case_env["HOST_MOCK_MODE"] = "timeout"
        self.assertEqual(self.run_host(QUEUE, THREAD, NOTICE), {"status": "unknown"})
        self.assertEqual(self.calls(), [["queue", "--thread", THREAD, "--message", NOTICE]])
        self.assert_mock_stopped()

    def test_rpc_public_stdio_skips_notification_and_reads_metadata_only(self):
        self.assertEqual(self.run_host(RPC, THREAD), {"thread": {"id": THREAD}})
        calls = self.calls()
        self.assertEqual(calls[:2], [["--version"], ["app-server", "--stdio"]])
        self.assertEqual([item["method"] for item in calls[2:]], ["initialize", "initialized", "thread/read"])
        params = calls[4]["params"]
        self.assertEqual(set(params), {"threadId", "includeTurns"})
        self.assertEqual(params["threadId"], THREAD)
        self.assertIs(params["includeTurns"], False)

    def test_rpc_denies_unknown_method_and_turn_expansion_without_launch(self):
        for method, params in (
            ("nonexistent/method", "{}"),
            ("thread/read", "{threadId=args[2],includeTurns=true}"),
            ("thread/items/list", "{threadId=args[2]}"),
        ):
            with self.subTest(method=method):
                script = f'return hj.rpc(args[1], "{method}", {params})'
                self.assertEqual(self.run_host(script, THREAD, status=1), "codex_rpc_not_allowed")
        self.assertEqual(self.calls(), [])

    def test_rpc_error_is_sanitized_and_wrong_reply_id_rejected(self):
        for mode, expected in (("rpc_error", "codex_rpc_failed"), ("wrong_rpc_id", "codex_rpc_invalid_reply")):
            with self.subTest(mode=mode):
                self.case_env["HOST_MOCK_MODE"] = mode
                self.assertEqual(self.run_host(RPC, THREAD, status=1), expected)

    def test_rpc_rejects_old_cli_before_any_metadata_request(self):
        self.case_env["HOST_MOCK_MODE"] = "old_version"
        self.assertEqual(self.run_host(RPC, THREAD, status=1), "codex_rpc_unsupported_version")
        self.assertEqual(self.calls(), [["--version"]])

    def test_rpc_timeout_is_sanitized(self):
        self.case_env["HOST_MOCK_MODE"] = "timeout"
        self.assertEqual(self.run_host(RPC, THREAD, status=1), "codex_rpc_timeout")
        self.assert_mock_stopped()


if __name__ == "__main__":
    unittest.main()