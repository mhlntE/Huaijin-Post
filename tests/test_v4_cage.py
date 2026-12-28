"""V3-07/08/09/10 isolated Cage transport, using Windows and a synthetic WSL peer."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

from test_v2_host import DRIVER


ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".local" / "v4" / "cage"
DRIVER = DRIVER.replace("hj_register_codex", "hj_register_cage")
OPEN = "local read,emit=hj.cage_open(args[1]); "
BOOT = "hjpost-cage-v1.host"
CLAIM = "hjpost-cage-v1.guest"
HOST_END = "hjpost-cage-v1.host-closed"
GUEST_END = "hjpost-cage-v1.guest-closed"

OBSERVE_OPENS = r'''
#define _GNU_SOURCE
#include <dirent.h>
#include <fcntl.h>
#include <poll.h>
#include <stdbool.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

struct seen_name { char text[40]; bool observed; };
static struct seen_name names[32];
static size_t count;
static bool held;
static int withdrawn = -1;

static struct seen_name *protocol_name(const char *name) {
    if (strncmp(name, "hjpost-cage-v1.", sizeof "hjpost-cage-v1." - 1) &&
        strncmp(name, "g-", 2) && strncmp(name, "h-", 2))
        return NULL;
    for (size_t i = 0; i < count; i++)
        if (!strcmp(name, names[i].text)) return &names[i];
    if (count >= sizeof names / sizeof *names || strlen(name) >= sizeof names[0].text)
        abort();
    strcpy(names[count].text, name);
    return &names[count++];
}

struct dirent *__real_readdir(DIR *);
int __real_openat(int, const char *, int, ...);
int __real_fstat(int, struct stat *);

struct dirent *__wrap_readdir(DIR *stream) {
    struct dirent *entry = __real_readdir(stream);
    if (entry) {
        struct seen_name *name = protocol_name(entry->d_name);
        if (name) name->observed = true;
    }
    return entry;
}

int __wrap_openat(int directory, const char *name, int flags, ...) {
    if (flags & O_CREAT) {
        va_list args;
        va_start(args, flags);
        int mode = va_arg(args, int);
        va_end(args);
        return __real_openat(directory, name, flags, mode);
    }
    struct seen_name *seen = protocol_name(name);
    if (seen) {
        if (!seen->observed) {
            fputs("fixture_open_before_readdir\n", stderr);
            exit(76);
        }
        seen->observed = false;
    }
    int file = __real_openat(directory, name, flags);
    if (file >= 0 && !held && !strcmp(name, "g-00000001.ready")) {
        held = true;
        int signal = __real_openat(directory, "fixture-held", O_CREAT | O_EXCL | O_WRONLY, 0600);
        if (signal < 0) abort();
        close(signal);
        for (unsigned i = 0; i < 1600; i++) {
            struct stat release;
            if (!fstatat(directory, "fixture-release", &release, AT_SYMLINK_NOFOLLOW)) {
                withdrawn = file;
                return file;
            }
            (void)poll(NULL, 0, 5);
        }
        fputs("fixture_release_timeout\n", stderr);
        exit(77);
    }
    return file;
}

int __wrap_fstat(int file, struct stat *info) {
    if (file != withdrawn) return __real_fstat(file, info);
    /* Model the old marker's open fd after the host unlinked its name. */
    withdrawn = -1;
    memset(info, 0, sizeof *info);
    info->st_mode = S_IFREG;
    return 0;
}
'''


@unittest.skipUnless(os.name == "nt", "Windows Cage host")
class CageCliTests(unittest.TestCase):
    """Windows post office and a real WSL client. No desktop evidence is asserted."""

    def test_separate_cage_cli_processes_and_windows_cli_without_mcp(self):
        from v2_fixture import V2Case
        if not shutil.which("wsl.exe"):
            self.skipTest("WSL Ubuntu-24.04 required")
        fx = V2Case()
        fx.fixture_epoch = "g6"
        fx.fixture_dir = "cli-main/cage"
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        fx.run_post("--operator", "init", fx.workspace, "Project", "lab", "--local-only")
        file = fx.base / "windows.seat"
        seat = fx.run_post("--operator", "pair-cli", "claude-code", "Project Windows", "lab", "windows", file)
        local_env = {"HJPOST_SEAT_FILE": str(file)}
        channel = fx.workspace / "channel-a"
        args = ("--operator", "cage-cli", "Project Cage", "lab", "guest")
        fx.run_post(*args, fx.base / "wrong", ok=False)
        self.assertFalse((fx.base / "wrong").exists())
        wsl = ["wsl.exe", "-d", "Ubuntu-24.04", "--cd", str(fx.base), "--exec"]
        linux = subprocess.check_output([*wsl, "/usr/bin/pwd"], encoding="utf-8", timeout=15).strip()
        assert linux and linux.endswith(fx.base.name)
        shutil.copy2(ROOT / "src/v2/cage.c", fx.base / "cage.c")
        guest = os.getenv("HJPOST_TEST_CAGE_CLI")
        if guest:
            shutil.copy2(guest, fx.base / "hjpost")
        else:
            subprocess.run([*wsl, "/usr/bin/env", f"TMPDIR={linux}", "/usr/bin/cc", "-std=c2x", "-static",
                            "-DHJPOST_CAGE_GUEST", "cage.c", "-o", "hjpost"], check=True, timeout=35,
                           capture_output=True)

        def remote(*values, ok=True):
            path = linux + "/" + channel.relative_to(fx.base).as_posix()
            result = subprocess.run([*wsl, "/usr/bin/env", "-i", f"HJPOST_CAGE_CLI={path}", "./hjpost", *values],
                                    encoding="utf-8", capture_output=True, timeout=35)
            self.assertEqual(result.returncode == 0, ok, (result.stdout, result.stderr))
            reply = json.loads(result.stdout)
            self.assertIs(reply["ok"], ok)
            return reply

        def local(*values):
            return fx.run_post(*values, env=local_env)

        with subprocess.Popen(fx.command(*args, channel), cwd=fx.base, env=fx.child_env(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as host:
            try:
                deadline = time.monotonic() + 10
                while not (channel / "hjpost-cage-v1.cli").is_file():
                    self.assertIsNone(host.poll(), "missing CLI-only transport")
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                remote("--operator", "discover", ok=False)
                remote("send", "other", "unbound", "data", ok=False)
                self.assertEqual(fx.run_post("discover")["count"], 2)
                rows = fx.run_post("roster")["threads"]
                target = next(row for row in rows if row["platform"] == "claude-cage")
                self.assertEqual(target["kind"], "agent_cli")
                for label, endpoint, run in [("host", seat, local), ("guest", target, remote)]:
                    binding = fx.run_post("appoint", label, "agent-" + label, endpoint["thread_id"], 0)
                    fx.run_post("tick")
                    self.assertEqual(run("next")["ref"], binding["ref"])
                    run("confirm", binding["ref"])
                    fx.run_post("tick")
                    self.assertEqual(run("whoami")["role"], label)
                for sender, receiver, to in [(remote, local, "host"), (local, remote, "guest")]:
                    body = '邮局 CLI "quoted" \\ 文字 ' + to
                    sent = sender("send", to, "key-1", body)
                    self.assertEqual(sent["evidence"], "cli_action")
                    fx.run_post("tick")
                    notice = receiver("next")
                    read = receiver("receive", notice["ref"])
                    self.assertEqual(read["body"], body)
                    receiver("ack", notice["ref"], read["receipt_code"])
                    fx.run_post("tick")
                    final = sender("status", sent["ref"])
                    self.assertEqual((final["state"], final["receipt_source"]), ("acknowledged", "cli_action"))
                self.assertEqual(remote("disconnect")["state"], "closed")
                out, err = host.communicate(timeout=10)
                self.assertEqual(host.returncode, 0, (out, err))
                self.assertTrue(json.loads(out)["ok"])
            finally:
                if host.poll() is None:
                    host.kill()
                    host.wait(timeout=10)
        self.assertEqual(fx.run_post("discover")["count"], 1)
        self.assertFalse(list(channel.glob("*.data")))
        self.assertFalse(list(channel.glob("*.ready")))
        self.assertFalse(list(channel.glob("*.seat")))


class CageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not PRIVATE.resolve().is_relative_to(ROOT):
            raise RuntimeError("Cage test directory points outside the project")
        PRIVATE.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=PRIVATE)
        cls.addClassCleanup(temporary.cleanup)
        cls.area = Path(temporary.name)
        cls.env = os.environ | {key: str(cls.area) for key in ("TEMP", "TMP", "TMPDIR")}
        for name in ("cage.c", "json.c", "runtime.h"):
            shutil.copyfile(ROOT / "src" / "v2" / name, cls.area / name)
        (cls.area / "driver.c").write_text(DRIVER, encoding="utf-8")
        root = ROOT.as_posix()
        prefix = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8").split("project(", 1)[0]
        cmake = prefix + "\n".join((
            "project(CageDriver LANGUAGES C)",
            "set(CMAKE_C_STANDARD 23)",
            f'include("{root}/cmake/HuaijinDependencies.cmake")',
            f'hjpost_add_dependencies("{root}")',
            "add_executable(driver driver.c cage.c json.c)",
            "target_link_options(driver PRIVATE -municode)",
            "target_link_libraries(driver PRIVATE hjpost_lua)",
        ))
        (cls.area / "CMakeLists.txt").write_text(cmake, encoding="utf-8")
        cls.build = cls.area / "build"
        engine = shutil.which("cmake.exe") or shutil.which("cmake")
        gcc = shutil.which("gcc.exe")
        if not engine or not gcc:
            raise RuntimeError("CMake and MinGW GCC are required")
        commands = (
            [engine, "-S", str(cls.area), "-B", str(cls.build), "-G", "Ninja",
             f"-DCMAKE_C_COMPILER={gcc}", "-DCMAKE_OBJECT_PATH_MAX=160", "-DHJPOST_OFFLINE=ON"],
            [engine, "--build", str(cls.build), "--target", "driver"],
        )
        for args in commands:
            result = subprocess.run(args, cwd=cls.area, env=cls.env, capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=120)
            if result.returncode:
                raise RuntimeError(result.stdout + result.stderr)
        cls.wsl = shutil.which("wsl.exe")
        cls.guest_error = "WSL Ubuntu-24.04 is required for the guest test"
        cls.guest_area = None
        if cls.wsl:
            options = [cls.wsl, "-d", "Ubuntu-24.04", "--cd", str(cls.area), "--exec"]
            result = subprocess.run(options + ["/usr/bin/pwd"], cwd=cls.area, env=cls.env,
                                    capture_output=True, timeout=20)
            if result.returncode == 0:
                linux = result.stdout.decode("utf-8").strip()
                result = subprocess.run(options + ["/usr/bin/env", f"TMPDIR={linux}", "/usr/bin/cc",
                                        "-std=c2x", "-static", "-DHJPOST_CAGE_GUEST",
                                        "cage.c", "-o", "hjpost-cage-guest"], cwd=cls.area, env=cls.env,
                                        capture_output=True, timeout=30)
                if result.returncode:
                    raise RuntimeError(result.stderr.decode("utf-8", "replace"))
                cls.guest_area = linux
                cls.wsl_args = options

    def setUp(self):
        case = tempfile.TemporaryDirectory(dir=self.area)
        self.addCleanup(case.cleanup)
        self.base = Path(case.name)
        self.directory = self.base / "合成 专用通道"

    def start_host(self, code, path=None):
        return subprocess.Popen([str(self.build / "driver.exe"), code, str(path or self.directory)],
                                cwd=self.base, env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def run_host(self, code, path=None, status=0):
        with self.start_host(code, path) as process:
            try:
                stdout, stderr = process.communicate(timeout=12)
                self.assertEqual(process.returncode, status, (stdout, stderr))
                self.assertEqual(stderr, b"")
                return stdout.decode("utf-8").strip() if status else json.loads(stdout)
            finally:
                self.stop(process)

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    def wait_marker(self, directory, name=BOOT):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if (directory / name).is_file():
                return
            time.sleep(0.02)
        self.fail("Synthetic endpoint did not publish its marker")

    def test_new_directory_and_idle_without_guest(self):
        result = self.run_host(OPEN + 'local line,state=read(50); return {empty=line==nil,state=state}')
        self.assertEqual(result, {"empty": True, "state": "idle"})
        self.assertEqual({path.name for path in self.directory.iterdir()}, {BOOT, HOST_END})

    def test_existing_and_relative_paths_are_refused_without_changes(self):
        self.directory.mkdir()
        sentinel = self.directory / "user-note.txt"
        sentinel.write_bytes(b"synthetic pre-existing content")
        self.assertEqual(self.run_host(OPEN + "return {}", status=1), "cage_directory_exists")
        self.assertEqual(sentinel.read_bytes(), b"synthetic pre-existing content")
        self.assertEqual(set(self.directory.iterdir()), {sentinel})
        self.assertEqual(self.run_host(OPEN + "return {}", Path("relative"), status=1),
                         "cage_invalid_directory")

    def test_host_does_not_accept_non_json_or_multiline(self):
        for i, frame in enumerate(("[]", '{"ok":true}\n{}', '{"broken":tru}', '{"x":"\x1b"}')):
            with self.subTest(frame=frame):
                dest = self.base / f"new{i}"
                lua = json.dumps(frame, ensure_ascii=False).replace(r"\u001b", r"\x1b")
                code = OPEN + "emit(" + lua + "); return {}"
                self.assertEqual(self.run_host(code, dest, status=1), "cage_invalid_frame")
                self.assertEqual({p.name for p in dest.iterdir()}, {BOOT, HOST_END})

    def test_malformed_consumed_name_is_preserved_and_error_is_short(self):
        with self.start_host(OPEN + "read(5000); return {}") as host:
            try:
                self.wait_marker(self.directory)
                (self.directory / CLAIM).touch(exist_ok=False)
                datum = self.directory / "g-00000001.data"
                foreign = b'synthetic unrelated file\n'
                datum.write_bytes(foreign)
                (self.directory / "g-00000001.ready").touch(exist_ok=False)
                stdout, stderr = host.communicate(timeout=10)
                self.assertEqual(host.returncode, 1)
                self.assertEqual(stdout.strip(), b"mcp_input_invalid")
                self.assertEqual(stderr, b"")
                self.assertEqual(datum.read_bytes(), foreign)
            finally:
                self.stop(host)

    def test_outbound_file_is_pinned_until_guest_acknowledges(self):
        code = OPEN + 'emit(hj.json({sent=true})); local _,state=read(6000); return {state=state}'
        with self.start_host(code) as host:
            try:
                self.wait_marker(self.directory, "h-00000001.ready")
                datum = self.directory / "h-00000001.data"
                user_file = self.base / "separate-note.txt"
                user_file.write_bytes(b"synthetic user-owned bytes")
                with self.assertRaises(PermissionError):
                    user_file.replace(datum)
                self.assertEqual(user_file.read_bytes(), b"synthetic user-owned bytes")
                for name in (CLAIM, "h-00000001.ack", GUEST_END):
                    (self.directory / name).touch(exist_ok=False)
                stdout, stderr = host.communicate(timeout=10)
                self.assertEqual(host.returncode, 0, (stdout, stderr))
                self.assertEqual(json.loads(stdout), {"state": "eof"})
                self.assertFalse(datum.exists())
            finally:
                self.stop(host)

    def test_host_refuses_to_walk_reparse_directory(self):
        actual = self.base / "synthetic-target"
        actual.mkdir()
        alias = self.base / "synthetic-link"
        try:
            alias.symlink_to(actual, target_is_directory=True)
        except OSError:
            engine = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
            command = f'"{engine}" /d /v:off /s /c "mklink /J "{alias}" "{actual}""'
            result = subprocess.run(command, executable=str(engine), cwd=self.base,
                                    env=self.env, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_host(OPEN + "return {}", alias / "new", status=1),
                         "cage_unsafe_directory")
        self.assertEqual(list(actual.iterdir()), [])

    def test_bidirectional_unicode_eof_and_exclusive_guest(self):
        if self.guest_area is None:
            self.skipTest(self.guest_error)
        code = OPEN + '''
            local line, state=read(0)
            assert(line==nil and state=="idle")
            for turn=1,4 do
                local frame=assert(read(8000))
                local text=hj.decode(frame).text
                if turn==4 then emit(hj.json({size=#text}))
                else emit(hj.json({echo=text})) end
            end
            local empty,status=read(8000)
            assert(empty==nil and status=="eof")
            return {closed=true}
        '''
        mapped = self.guest_area + "/" + self.directory.relative_to(self.area).as_posix()
        args = self.wsl_args + ["./hjpost-cage-guest", mapped]
        with self.start_host(code) as host:
            try:
                self.wait_marker(self.directory)
                notices = ["来自隔离测试🙂", "随后到达", "最后一条"]
                request = "".join(json.dumps({"text": line}, ensure_ascii=False) + "\n"
                                  for line in notices).encode("utf-8")
                maximum = 1024 * 1024 - len(b'{"text":""}')
                request += b'{"text":"' + b"z" * maximum + b'"}\r\n'
                guest = subprocess.run(args, input=request, cwd=self.base, env=self.env,
                                       capture_output=True, timeout=25)
                self.assertEqual(guest.returncode, 0, guest.stderr)
                self.assertEqual(guest.stderr, b"")
                self.assertEqual([json.loads(line) for line in guest.stdout.splitlines()],
                                 [{"echo": line} for line in notices] + [{"size": maximum}])
                stdout, stderr = host.communicate(timeout=10)
                self.assertEqual(host.returncode, 0, (stdout, stderr))
                self.assertEqual(json.loads(stdout), {"closed": True})
                self.assertEqual(stderr, b"")
                duplicate = subprocess.run(args, stdin=subprocess.DEVNULL, cwd=self.base,
                                           env=self.env, capture_output=True, timeout=10)
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertEqual(duplicate.stdout, b"")
                self.assertEqual({p.name for p in self.directory.iterdir()},
                                 {BOOT, CLAIM, HOST_END, GUEST_END})
            finally:
                self.stop(host)

    def test_guest_discovers_delayed_frames_and_eof_without_negative_opens(self):
        if self.guest_area is None:
            self.skipTest(self.guest_error)
        (self.area / "observe-opens.c").write_text(OBSERVE_OPENS, encoding="ascii")
        compile_guest = self.wsl_args + [
            "/usr/bin/env", f"TMPDIR={self.guest_area}", "/usr/bin/cc", "-std=c2x", "-static",
            "-DHJPOST_CAGE_GUEST", "cage.c", "observe-opens.c",
            "-Wl,--wrap=openat", "-Wl,--wrap=readdir", "-Wl,--wrap=fstat",
            "-o", "observed-cage-guest",
        ]
        compiled = subprocess.run(compile_guest, cwd=self.area, env=self.env, capture_output=True,
                                  timeout=30)
        self.assertEqual(compiled.returncode, 0, compiled.stderr)
        self.directory.mkdir()
        (self.directory / BOOT).touch(exist_ok=False)
        mapped = self.guest_area + "/" + self.directory.relative_to(self.area).as_posix()
        guest_args = self.wsl_args + ["./observed-cage-guest", mapped]
        with subprocess.Popen(guest_args, cwd=self.base, env=self.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as guest:
            def wait_for(name):
                path = self.directory / name
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if path.is_file():
                        return path
                    if guest.poll() is not None:
                        self.fail(guest.stderr.read().decode("utf-8", "replace"))
                    time.sleep(0.02)
                self.fail(f"Expected synthetic peer file was not published: {name}")

            try:
                guest.stdin.write(b'{"sent":1}\n{"sent":2}\n')
                guest.stdin.close()
                guest.stdin = None
                for seq in (1, 2):
                    prefix = f"g-{seq:08x}"
                    commit = wait_for(prefix + ".ready")
                    data = self.directory / (prefix + ".data")
                    self.assertEqual(json.loads(data.read_bytes()), {"sent": seq})
                    if seq == 1:
                        wait_for("fixture-held")
                    data.unlink()
                    commit.unlink()
                    if seq == 1:
                        (self.directory / "fixture-release").touch(exist_ok=False)
                wait_for(GUEST_END)

                for seq in (1, 2):
                    prefix = f"h-{seq:08x}"
                    data = self.directory / (prefix + ".data")
                    data.write_bytes(json.dumps({"received": seq}).encode("utf-8") + b"\n")
                    commit = self.directory / (prefix + ".ready")
                    commit.touch(exist_ok=False)
                    if seq == 2:
                        (self.directory / HOST_END).touch(exist_ok=False)
                    ack = wait_for(prefix + ".ack")
                    data.unlink()
                    commit.unlink()
                    ack.unlink()
                stdout, stderr = guest.communicate(timeout=10)
                self.assertEqual(guest.returncode, 0, (stdout, stderr))
                self.assertEqual(stderr, b"")
                self.assertEqual([json.loads(line) for line in stdout.splitlines()],
                                 [{"received": 1}, {"received": 2}])
                (self.directory / "fixture-held").unlink()
                (self.directory / "fixture-release").unlink()
                self.assertEqual({p.name for p in self.directory.iterdir()},
                                 {BOOT, CLAIM, HOST_END, GUEST_END})
            finally:
                self.stop(guest)

    def test_guest_times_out_if_previous_ready_marker_is_never_consumed(self):
        if self.guest_area is None:
            self.skipTest(self.guest_error)
        self.directory.mkdir()
        (self.directory / BOOT).touch(exist_ok=False)
        mapped = self.guest_area + "/" + self.directory.relative_to(self.area).as_posix()
        guest = subprocess.run(self.wsl_args + ["./hjpost-cage-guest", mapped],
                               input=b'{"sent":1}\n{"sent":2}\n', cwd=self.base, env=self.env,
                               capture_output=True, timeout=20)
        self.assertEqual(guest.returncode, 1)
        self.assertEqual(guest.stdout, b"")
        self.assertEqual(guest.stderr, b"cage_write_timeout\n")
        self.assertEqual(json.loads((self.directory / "g-00000001.data").read_bytes()), {"sent": 1})
        self.assertEqual({p.name for p in self.directory.iterdir()},
                         {BOOT, CLAIM, GUEST_END, "g-00000001.data", "g-00000001.ready"})


if __name__ == "__main__":
    unittest.main()
