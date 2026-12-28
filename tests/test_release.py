"""Behavior checks for PKG-01 through PKG-04 with synthetic inputs."""
from pathlib import Path
import hashlib
import io
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
CHECKOUT_FILES = ["README.md", "tools/public-files.txt", "tools/release.py"]
RUNTIME_TOOLS = ["tools/codex_probe.py", "tools/codex_roster.py"]
RUNTIME_LUA = [
    f"lua/{name}.lua"
    for name in ("cli", "codex", "common", "hosts", "mail", "main", "policy", "registry", "service")
]
V3_ENTRY_FILES = ("lua/cli.lua", "lua/hosts.lua", "src/v2/session.c")
DEPENDENCY_RULES = "cmake/HuaijinDependencies.cmake"
DEPENDENCY_ARCHIVES = ("cJSON-1.7.19.tar.gz", "lua-5.5.1.tar.gz", "sqlite-amalgamation-3550000.zip")
SOURCE = "huaijin-post-source.zip"
RUNTIME = "huaijin-post-runtime.zip"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        fixture_home = PROJECT / ".local" / "v3" / "package"
        fixture_home.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=fixture_home)
        self.addCleanup(self.tmp.cleanup)
        self.sandbox = Path(self.tmp.name)
        self.root = self.sandbox / "取样 checkout"
        self.root.mkdir()
        self.write("README.md", "Public source example.\n")
        self.write("tools/release.py", (PROJECT / "tools" / "release.py").read_bytes())
        self.manifest(CHECKOUT_FILES)

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, str):
            value = value.encode("utf-8")
        path.write_bytes(value)
        return path

    def manifest(self, names):
        self.write("tools/public-files.txt", "\n".join(names) + "\n")

    def runtime_fixture(self, tools=RUNTIME_TOOLS):
        self.manifest([*CHECKOUT_FILES, "src/main.c", *tools])
        for index, name in enumerate(tools):
            self.write(name, f"# Public fixture tool {index}\n")

    def copy_public_checkout(self):
        names = (PROJECT / "tools/public-files.txt").read_text(encoding="utf-8").splitlines()
        files = {name: (PROJECT / name).read_bytes() for name in names if name}
        for name, raw in files.items():
            self.write(name, raw)
        return files

    def v3_release_fixture(self):
        self.runtime_fixture()
        names = (self.root / "tools/public-files.txt").read_text(encoding="utf-8").splitlines()
        self.manifest([
            *names, *RUNTIME_LUA, DEPENDENCY_RULES, "CMakeLists.txt", "THIRD_PARTY.md",
            "src/v2/main.c", "src/v2/session.c",
        ])
        for name in RUNTIME_LUA:
            self.write(name, "return {}\n")
        self.write(DEPENDENCY_RULES, (PROJECT / DEPENDENCY_RULES).read_bytes())
        self.write("CMakeLists.txt", "# Synthetic build metadata.\n")
        self.write("THIRD_PARTY.md", "Public fixture notices.\n")
        self.write("src/v2/main.c", "int main(void) { return 0; }\n")
        self.write("src/v2/session.c", "int fixture_session(void) { return 0; }\n")
        self.write("src/main.c", "int main(void) { return 0; }\n")

    def release(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(self.root / "tools" / "release.py"), *args],
            cwd=self.sandbox, capture_output=True, text=True, encoding="utf-8",
            check=False, timeout=240,
        )

    def artifacts(self, name=SOURCE, output="dist"):
        archive = self.root / output / name
        digest = archive.with_name(archive.name + ".sha256")
        return archive, digest

    def assert_package(self, result, name=SOURCE, output="dist"):
        archive, digest = self.artifacts(name, output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(archive.is_file(), "PKG-01 expected the requested artifact")
        payload = archive.read_bytes()
        self.assertEqual(
            digest.read_text(encoding="ascii").split(),
            [hashlib.sha256(payload).hexdigest(), archive.name],
        )
        return payload

    def assert_withheld(self, result, name=SOURCE, output="dist"):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        for path in self.artifacts(name, output):
            self.assertFalse(path.exists() or path.is_symlink(), path.name)

    def test_pkg01_exact_contents_reproducibility_and_rebuild(self):
        self.write(".local/真实记录.txt", "private simulator state")
        self.write("history.sqlite", b"database fixture")
        self.write("local.ini", b"configuration fixture")
        self.write("logs/secret.log", b"log fixture")
        self.write("src/unlisted.c", "int ignored;\n")
        first = self.assert_package(self.release())
        os.utime(self.root / "README.md", None)
        second = self.assert_package(self.release("--output-dir", "another-output"), output="another-output")
        self.assertEqual(first, second)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            self.assertEqual(archive.namelist(), CHECKOUT_FILES)
            extracted = self.sandbox / "extract"
            archive.extractall(extracted)
        result = subprocess.run(
            [sys.executable, "-B", str(extracted / "tools" / "release.py")],
            cwd=self.sandbox, capture_output=True, check=False, timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((extracted / "dist" / SOURCE).read_bytes(), first)

    def test_pkg02_public_samples_and_unlisted_private_state(self):
        sample = 'Contact docs@example.invalid. account_id="example-account-01"\n'
        self.write("README.md", sample)
        private = "sk-" + "p" * 44
        self.write(".local/cache.json", private)
        payload = self.assert_package(self.release())
        self.assertNotIn(private.encode(), payload)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.read("README.md").decode(), sample)

    def test_pkg01_git_line_endings_produce_identical_source_zip(self):
        normal = b"first public line\nsecond line\n"
        self.write("README.md", normal.replace(b"\n", b"\r\n"))
        first = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            self.assertEqual(archive.read("README.md"), normal)
        self.write("README.md", normal)
        self.assertEqual(first, self.assert_package(self.release()))

    def test_pkg01_full_release_manifest_round_trip(self):
        files = self.copy_public_checkout()
        payload = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.namelist(), sorted(files))
            for name, raw in files.items():
                self.assertEqual(archive.read(name), raw.replace(b"\r\n", b"\n"))

    def test_pkg01_v3_public_inputs_and_pkg03_lua_scan(self):
        self.v3_release_fixture()
        snake = "thread_" + "id"
        camel = "thread" + "Id"
        self.write("lua/codex.lua", f"return {{{snake} = row.id, {camel} = target}}\n")
        slash = chr(92) * 2
        self.write("src/v2/main.c", '#include <wchar.h>\n'
                   f'const wchar_t suffix[] = L"{slash}lua{slash}policy.lua";\n'
                   'int main(void) { return 0; }\n')
        self.write(".local/邮局测试.db", b"private fixture")
        payload = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertIn("src/v2/main.c", archive.namelist())
            self.assertIn(DEPENDENCY_RULES, archive.namelist())
            self.assertIn("THIRD_PARTY.md", archive.namelist())
            self.assertEqual([name for name in archive.namelist() if name.startswith("lua/")], RUNTIME_LUA)
            self.assertIn("src/v2/session.c", archive.namelist())
            self.assertNotIn(".local/邮局测试.db", archive.namelist())
        opaque = "sk-" + "p" * 44
        self.write("lua/cli.lua", f'local fixture = "{opaque}"\nreturn {{}}\n')
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("credential at lua/cli.lua:1", result.stderr)
        self.assertNotIn(opaque, result.stdout + result.stderr)

    def test_pkg03_v2_source_syntax_keeps_sensitive_literals_blocked(self):
        self.v3_release_fixture()
        number = "8" * 12
        self.write("lua/mail.lua", f'return {{thread_id = {number}}}\n')
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("account-id at lua/mail.lua:1", result.stderr)
        self.write("lua/mail.lua", "return {}\n")
        slash = chr(92) * 2
        private = f"{slash * 2}box{slash}share{slash}fixture"
        self.write("src/v2/main.c", f'const char *sample = "{private}";\n')
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("local-path at src/v2/main.c:1", result.stderr)
        self.assertNotIn(private, result.stdout + result.stderr)

    def test_pkg03_v2_offline_archive_digest_mismatch_blocks_before_build(self):
        self.v3_release_fixture()
        cache = ".local/v2/deps/archives/"
        self.write(cache + DEPENDENCY_ARCHIVES[0], b"wrong archive fixture")
        result = self.release("--runtime", "--offline")
        self.assert_withheld(result, RUNTIME)
        self.assertIn("dependency-digest", result.stderr)
        self.assertNotIn("wrong archive fixture", result.stdout + result.stderr)

    def test_pkg03_runtime_requires_all_v3_entry_files(self):
        self.v3_release_fixture()
        manifest = self.root / "tools/public-files.txt"
        names = manifest.read_text(encoding="utf-8").splitlines()
        for missing in V3_ENTRY_FILES:
            with self.subTest(missing=missing):
                self.manifest([name for name in names if name != missing])
                result = self.release("--runtime", "--offline")
                self.assert_withheld(result, RUNTIME)
                self.assertIn("incomplete-manifest", result.stderr)

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("cmake", "ninja", "gcc")), "native build tools unavailable")
    def test_pkg01_v3_synthetic_runtime_cmake_and_archive(self):
        self.v3_release_fixture()
        configure = (PROJECT / "CMakeLists.txt").read_text(encoding="utf-8").partition("\nproject(")[0]
        self.write(
            "CMakeLists.txt",
            configure + "\nproject(runtime_fixture LANGUAGES C)\n"
            "add_executable(hjpost src/v2/main.c src/v2/session.c)\n"
            "add_executable(huaijin-post src/main.c)\n",
        )
        self.write(
            "src/v2/main.c",
            '#include <stdio.h>\nint fixture_session(void);\n'
            'int main(void) { puts("fixture-v3"); return fixture_session(); }\n',
        )
        self.write("lua/cli.lua", 'return {role = "fixture-cli"}\n')
        self.write("lua/hosts.lua", 'return {role = "fixture-hosts"}\n')
        rules = []
        for name in DEPENDENCY_ARCHIVES:
            contents = name.encode("ascii")
            self.write(f".local/v2/deps/archives/{name}", contents)
            digest = hashlib.sha256(contents).hexdigest()
            rules.append(f'hjpost_fetch_dependency("${{cache}}" "https://example.invalid/{name}" "{name}" SHA256 "{digest}")')
        self.write(DEPENDENCY_RULES, "\n".join(rules) + "\n")
        self.write("lua/desktop-cache.lua", 'return {private = true}\n')
        payload = self.assert_package(self.release("--runtime", "--offline"), RUNTIME)
        v1_app = "huaijin-post.exe" if os.name == "nt" else "huaijin-post"
        v3_app = "hjpost.exe" if os.name == "nt" else "hjpost"
        unpacked = self.sandbox / "合成运行 包"
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.namelist(), sorted(
                ["README.md", "THIRD_PARTY.md", v1_app, v3_app, *RUNTIME_LUA, *RUNTIME_TOOLS]
            ))
            for name in V3_ENTRY_FILES[:2]:
                self.assertEqual(archive.read(name), (self.root / name).read_bytes())
            archive.extractall(unpacked)
        app = unpacked / v3_app
        app.chmod(0o755)
        proc = subprocess.run([str(app)], cwd=self.sandbox, capture_output=True, check=True, timeout=10)
        self.assertEqual(proc.stdout.splitlines(), [b"fixture-v3"])

    def test_pkg03_secret_markers_withhold_stale_publication_without_leaking(self):
        cases = {
            "credential": ("api_key", "sk-" + "p" * 44),
            "local-path": ("path", "Z:" + r"\Users\ghost account\private.txt"),
            "account-id": ("account_id", "unlisted-" + "8" * 12),
            "transcript": ("transcript", "synthetic copy".replace("synthetic", "withheld") + " from a conversation"),
            "embedded-archive": ("sample", "UEs" + "DB" + "BQA" * 8),
        }
        for category, (key, value) in cases.items():
            with self.subTest(category=category):
                self.write("README.md", "Public source example.\n")
                self.assert_package(self.release())
                self.write("README.md", f'Public title.\n{key}="{value}"\n')
                result = self.release()
                self.assert_withheld(result)
                self.assertIn(category, result.stderr)
                self.assertIn("README.md:2", result.stderr)
                self.assertNotIn(value, result.stderr + result.stdout)

    def test_pkg03_nested_zip_and_non_utf8_text(self):
        embedded = io.BytesIO()
        with zipfile.ZipFile(embedded, "w") as archive:
            archive.writestr("private.txt", "example")
        for payload in (embedded.getvalue(), b"ordinary\n\xff\x00hidden\n", b"text\r\n\x1a"):
            with self.subTest(prefix=payload[:4]):
                self.write("README.md", payload)
                self.assert_withheld(self.release())

    def test_pkg03_generic_auth_assignments_and_unicode_paths(self):
        values = (
            ("credential", "Authorization: ", "Bearer " + "opaque" * 4),
            ("credential", "Endpoint: ", "https://" + "account" + ":" + "opaque" * 4 + "@example.invalid"),
            ("credential", "Endpoint: ", "https://" + "opaque" * 4 + "@example.invalid"),
            ("credential", "Endpoint: ", "https://example.invalid/?token=" + "opaque" * 4 + "&page=1"),
            ("credential", "token=", "opaque" * 4),
            ("credential", "secret=", "opaque" * 4),
            ("local-path", "Location: ", "/" + "Users" + "/虚构用户/内部记录.txt"),
        )
        for category, prefix, value in values:
            with self.subTest(category=category, prefix=prefix):
                self.write("README.md", prefix + value + "\n")
                result = self.release()
                self.assert_withheld(result)
                self.assertIn(category, result.stderr)
                self.assertIn("README.md:1", result.stderr)
                self.assertNotIn(value, result.stdout + result.stderr)

    def test_pkg03_manifest_path_errors_are_fail_closed(self):
        self.write("src/a.c", "int value;\n")
        for entry in (
            "../outside.txt", "src/../README.md", "src\\a.c", "Q:" + "/secret.c",
            "missing.c", "src/missing.c", "README.md", "readme.md",
            ".local/cache.c", "src/LPT1.c", "src/a.c:secret", "src/a.c.",
        ):
            with self.subTest(entry=entry):
                self.manifest([*CHECKOUT_FILES, entry])
                result = self.release()
                self.assert_withheld(result)
                self.assertNotIn(entry, result.stdout)
                self.assertIn("manifest", result.stderr)

    def test_pkg03_input_file_and_directory_links(self):
        external = self.sandbox / "outside.c"
        external.write_text("int outside;\n", encoding="utf-8")
        (self.root / "src").mkdir()
        linked_file = self.root / "src" / "link.c"
        os.link(external, linked_file)
        self.manifest([*CHECKOUT_FILES, "src/link.c"])
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("unsafe-input", result.stderr)
        linked_file.unlink()
        (self.root / "src").rmdir()
        outside = self.sandbox / "linked dir"
        outside.mkdir()
        (outside / "main.c").write_text("int private_value;\n", encoding="utf-8")
        if os.name == "nt":
            command = ["cmd", "/d", "/c", "mklink", "/J", str(self.root / "src"), str(outside)]
            subprocess.run(command, capture_output=True, check=True)
        else:
            (self.root / "src").symlink_to(outside, target_is_directory=True)
        try:
            self.manifest([*CHECKOUT_FILES, "src/main.c"])
            self.assert_withheld(self.release())
        finally:
            if os.name == "nt":
                (self.root / "src").rmdir()
            else:
                (self.root / "src").unlink()
        self.assertTrue((outside / "main.c").exists())

    def test_pkg03_output_escape_and_directory_link(self):
        external = self.sandbox / "outside-output"
        external.mkdir()
        guard = external / SOURCE
        guard.write_bytes(b"external sentinel")
        for output in ("../outside-output", str(external)):
            result = self.release("--output-dir", output)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(output, result.stderr)
            self.assertEqual(guard.read_bytes(), b"external sentinel")
        if os.name == "nt":
            command = ["cmd", "/d", "/c", "mklink", "/J", str(self.root / "dist"), str(external)]
            subprocess.run(command, capture_output=True, check=True)
        else:
            (self.root / "dist").symlink_to(external, target_is_directory=True)
        try:
            self.assertNotEqual(self.release().returncode, 0)
        finally:
            if os.name == "nt":
                (self.root / "dist").rmdir()
            else:
                (self.root / "dist").unlink()
        self.assertEqual(guard.read_bytes(), b"external sentinel")

    def test_pkg04_scanner_fault_and_bytes_changed_after_staging(self):
        run_release = runpy.run_path(str(self.root / "tools" / "release.py"))["main"]
        code = run_release.__globals__
        for fault in ("scanner", "archive"):
            with self.subTest(fault=fault):
                self.assert_package(self.release())
                if fault == "scanner":
                    target = "scan_text"

                    def mutate(*args, **kwargs):
                        raise RuntimeError("withheld scanner internals")
                else:
                    target = "verify_zip"
                    verify = code[target]

                    def mutate(*args, **kwargs):
                        result = verify(*args, **kwargs)
                        final = self.artifacts()[0]
                        if final.is_file():
                            with final.open("ab") as stream:
                                stream.write(b"changed after verification")
                        return result
                with patch.dict(code, {target: mutate}):
                    with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                        result = run_release([])
                self.assertNotEqual(result, 0)
                self.assertFalse(any(path.exists() for path in self.artifacts()))
                self.assertNotIn("withheld scanner internals", stderr.getvalue())

    @unittest.skipUnless(shutil.which("gcc"), "GCC unavailable for runtime fixture")
    def test_pkg01_runtime_build_rejects_external_project_dependency(self):
        self.runtime_fixture()
        self.write(".local/v3/package/private.h", '#define FIXTURE_TEXT "not on the public list"\n')
        self.write("src/main.c", '#include <stdio.h>\n#include "../../private.h"\n'
                   'int main(void) { puts(FIXTURE_TEXT); }\n')
        result = self.release("--runtime")
        self.assert_withheld(result, RUNTIME)
        self.assertIn("runtime-dependency", result.stderr)

    def test_pkg03_binary_scan_wide_path_endianness_and_alignment(self):
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        scan = release["scan_binary"]
        private_path = "Q:" + chr(92).join(("", "测试", "归档"))
        for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
            for offset in range(4):
                with self.subTest(encoding=encoding, offset=offset):
                    prefix = b"MZ" + b"\x00" * offset
                    scan("fixture.exe", prefix + "例子：公开的中文字符串".encode(encoding))
                    with self.assertRaises(release["ReleaseError"]) as error:
                        scan("fixture.exe", prefix + private_path.encode(encoding))
                    self.assertEqual(str(error.exception), f"local-path at fixture.exe:byte {len(prefix)}")

    @unittest.skipUnless(shutil.which("gcc"), "GCC unavailable for runtime fixture")
    def test_pkg03_runtime_wide_unicode_sample_retained_and_local_path_blocked(self):
        self.runtime_fixture()
        source = '#include <wchar.h>\nwchar_t volatile fixture[] = {};\n' \
                 'int main(void) {{ return fixture[0] == 0; }}\n'
        self.write("src/main.c", source.format('L"公开示例" L"归档"'))
        self.assert_package(self.release("--runtime"), RUNTIME)
        self.write("src/main.c", source.format(r'L"Q" L":\\" L"\u6d4b\u8bd5" L"\\" L"\u5f52\u6863"'))
        result = self.release("--runtime")
        self.assert_withheld(result, RUNTIME)
        self.assertIn("local-path at huaijin-post", result.stderr)
        self.assertNotIn("测试", result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("gcc"), "GCC unavailable for runtime fixture")
    def test_pkg01_runtime_rebuild_and_pkg03_compiled_strings(self):
        self.runtime_fixture()
        self.write("src/main.c", '#include <stdio.h>\nint main(void) { puts("public"); }\n')
        self.write("huaijin-post.exe", b"untrusted existing runtime")
        payload = self.assert_package(self.release("--runtime"), RUNTIME)
        self.assertEqual(payload, self.assert_package(self.release("--runtime"), RUNTIME))
        executable = "huaijin-post.exe" if os.name == "nt" else "huaijin-post"
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.namelist(), ["README.md", executable, *RUNTIME_TOOLS])
            self.assertIn(b"public", archive.read(executable))
            self.assertNotIn(b"untrusted existing runtime", archive.read(executable))
            installed = self.sandbox / "installed executable"
            archive.extractall(installed)
        app = installed / executable
        app.chmod(0o755)
        result = subprocess.run([str(app)], cwd=self.sandbox, capture_output=True, check=True, timeout=10)
        self.assertEqual(result.stdout.splitlines(), [b"public"])
        self.write("src/main.c", '#include <stdio.h>\nint main(void) { puts("sk-" "' + "p" * 44 + '"); }\n')
        result = self.release("--runtime")
        self.assert_withheld(result, RUNTIME)
        self.assertIn("credential", result.stderr)
        self.assertNotIn("p" * 44, result.stderr)

    @unittest.skipUnless(shutil.which("gcc"), "GCC unavailable for runtime fixture")
    def test_pkg01_runtime_requires_both_experiment_tools(self):
        self.write("src/main.c", "int main(void) { return 0; }\n")
        for tool in RUNTIME_TOOLS:
            with self.subTest(tool=tool):
                self.runtime_fixture([tool])
                result = self.release("--runtime")
                self.assert_withheld(result, RUNTIME)
                self.assertIn("incomplete-manifest", result.stderr)

    @unittest.skipUnless(shutil.which("gcc"), "GCC unavailable for runtime fixture")
    def test_pkg01_full_runtime_archive_includes_working_tool_entrypoints(self):
        files = self.copy_public_checkout()
        cache = ".local/v2/deps/archives/"
        for name in DEPENDENCY_ARCHIVES:
            path = PROJECT / (cache + name)
            if not path.is_file():
                self.skipTest("V2 offline dependency archives unavailable")
            self.write(cache + name, path.read_bytes())
        if not all(shutil.which(tool) for tool in ("cmake", "ninja")):
            self.skipTest("CMake or Ninja unavailable")
        payload = self.assert_package(self.release("--runtime", "--offline"), RUNTIME)
        executable = "huaijin-post.exe" if os.name == "nt" else "huaijin-post"
        v2_executable = "hjpost.exe" if os.name == "nt" else "hjpost"
        unpacked = self.sandbox / "运行 包"
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            public_text = ["README.md", "THIRD_PARTY.md", *RUNTIME_TOOLS, *RUNTIME_LUA]
            self.assertEqual(archive.namelist(), sorted([*public_text, executable, v2_executable]))
            for member in public_text:
                self.assertEqual(archive.read(member), files[member].replace(b"\r\n", b"\n"))
            archive.extractall(unpacked)
        app = unpacked / v2_executable
        app.chmod(0o755)
        result = subprocess.run([str(app), "--help"], cwd=self.sandbox, capture_output=True, check=True, timeout=10)
        self.assertIn(b"hjpost", result.stdout)
        for tool in RUNTIME_TOOLS:
            result = subprocess.run(
                [sys.executable, "-B", str(unpacked / tool), "--help"],
                cwd=unpacked, capture_output=True, check=True, timeout=10,
            )
            self.assertIn(b"usage:", result.stdout)


if __name__ == "__main__":
    unittest.main()
