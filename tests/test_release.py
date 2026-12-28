"""Behavior checks for PKG-01 through PKG-04 with synthetic inputs."""
from pathlib import Path
import hashlib
import io
import json
import os
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib


PROJECT = Path(__file__).resolve().parents[1]
CHECKOUT_FILES = ["README.md", "tools/public-files.txt", "tools/release.py"]
RUNTIME_TOOLS = ["tools/codex_probe.py", "tools/codex_roster.py"]
RUNTIME_LUA = [
    f"lua/{name}.lua"
    for name in (
        "bridge", "cage_gui", "cli", "codex", "common", "gui", "gui_app", "gui_status",
        "hosts", "mail", "main", "mcp", "policy",
        "provider", "registry", "service", "station",
    )
]
V4_LUA = ("lua/bridge.lua", "lua/mcp.lua", "lua/provider.lua", "lua/station.lua")
V5_LUA = ("lua/cage_gui.lua", "lua/gui.lua", "lua/gui_app.lua", "lua/gui_status.lua")
V4_ENTRY_FILES = (*V4_LUA, "src/v2/adapter.c", "src/v2/cage.c", "src/v2/platforms.c")
STORAGE_TEST_FILES = (
    "tests/test_v4_idle.py", "tests/test_v4_reads.py", "tests/test_v4_service_contention.py",
    "tests/test_v4_writer.py",
)
V5_TEST_FILES = (
    "tests/test_v5_bridge.py", "tests/test_v5_cage_gui.py", "tests/test_v5_gui.py", "tests/test_v5_gui_app.py",
    "tests/test_v5_status.py",
)
ANTIGRAVITY_CLI_EXAMPLE = "tools/antigravity/antigravity-cli.config.example.json"
CLI_EXAMPLE_FIXTURE = (
    b'{"post_exe":"<ABSOLUTE_EXECUTABLE>","post_home":"<POST_HOME>","state_dir":"<STATE_DIR>",'
    b'"project_id":"<PROJECT_ID>","seats":['
    b'{"server":"<SERVER_A>","native_id":"<NATIVE_A>","thread_id":"<THREAD_A>",'
    b'"role":"<ROLE_A>","identity":"<IDENTITY_A>"},'
    b'{"server":"<SERVER_B>","native_id":"<NATIVE_B>","thread_id":"<THREAD_B>",'
    b'"role":"<ROLE_B>","identity":"<IDENTITY_B>"}]}\n'
)
ANTIGRAVITY_RUNTIME = (
    "tools/antigravity/antigravity-desktop-sidecar.ps1",
    "tools/antigravity/antigravity-desktop.config.example.json",
    "tools/antigravity/antigravity-desktop.integration.md",
    "tools/antigravity/antigravity-desktop.sidecar.example.json",
    ANTIGRAVITY_CLI_EXAMPLE,
)
ANTIGRAVITY_TEST = "tests/test_v5_antigravity.py"
DSH_RUNTIME = (
    "tools/dsh/index.mjs", "tools/dsh/native-proof.mjs", "tools/dsh/post-pipe.mjs",
    "tools/dsh/seat.mjs", "tools/dsh/package.json", "tools/dsh/README.md",
    "tools/dsh/desktop-profile.patch.example.yml",
)
GROK_RUNTIME = ("tools/grok/grok_cloud.py",)
CAGE_RUNTIME = (
    "tools/cage/README.md", "tools/cage/claude-cage.mcp.example.json", "tools/cage/guest-launcher.sh",
)
CAGE_MEMBER = "tools/cage/hjpost-cage-guest"
CAGE_CHECKSUM = CAGE_MEMBER + ".sha256"
CAGE_INPUT = ".local/g6/package/guest/hjpost-cage-guest-musl"
MUSL_COPYRIGHT = "licenses/musl-COPYRIGHT.txt"
MUSL_FIXTURE = b"Public license fixture. contact@" + b"fixture-maintainer.example.com\n"
PLATFORM_BUNDLES = (
    (ANTIGRAVITY_RUNTIME, (ANTIGRAVITY_TEST,)),
    (DSH_RUNTIME, ("tools/dsh/adapter.test.mjs", "tests/test_v5_dsh.py")),
    (GROK_RUNTIME, ("tests/test_v5_grok.py",)),
    (CAGE_RUNTIME, ("tests/test_v5_cage_launcher.py",)),
)
PLATFORM_RUNTIME = tuple(name for runtime, _ in PLATFORM_BUNDLES for name in runtime)
PLATFORM_SOURCE_ONLY = tuple(name for _, source_only in PLATFORM_BUNDLES for name in source_only)
DEPENDENCY_RULES = "cmake/HuaijinDependencies.cmake"
DEPENDENCY_ARCHIVES = ("cJSON-1.7.19.tar.gz", "lua-5.5.1.tar.gz", "sqlite-amalgamation-3550000.zip")
SOURCE = "huaijin-post-source.zip"
RUNTIME = "huaijin-post-runtime.zip"
PNG = "assets/hjpost.png"
ICO = "assets/hjpost.ico"
RESOURCE = "src/v2/hjpost.rc"
ICONS = (PNG, ICO)


