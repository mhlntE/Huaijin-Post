"""Synthetic Windows transport tests for V3-01/V3-09 and retained V2 host behavior."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from test_v2_host import DRIVER


ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".local" / "v3" / "probe_sol"
DRIVER = DRIVER.replace("hj_register_codex", "hj_register_session")
OPEN = "local s=hj.session_open(args[1]); "
OPEN_MOCK = OPEN + (
    'local boot=hj.session_read(s,8000); assert(boot~=nil,"synthetic host readiness timed out"); '
    'assert(hj.decode(boot).host_ready==true,"synthetic host readiness frame invalid"); '
)
FAKE = r'''
import json
import os
import subprocess
import sys
import time

assert sys.argv[1:] == ["app-server", "--stdio"]
mode = os.environ["HJPOST_TEST_SESSION_MODE"]
wire = sys.stdout.buffer

def reply(row):
    wire.write(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\r\n")
    wire.flush()

if mode == "descendant":
    child = subprocess.Popen([sys.executable, "-B", "-I", "-c", "import time; time.sleep(20)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
prefix = b'{"text":"' if mode == "fragment" else b""
wire.write(b'{"host_ready":true}\n' + prefix)
wire.flush()

if mode == "descendant":
    reply({"host": os.getpid(), "child": child.pid})
    time.sleep(20)
elif mode == "fragment":
    wire.write(("字" * 30000).encode("utf-8"))
    wire.flush()
    assert json.loads(sys.stdin.buffer.readline()) == {"finish": True}
    wire.write(b'"}\n')
    wire.flush()
elif mode == "duplex":
    reply({"data": "x" * 250000})
elif mode == "invalid":
    wire.write(b'\x1b[1m{"private":"synthetic hidden marker"}\n')
    wire.flush()
    time.sleep(20)
elif mode == "oversized":
    wire.write(b'{"text":"' + b"x" * (2 * 1024 * 1024 + 10))
    wire.flush()
    time.sleep(20)
elif mode == "write_blocked":
    time.sleep(20)
elif mode == "exit":
    print("synthetic private stderr", file=sys.stderr)
    sys.exit(3)

for line in sys.stdin.buffer:
    parsed = json.loads(line)
    reply({"received": len(parsed["text"]), "text": parsed["text"][:12]})
'''


@unittest.skipUnless(os.name == "nt", "Windows Codex session transport")
class SessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not SCRATCH.resolve().is_relative_to(ROOT):
            raise RuntimeError("Session test directory points outside the project")
        SCRATCH.mkdir(parents=True, exist_ok=True)
        cls.scratch = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.addClassCleanup(cls.scratch.cleanup)
        cls.base = Path(cls.scratch.name)
        cls.environment = os.environ | {key: str(cls.base) for key in ("TEMP", "TMP", "TMPDIR")}
        (cls.base / "driver.c").write_text(DRIVER, encoding="utf-8")
        (cls.base / "native.c").write_text(
            '#include <stdio.h>\n#include <string.h>\n'
            'int main(int n, char **a) { if (n != 3 || strcmp(a[1], "app-server") || '
            'strcmp(a[2], "--stdio")) return 3; puts("{\\"native\\":true}"); return 0; }\n',
            encoding="utf-8",
        )
        # Relative object names avoid a MinGW assembler issue on Unicode workspaces.
        for name in ("session.c", "codex_win.h", "json.c", "runtime.h"):
            shutil.copyfile(ROOT / "src" / "v2" / name, cls.base / name)
        root = ROOT.as_posix()
        prefix = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8").split("project(", 1)[0]
        cmake = prefix + "\n".join((
            "project(SessionDriver LANGUAGES C)",
            "set(CMAKE_C_STANDARD 23)",
            f'include("{root}/cmake/HuaijinDependencies.cmake")',
            f'hjpost_add_dependencies("{root}")',
            "add_executable(driver driver.c session.c json.c)",
            "target_link_options(driver PRIVATE -municode)",
            "target_link_libraries(driver PRIVATE hjpost_lua hjpost_cjson)",
            "add_executable(native native.c)",
        ))
        (cls.base / "CMakeLists.txt").write_text(cmake, encoding="utf-8")
        cls.build = cls.base / "build"
        engine = shutil.which("cmake.exe") or shutil.which("cmake")
        gcc = shutil.which("gcc.exe")
        if not engine or not gcc:
            raise RuntimeError("CMake and MinGW GCC are required")
        for command in (
            [engine, "-S", str(cls.base), "-B", str(cls.build), "-G", "Ninja",
             f"-DCMAKE_C_COMPILER={gcc}", "-DCMAKE_OBJECT_PATH_MAX=160", "-DHJPOST_OFFLINE=ON"],
            [engine, "--build", str(cls.build), "--target", "driver", "native"],
        ):
            built = subprocess.run(command, cwd=cls.base, env=cls.environment, capture_output=True,
                                   encoding="utf-8", errors="replace", timeout=120)
            if built.returncode:
                raise RuntimeError(built.stdout + built.stderr)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        folder = self.cwd / "合成 会话"
        folder.mkdir()
        self.mock = folder / "codex.cmd"
        self.mock.write_text('@echo off\n"%HJPOST_TEST_SESSION_PY%" -B -I "%HJPOST_TEST_SESSION_MOCK%" %*\n',
                             encoding="ascii")
        fake = folder / "mock.py"
        fake.write_text(FAKE, encoding="utf-8")
        self.env = self.environment | {
            "HJPOST_TEST_SESSION_PY": sys.executable,
            "HJPOST_TEST_SESSION_MOCK": str(fake),
            "HJPOST_TEST_SESSION_MODE": "normal",
        }

    def run_script(self, code, *, mode="normal", program=None, status=0, extra=()):
        env = self.env | {"HJPOST_TEST_SESSION_MODE": mode}
        command = [str(self.build / "driver.exe"), code, str(program or self.mock), *extra]
        result = subprocess.run(command, cwd=self.cwd, env=env, capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=20)
        stdout = result.stdout.decode("utf-8")
        self.assertEqual(result.returncode, status, (stdout, result.stderr))
        self.assertEqual(result.stderr, b"")
        return stdout.strip() if status else [json.loads(line) for line in stdout.splitlines()]

    def test_cmd_session_stays_open_and_round_trips_unicode(self):
        script = OPEN_MOCK + '''
            for i=1,3 do
                hj.session_write(s,hj.json({text=args[2]}))
                local row=hj.decode(hj.session_read(s,1000))
                assert(row.text==args[2] and row.received==4)
            end
            hj.session_close(s)
            hj.session_close(s)
            return {closed=true}
        '''
        self.assertEqual(self.run_script(script, extra=("中文🙂字",)), [{"closed": True}])

    def test_native_program_only_receives_official_stdio_flags(self):
        script = OPEN + "return hj.decode(hj.session_read(s,1000))"
        self.assertEqual(self.run_script(script, program=self.build / "native.exe"), [{"native": True}])

    def test_timeout_retains_a_fragmented_utf8_frame(self):
        script = OPEN_MOCK + '''
            assert(hj.session_read(s,250)==nil)
            hj.session_write(s,hj.json({finish=true}))
            local row=hj.decode(hj.session_read(s,2000))
            return {size=#row.text}
        '''
        self.assertEqual(self.run_script(script, mode="fragment"), [{"size": 90000}])

    def test_write_pumps_pending_output_without_losing_frames(self):
        script = OPEN_MOCK + '''
            hj.session_write(s,hj.json({text=string.rep("z",250000)}))
            local prior=hj.decode(hj.session_read(s,1200))
            local answer=hj.decode(hj.session_read(s,1200))
            return {before=#prior.data,after=answer.received}
        '''
        self.assertEqual(self.run_script(script, mode="duplex"), [{"before": 250000, "after": 250000}])

    def test_untrusted_stdout_is_never_leaked(self):
        script = OPEN_MOCK + "return hj.decode(hj.session_read(s,2000))"
        for mode, error in (("invalid", "codex_session_invalid_frame"),
                            ("oversized", "codex_session_frame_too_large"),
                            ("exit", "codex_session_closed")):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_script(script, mode=mode, status=1), error)

    def test_blocked_write_fails_with_bounded_error(self):
        script = OPEN_MOCK + 'hj.session_write(s,hj.json({text=string.rep("z",250000)})); return {}'
        self.assertEqual(self.run_script(script, mode="write_blocked", status=1),
                         "codex_session_write_timeout")

    def test_rejects_multiline_frames_and_cmd_metacharacters(self):
        script = OPEN_MOCK + 'hj.session_write(s,args[2]); return {}'
        self.assertEqual(self.run_script(script, extra=('{}\n{}',), status=1),
                         "codex_session_invalid_frame")
        unsafe = self.mock.with_name("fake%codex.cmd")
        unsafe.write_bytes(self.mock.read_bytes())
        self.assertEqual(self.run_script(OPEN + "return {}", program=unsafe, status=1),
                         "codex_session_unavailable")

    def test_explicit_close_and_userdata_finalizer_reap_the_process_tree(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        for cleanup in ("s=nil; collectgarbage('collect'); ", "hj.session_close(s); "):
            with self.subTest(cleanup=cleanup):
                code = OPEN_MOCK + "local frame=hj.session_read(s,1500); " + cleanup + '''
                    hj.emit(frame)
                    local stop=os.clock()+4
                    while not hj.terminal_read() do assert(os.clock()<stop) end
                    return {done=true}
                '''
                command = [str(self.build / "driver.exe"), code, str(self.mock)]
                env = self.env | {"HJPOST_TEST_SESSION_MODE": "descendant"}
                process = subprocess.Popen(command, cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                first_line = Queue(maxsize=1)
                reader = Thread(target=lambda: first_line.put(process.stdout.readline()), daemon=True)
                reader.start()
                try:
                    ids = json.loads(first_line.get(timeout=12))
                    self.assertIsNone(process.poll())
                    self.assertEqual(set(ids), {"host", "child"})
                    for pid in ids.values():
                        handle = kernel.OpenProcess(0x00100000, False, pid)
                        if not handle:
                            self.assertEqual(ctypes.get_last_error(), 87)
                            continue
                        try:
                            self.assertEqual(kernel.WaitForSingleObject(handle, 500), 0)
                        finally:
                            kernel.CloseHandle(handle)
                    stdout, stderr = process.communicate(b"resume\n", timeout=5)
                    self.assertEqual(process.returncode, 0)
                    self.assertEqual(stderr, b"")
                    self.assertEqual(json.loads(stdout), {"done": True})
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
                    reader.join(timeout=5)
                    for stream in (process.stdin, process.stdout, process.stderr):
                        stream.close()

    def test_terminal_utf8_and_explicit_emit_without_host(self):
        script = '''
            assert(hj.terminal_read()==nil)
            hj.emit(hj.json({ready=true}))
            local deadline=os.clock()+8
            local line
            repeat line=hj.terminal_read() until line~=nil or os.clock()>=deadline
            assert(line~=nil,"terminal input did not arrive")
            assert(hj.terminal_read()==nil)
            hj.emit(hj.json({line=line}))
            return {finished=true}
        '''
        command = [str(self.build / "driver.exe"), script, str(self.mock)]
        with subprocess.Popen(command, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            first_line = Queue(maxsize=1)
            reader = Thread(target=lambda: first_line.put(process.stdout.readline()), daemon=True)
            reader.start()
            try:
                # The child polls the empty, open pipe before the parent supplies input.
                self.assertEqual(json.loads(first_line.get(timeout=10)), {"ready": True})
                stdout, stderr = process.communicate("收件🙂\r\n".encode("utf-8"), timeout=10)
                self.assertEqual(process.returncode, 0, (stdout, stderr))
                self.assertEqual(stderr, b"")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                reader.join(timeout=5)
        self.assertEqual([json.loads(line) for line in stdout.decode("utf-8").splitlines()],
                         [{"line": "收件🙂"}, {"finished": True}])
        self.assertEqual(self.run_script("return {absent=hj.terminal_read()==nil}"),
                         [{"absent": True}])

    def test_emit_rejects_terminal_control_and_multiple_messages(self):
        script = "hj.emit(args[2]); return {}"
        for bad in ('{"ok":true}\n{"ok":false}', '\x1b{"ok":true}', '[]'):
            with self.subTest(bad=bad):
                self.assertEqual(self.run_script(script, extra=(bad,), status=1), "terminal_invalid_frame")


if __name__ == "__main__":
    unittest.main()