def tiny_icon():
    def chunk(name, content):
        body = name + content
        return struct.pack(">I", len(content)) + body + struct.pack(">I", zlib.crc32(body))

    png = (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\x34\x59\x78\xff")) + chunk(b"IEND", b"")
    )
    ico = struct.pack("<HHHBBBBHHII", 0, 1, 1, 1, 1, 0, 0, 1, 32, len(png), 22) + png
    return {PNG: png, ICO: ico}


def static_guest_fixture():
    header_size, program_size = 64, 56
    base = 0x400000
    code = b"\x31\xff\xb8\x3c\x00\x00\x00\x0f\x05"
    size = header_size + program_size + len(code)
    ident = b"\x7fELF\x02\x01\x01\x00" + bytes(8)
    header = struct.pack(
        "<16sHHIQQQIHHHHHH", ident, 2, 62, 1, base + header_size + program_size,
        header_size, 0, 0, header_size, program_size, 1, 0, 0, 0,
    )
    load = struct.pack("<IIQQQQQQ", 1, 5, 0, base, base, size, size, 4096)
    return header + load + code


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        fixture_home = PROJECT / ".local" / "g6" / "package"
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

    def native_release_fixture(self):
        self.runtime_fixture()
        names = (self.root / "tools/public-files.txt").read_text(encoding="utf-8").splitlines()
        icons = tiny_icon()
        self.manifest([
            *names, *RUNTIME_LUA, *STORAGE_TEST_FILES, *V5_TEST_FILES, *icons, RESOURCE,
            *PLATFORM_RUNTIME, *PLATFORM_SOURCE_ONLY,
            DEPENDENCY_RULES, "CMakeLists.txt", "THIRD_PARTY.md", MUSL_COPYRIGHT,
            "src/v2/main.c", "src/v2/session.c", "src/v2/adapter.c", "src/v2/cage.c", "src/v2/platforms.c",
        ])
        for name in RUNTIME_LUA:
            self.write(name, "return {}\n")
        for name in (*STORAGE_TEST_FILES, *V5_TEST_FILES):
            self.write(name, "# Synthetic regression source fixture.\n")
        for name in (*PLATFORM_RUNTIME, *PLATFORM_SOURCE_ONLY):
            self.write(name, "{}\n" if name.endswith(".json") else "\n")
        self.write(ANTIGRAVITY_CLI_EXAMPLE, CLI_EXAMPLE_FIXTURE)
        self.write(DEPENDENCY_RULES, (PROJECT / DEPENDENCY_RULES).read_bytes())
        self.write("CMakeLists.txt", "# Synthetic build metadata.\n")
        self.write("THIRD_PARTY.md", "Public fixture notices.\n")
        self.write(MUSL_COPYRIGHT, MUSL_FIXTURE)
        self.write("src/v2/main.c", "int main(void) { return 0; }\n")
        self.write("src/v2/session.c", "int fixture_session(void) { return 0; }\n")
        self.write("src/v2/adapter.c", "int fixture_adapter(void) { return 0; }\n")
        self.write(
            "src/v2/cage.c",
            "#ifdef HJPOST_CAGE_GUEST\n#error Guest mode does not belong in the host target fixture.\n#endif\n"
            "int fixture_cage(void) { return 0; }\n",
        )
        self.write("src/v2/platforms.c", "int fixture_platforms(void) { return 0; }\n")
        self.write("src/main.c", "int main(void) { return 0; }\n")
        for name, content in icons.items():
            self.write(name, content)
        self.write(RESOURCE, '1 ICON "hjpost.ico"\n')
        # Override only the approved digests in the isolated test checkout.
        pins = {name: hashlib.sha256(content).hexdigest() for name, content in icons.items()}
        guest = static_guest_fixture()
        self.write(CAGE_INPUT, guest)
        guest_pin = hashlib.sha256(guest).hexdigest()
        source_pin = hashlib.sha256((self.root / "src/v2/cage.c").read_bytes()).hexdigest()
        license_pin = hashlib.sha256(MUSL_FIXTURE).hexdigest()
        cli_pin = hashlib.sha256(CLI_EXAMPLE_FIXTURE).hexdigest()
        script = (self.root / "tools/release.py").read_text(encoding="utf-8")
        entry = '\nif __name__ == "__main__":'
        fixture_pins = (
            f"\nICON_DIGESTS = {pins!r}\nCAGE_GUEST_SHA256 = {guest_pin!r}\n"
            f"CAGE_SOURCE_SHA256 = {source_pin!r}\nMUSL_COPYRIGHT_SHA256 = {license_pin!r}\n"
            f"ANTIGRAVITY_CLI_EXAMPLE_SHA256 = {cli_pin!r}\n"
        )
        self.write("tools/release.py", script.replace(entry, fixture_pins + entry, 1))

    def release(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(self.root / "tools" / "release.py"), *args],
            cwd=self.sandbox, capture_output=True, text=True, encoding="utf-8",
            check=False, timeout=240,
        )

    def native_runtime(self, guest_path=CAGE_INPUT):
        return self.release("--runtime", "--offline", "--cage-guest", guest_path)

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
                expected = raw if name in (*ICONS, MUSL_COPYRIGHT) else raw.replace(b"\r\n", b"\n")
                self.assertEqual(archive.read(name), expected)

    def test_v4_icon_source_includes_only_exact_pinned_images_and_resource(self):
        self.native_release_fixture()
        names = (self.root / "tools/public-files.txt").read_text(encoding="utf-8").splitlines()
        icons = tiny_icon()
        payload = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual({name: archive.read(name) for name in ICONS}, icons)
            self.assertIn(RESOURCE, archive.namelist())
        self.write("assets/extra.png", icons[PNG])
        self.manifest([*names, "assets/extra.png"])
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("invalid-manifest", result.stderr)

    def test_v4_icon_pins_reject_modified_source_and_final_archive(self):
        self.native_release_fixture()
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        for name, data in tiny_icon().items():
            with self.subTest(name=name):
                changed = data + b"trailing fixture bytes"
                self.write(name, changed)
                result = self.release()
                self.assert_withheld(result)
                self.assertIn(f"asset-digest at {name}", result.stderr)
                self.write(name, data)
                members = {name: changed}
                payload = release["zip_payload"](members)
                # The whole-ZIP digest and expected bytes agree. The fixed
                # asset approval must still reject this member.
                with self.assertRaises(release["ReleaseError"]) as raised:
                    release["verify_zip"](payload, members, hashlib.sha256(payload).hexdigest())
                self.assertEqual(str(raised.exception), f"asset-digest at {name}")

    def test_v5_release_icons_match_the_pins_and_final_archive(self):
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        members = {name: (PROJECT / name).read_bytes() for name in ICONS}
        payload = release["zip_payload"](members)
        release["verify_zip"](payload, members, hashlib.sha256(payload).hexdigest())

    def test_pkg01_v5_platform_bundles_require_exact_public_files(self):
        self.native_release_fixture()
        paths = (self.root / "tools/public-files.txt").read_text(encoding="utf-8").splitlines()
        payload = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertTrue(set((*PLATFORM_RUNTIME, *PLATFORM_SOURCE_ONLY)) <= set(archive.namelist()))

        for runtime, source_only in PLATFORM_BUNDLES:
            for removed in (set(source_only), {*runtime, *source_only}):
                with self.subTest(removed=sorted(removed)):
                    self.manifest([name for name in paths if name not in removed])
                    source = self.release()
                    self.assert_withheld(source)
                    self.assertIn("incomplete-manifest", source.stderr)
                    bundle = self.native_runtime()
                    self.assert_withheld(bundle, RUNTIME)
                    self.assertIn("incomplete-manifest", bundle.stderr)

        self.write("tools/antigravity/other.json", "{}\n")
        self.manifest([*paths, "tools/antigravity/other.json"])
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("invalid-manifest", result.stderr)

    def test_pkg01_cage_guest_and_checksum_are_runtime_only(self):
        self.native_release_fixture()
        self.write(CAGE_MEMBER, static_guest_fixture())
        payload = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertTrue(set(CAGE_RUNTIME) <= set(archive.namelist()))
            self.assertTrue({CAGE_MEMBER, CAGE_CHECKSUM}.isdisjoint(archive.namelist()))
        manifest = self.root / "tools/public-files.txt"
        paths = manifest.read_text(encoding="utf-8").splitlines()
        self.manifest([*paths, CAGE_MEMBER])
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("invalid-manifest", result.stderr)

    def test_g6_antigravity_cli_example_requires_approved_placeholders(self):
        self.native_release_fixture()
        payload = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.read(ANTIGRAVITY_CLI_EXAMPLE), CLI_EXAMPLE_FIXTURE)

        changed = CLI_EXAMPLE_FIXTURE.replace(b"<ABSOLUTE_EXECUTABLE>", b"unapproved-cmd")
        self.write(ANTIGRAVITY_CLI_EXAMPLE, changed)
        result = self.release()
        self.assert_withheld(result)
        self.assertIn(f"cli-example-digest at {ANTIGRAVITY_CLI_EXAMPLE}", result.stderr)

        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        members = {ANTIGRAVITY_CLI_EXAMPLE: changed}
        payload = release["zip_payload"](members)
        with self.assertRaises(release["ReleaseError"]) as error:
            release["verify_zip"](payload, members, hashlib.sha256(payload).hexdigest())
        self.assertEqual(str(error.exception), f"cli-example-digest at {ANTIGRAVITY_CLI_EXAMPLE}")

        secret = b"sk-" + b"f" * 41
        self.write(ANTIGRAVITY_CLI_EXAMPLE, CLI_EXAMPLE_FIXTURE.replace(b"<ABSOLUTE_EXECUTABLE>", secret))
        result = self.release()
        self.assert_withheld(result)
        self.assertIn(f"credential at {ANTIGRAVITY_CLI_EXAMPLE}", result.stderr)
        self.assertNotIn(secret.decode("ascii"), result.stdout + result.stderr)

        paths = (self.root / "tools/public-files.txt").read_text(encoding="utf-8").splitlines()
        self.manifest([name for name in paths if name != ANTIGRAVITY_CLI_EXAMPLE])
        result = self.native_runtime()
        self.assert_withheld(result, RUNTIME)
        self.assertIn(f"incomplete-manifest at {ANTIGRAVITY_CLI_EXAMPLE}", result.stderr)

    def test_pkg03_cage_guest_requires_exact_checkout_and_approved_binary(self):
        self.native_release_fixture()
        result = self.release("--runtime", "--offline")
        self.assert_withheld(result, RUNTIME)
        self.assertIn("cage-guest-required", result.stderr)
        result = self.native_runtime("../outside")
        self.assert_withheld(result, RUNTIME)
        self.assertIn("unsafe-cage-guest", result.stderr)
        (self.root / CAGE_INPUT).unlink()
        result = self.native_runtime()
        self.assert_withheld(result, RUNTIME)
        self.assertIn(f"unreadable-input at {CAGE_MEMBER}", result.stderr)
        self.write(CAGE_INPUT, static_guest_fixture() + b"changed")
        result = self.native_runtime()
        self.assert_withheld(result, RUNTIME)
        self.assertIn(f"cage-guest-digest at {CAGE_MEMBER}", result.stderr)
        self.write(CAGE_INPUT, static_guest_fixture())
        self.write("src/v2/cage.c", "/* Another checkout. */\n")
        result = self.native_runtime()
        self.assert_withheld(result, RUNTIME)
        self.assertIn("cage-source-digest at src/v2/cage.c", result.stderr)

    def test_pkg04_cage_guest_requires_static_x86_64_and_exact_sidecar(self):
        self.native_release_fixture()
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        verify = release["verify_zip"]
        guest = static_guest_fixture()
        wrong_machine = bytearray(guest)
        struct.pack_into("<H", wrong_machine, 18, 183)
        interpreter = bytearray(guest)
        struct.pack_into("<I", interpreter, 64, 3)
        for member, content, category in (
            (CAGE_MEMBER, bytes(wrong_machine), "cage-guest-format"),
            (CAGE_MEMBER, bytes(interpreter), "cage-guest-format"),
            (CAGE_CHECKSUM, b"bogus proof\n", "cage-guest-checksum"),
        ):
            with self.subTest(category=category, member=member):
                manifest = {member: content}
                archive = release["zip_payload"](manifest)
                # Exercise the format gate independently of the pinned digest.
                with patch.dict(verify.__globals__, CAGE_GUEST_SHA256=hashlib.sha256(content).hexdigest()):
                    with self.assertRaises(release["ReleaseError"]) as raised:
                        verify(archive, manifest, hashlib.sha256(archive).hexdigest())
                self.assertEqual(str(raised.exception), f"{category} at {member}")

        captured = guest + b"\x00sk-" + b"w" * 40
        payload = release["zip_payload"]({CAGE_MEMBER: captured})
        with patch.dict(verify.__globals__, CAGE_GUEST_SHA256=hashlib.sha256(captured).hexdigest()):
            with self.assertRaises(release["ReleaseError"]) as raised:
                verify(payload, {CAGE_MEMBER: captured}, hashlib.sha256(payload).hexdigest())
        self.assertIn(f"credential at {CAGE_MEMBER}:byte ", str(raised.exception))

    def test_pkg03_musl_copyright_is_only_approved_at_exact_path_and_bytes(self):
        self.native_release_fixture()
        payload = self.assert_package(self.release())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.read(MUSL_COPYRIGHT), MUSL_FIXTURE)

        changed = MUSL_FIXTURE.replace(b"\n", b"\r\n")
        self.write(MUSL_COPYRIGHT, changed)
        result = self.release()
        self.assert_withheld(result)
        self.assertIn(f"musl-license-digest at {MUSL_COPYRIGHT}", result.stderr)
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        members = {MUSL_COPYRIGHT: changed}
        payload = release["zip_payload"](members)
        with self.assertRaises(release["ReleaseError"]) as raised:
            release["verify_zip"](payload, members, hashlib.sha256(payload).hexdigest())
        self.assertEqual(str(raised.exception), f"musl-license-digest at {MUSL_COPYRIGHT}")

        self.write(MUSL_COPYRIGHT, MUSL_FIXTURE)
        self.write("README.md", MUSL_FIXTURE)
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("account-id at README.md", result.stderr)

        self.write("README.md", "Public source example.\n")
        alias = "licenses/musl-COPYRIGHT-copy.txt"
        self.write(alias, MUSL_FIXTURE)
        paths = (self.root / "tools/public-files.txt").read_text(encoding="utf-8").splitlines()
        self.manifest([*paths, alias])
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("invalid-manifest", result.stderr)

    def test_v4_icon_resource_rejects_different_id_path_or_extra_resource(self):
        self.native_release_fixture()
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        for unsafe in (
            b'2 ICON "hjpost.ico"\n',
            b'1 ICON "replacement.ico"\n',
            b'1 ICON "hjpost.ico"\n2 RCDATA "replacement.txt"\n',
        ):
            self.write(RESOURCE, unsafe)
            result = self.release()
            self.assert_withheld(result)
            self.assertIn(f"icon-resource at {RESOURCE}", result.stderr)
            members = {RESOURCE: unsafe}
            payload = release["zip_payload"](members)
            with self.assertRaises(release["ReleaseError"]) as raised:
                release["verify_zip"](payload, members, hashlib.sha256(payload).hexdigest())
            self.assertEqual(str(raised.exception), f"icon-resource at {RESOURCE}")

    def test_pkg01_v4_public_inputs_and_pkg03_lua_scan(self):
        self.native_release_fixture()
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
            self.assertIn("src/v2/adapter.c", archive.namelist())
            self.assertIn(b"HJPOST_CAGE_GUEST", archive.read("src/v2/cage.c"))
            self.assertIn("src/v2/platforms.c", archive.namelist())
            self.assertNotIn(".local/邮局测试.db", archive.namelist())
        opaque = "sk-" + "p" * 44
        self.write("lua/provider.lua", f'local fixture = "{opaque}"\nreturn {{}}\n')
        result = self.release()
        self.assert_withheld(result)
        self.assertIn("credential at lua/provider.lua:1", result.stderr)
        self.assertNotIn(opaque, result.stdout + result.stderr)

    def test_cli_private_locations_never_enter_public_docs(self):
        for field in ("HJPOST_SEAT_FILE", "HJPOST_CAGE_CLI"):
            with self.subTest(field=field):
                marker = "real-seat-" + "d" * 14
                self.write("README.md", f"{field}=/{marker}/local.seat\\n")
                result = self.release()
                self.assert_withheld(result)
                self.assertIn("local-path at README.md:1", result.stderr)
                self.assertNotIn(marker, result.stderr)

    def test_pkg03_v2_source_syntax_keeps_sensitive_literals_blocked(self):
        self.native_release_fixture()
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
        self.native_release_fixture()
        cache = ".local/v2/deps/archives/"
        self.write(cache + DEPENDENCY_ARCHIVES[0], b"wrong archive fixture")
        result = self.native_runtime()
        self.assert_withheld(result, RUNTIME)
        self.assertIn("dependency-digest", result.stderr)
        self.assertNotIn("wrong archive fixture", result.stdout + result.stderr)

    def test_pkg03_both_archives_require_native_sources_and_regressions(self):
        self.native_release_fixture()
        manifest = self.root / "tools/public-files.txt"
        names = manifest.read_text(encoding="utf-8").splitlines()
        for missing in (
            *V4_ENTRY_FILES, *V5_LUA, *STORAGE_TEST_FILES, *V5_TEST_FILES,
            "lua/cli.lua", "lua/hosts.lua", "src/v2/session.c", *ICONS, RESOURCE, MUSL_COPYRIGHT,
        ):
            with self.subTest(missing=missing):
                self.manifest([name for name in names if name != missing])
                result = self.release()
                self.assert_withheld(result, SOURCE)
                self.assertIn("incomplete-manifest", result.stderr)
                result = self.native_runtime()
                self.assert_withheld(result, RUNTIME)
                self.assertIn("incomplete-manifest", result.stderr)

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("cmake", "ninja", "gcc")), "native build tools unavailable")
    def test_pkg01_v5_synthetic_runtime_cmake_and_archive(self):
        self.native_release_fixture()
        configure = (PROJECT / "CMakeLists.txt").read_text(encoding="utf-8").partition("\nproject(")[0]
        self.write(
            "CMakeLists.txt",
            configure + "\nproject(runtime_fixture LANGUAGES C)\n"
            "add_executable(hjpost src/v2/main.c src/v2/session.c src/v2/adapter.c src/v2/cage.c src/v2/platforms.c)\n"
            "add_executable(huaijin-post src/main.c)\n",
        )
        self.write(
            "src/v2/main.c",
            '#include <stdio.h>\nint fixture_session(void);\nint fixture_adapter(void);\nint fixture_cage(void);\n'
            'int fixture_platforms(void);\nint main(void) {\n'
            '    puts("fixture-v5");\n'
            '    return fixture_session() || fixture_adapter() || fixture_cage() || fixture_platforms();\n'
            '}\n',
        )
        for name in (*V4_LUA, *V5_LUA):
            self.write(name, f'return {{role = "fixture-{Path(name).stem}"}}\n')
        rules = []
        for name in DEPENDENCY_ARCHIVES:
            contents = name.encode("ascii")
            self.write(f".local/v2/deps/archives/{name}", contents)
            digest = hashlib.sha256(contents).hexdigest()
            rules.append(f'hjpost_fetch_dependency("${{cache}}" "https://example.invalid/{name}" "{name}" SHA256 "{digest}")')
        self.write(DEPENDENCY_RULES, "\n".join(rules) + "\n")
        self.write("lua/desktop-cache.lua", 'return {private = true}\n')
        stale = b"obsolete runtime fixture bytes"
        self.write("dist/obsolete/hjpost.exe", stale)
        self.write(".local/obsolete/hjpost", stale)
        other_guest = "scratch-inputs/hjpost-cage-guest.elf"
        self.write(other_guest, static_guest_fixture())
        payload = self.assert_package(self.native_runtime(other_guest), RUNTIME)
        v1_app = "huaijin-post.exe" if os.name == "nt" else "huaijin-post"
        native_app = "hjpost.exe" if os.name == "nt" else "hjpost"
        unpacked = self.sandbox / "合成运行 包"
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.namelist(), sorted(
                ["README.md", "THIRD_PARTY.md", v1_app, native_app, *RUNTIME_LUA, *RUNTIME_TOOLS,
                 *ICONS, *PLATFORM_RUNTIME, CAGE_MEMBER, CAGE_CHECKSUM, MUSL_COPYRIGHT]
            ))
            self.assertTrue(set(PLATFORM_SOURCE_ONLY).isdisjoint(archive.namelist()))
            self.assertEqual(archive.read(ANTIGRAVITY_CLI_EXAMPLE), CLI_EXAMPLE_FIXTURE)
            self.assertEqual({name: archive.read(name) for name in ICONS}, tiny_icon())
            for name in (*V4_LUA, *V5_LUA):
                self.assertEqual(archive.read(name), (self.root / name).read_bytes())
            self.assertNotIn(stale, archive.read(native_app))
            guest = archive.read(CAGE_MEMBER)
            self.assertEqual(guest, static_guest_fixture())
            self.assertEqual(archive.read(CAGE_CHECKSUM).decode("ascii"),
                             f"{hashlib.sha256(guest).hexdigest()}  hjpost-cage-guest\n")
            self.assertEqual(archive.read(MUSL_COPYRIGHT), MUSL_FIXTURE)
            for name in (CAGE_MEMBER, "tools/cage/guest-launcher.sh"):
                self.assertTrue((archive.getinfo(name).external_attr >> 16) & 0o111)
            archive.extractall(unpacked)
        app = unpacked / native_app
        app.chmod(0o755)
        proc = subprocess.run([str(app)], cwd=self.sandbox, capture_output=True, check=True, timeout=10)
        self.assertEqual(proc.stdout.splitlines(), [b"fixture-v5"])

    def test_pkg03_v4_provider_values_and_session_receipts_withhold_publication(self):
        sample_token = "opaque" + "29" * 12
        native = "closed-" + "81" * 12
        private_url = "https://" + "relay-smoke." + "internal"
        directory = "Y:" + chr(92).join(("", "Users", "虚构", "endpoint"))
        challenge = "a5" * 16
        proof = "b6" * 16
        cases = [
            ("credential", "HJPOST_CLAUDE_" + "KEY", sample_token),
            ("credential", "ANTHROPIC_" + "API_KEY", sample_token),
            ("credential", "DEEPSEEK_" + "API_KEY", sample_token),
            ("private-endpoint", "HJPOST_CLAUDE_" + "BASE_URL", private_url),
            ("private-endpoint", "ANTHROPIC_" + "BASE_URL", private_url),
            ("account-id", "native_" + "id", native),
            ("local-path", "CLAUDE_" + "CONFIG_DIR", directory),
            ("local-path", "HJPOST_DSH_" + "PATCH", "/" + "configs" + "/fixture-native/patch.js"),
            ("session-receipt", "", f"HJPOST/1 ACK {challenge} {proof}"),
            ("session-receipt", "", f"HJPOST/1 READY {proof}"),
            ("session-receipt", "receipt_" + "code", proof),
            ("session-receipt", "worker_" + "epoch", proof),
        ]
        public = ("HJPOST_CLAUDE_" + "KEY=example-credential\n"
                  "HJPOST_CLAUDE_" + "BASE_URL=https://relay.example.invalid\n"
                  + chr(96) + "ANTHROPIC_" + "BASE_URL=https://relay.example.invalid" + chr(96) + "\n"
                  "HJPOST_DSH_" + "PATCH=.local/fixture/patch.js\n"
                  "HJPOST/1 ACK <ref> <proof>\nHJPOST/1 READY <challenge>\n")
        for category, key, value in cases:
            with self.subTest(category=category, key=key):
                self.write("README.md", public)
                self.assert_package(self.release())
                marker = f'{key}={value}' if key else value
                self.write("README.md", "Public title.\n" + marker + "\n")
                result = self.release()
                self.assert_withheld(result)
                self.assertIn(f"{category} at README.md:2", result.stderr)
                self.assertNotIn(value, result.stdout + result.stderr)

    def test_pkg03_v4_wide_session_receipt_is_rejected_in_binary(self):
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        sample = "HJPOST/1 CLAIM <ref> <proof>".encode("utf-16le")
        release["scan_binary"]("fixture.exe", b"MZ\x00" + sample)
        challenge = "a5" * 16
        proof = "b6" * 16
        private = f"HJPOST/1 CLAIM {challenge} {proof}".encode("utf-16le")
        with self.assertRaises(release["ReleaseError"]) as error:
            release["scan_binary"]("fixture.exe", b"MZ\x00" + private)
        self.assertEqual(str(error.exception), "session-receipt at fixture.exe:byte 3")

    def test_pkg03_v4_build_does_not_inherit_client_environment(self):
        release = runpy.run_path(str(self.root / "tools" / "release.py"))
        seeded = {
            "HJPOST_CLAUDE_KEY": "fixture-key",
            "HJPOST_CLAUDE_BASE_URL": "https://fixture.example.invalid",
            "ANTHROPIC_API_KEY": "fixture-old-key",
            "DEEPSEEK_API_KEY": "fixture-other-key",
            "DSH_HOME": "fixture-profile",
            "HJPOST_DSH_PATCH": "fixture-patch",
            "COMPILER_PATH": "fixture-untrusted-compiler-path",
        }
        with patch.dict(os.environ, seeded):
            build_env = release["build_environment"]()
        self.assertFalse(seeded.keys() & build_env.keys())
        self.assertEqual(build_env["PATH"], os.environ["PATH"])
        self.assertEqual([build_env[name] for name in ("TEMP", "TMP", "TMPDIR")], [".", ".", "."])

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
        self.write(".local/g6/package/private.h", '#define FIXTURE_TEXT "not on the public list"\n')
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
        guest = PROJECT / CAGE_INPUT
        if not guest.is_file():
            self.skipTest("Approved Cage guest unavailable")
        self.write(CAGE_INPUT, guest.read_bytes())
        payload = self.assert_package(self.native_runtime(), RUNTIME)
        executable = "huaijin-post.exe" if os.name == "nt" else "huaijin-post"
        v2_executable = "hjpost.exe" if os.name == "nt" else "hjpost"
        unpacked = self.sandbox / "运行 包"
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            public_text = ["README.md", "THIRD_PARTY.md", *RUNTIME_TOOLS, *RUNTIME_LUA, *PLATFORM_RUNTIME]
            self.assertEqual(archive.namelist(), sorted(
                [*public_text, executable, v2_executable, *ICONS, CAGE_MEMBER, CAGE_CHECKSUM, MUSL_COPYRIGHT]
            ))
            for member in public_text:
                self.assertEqual(archive.read(member), files[member].replace(b"\r\n", b"\n"))
            for name in ICONS:
                self.assertEqual(archive.read(name), files[name])
            self.assertEqual(archive.read(CAGE_MEMBER), guest.read_bytes())
            self.assertEqual(archive.read(MUSL_COPYRIGHT), files[MUSL_COPYRIGHT])
            archive.extractall(unpacked)
        app = unpacked / v2_executable
        app.chmod(0o755)
        result = subprocess.run([str(app), "--help"], cwd=self.sandbox, capture_output=True, check=True, timeout=10)
        self.assertIn(b"hjpost", result.stdout)
        result = subprocess.run([str(app), "--version"], cwd=self.sandbox, capture_output=True, check=True, timeout=10)
        version = json.loads(result.stdout)
        self.assertEqual((version["version"], version["schema"]), ("0.5.1", 4))
        for tool in RUNTIME_TOOLS:
            result = subprocess.run(
                [sys.executable, "-B", str(unpacked / tool), "--help"],
                cwd=unpacked, capture_output=True, check=True, timeout=10,
            )
            self.assertIn(b"usage:", result.stdout)


if __name__ == "__main__":
    unittest.main()
