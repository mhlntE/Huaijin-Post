"""Build a reproducible, allowlisted public release for Huaijin Post."""
import argparse
from hashlib import sha256, sha3_256
from io import BytesIO
from itertools import chain
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import urlsplit
from zipfile import ZIP_STORED, ZipFile, ZipInfo


MANIFEST = "tools/public-files.txt"
SOURCE_REQUIRED = {"README.md", MANIFEST, "tools/release.py"}
RUNTIME_FILES = {"README.md", "tools/codex_probe.py", "tools/codex_roster.py"}
ICON_DIGESTS = {
    "assets/hjpost.png": "6f4ddd5e5b8b42ea82ff415e71c0a5005544f625f5c5da1b431582c5a7120b43",
    "assets/hjpost.ico": "45d3823e71fbf3c80c714294e19e834f61814752213bd0f99013f65f953dfb51",
}
ICON_RESOURCE = "src/v2/hjpost.rc"
ICON_RESOURCE_DECLARATION = b'1 ICON "hjpost.ico"\n'
CAGE_SOURCE = "src/v2/cage.c"
CAGE_LAUNCHER = "tools/cage/guest-launcher.sh"
CAGE_GUEST = "tools/cage/hjpost-cage-guest"
CAGE_GUEST_CHECKSUM = CAGE_GUEST + ".sha256"
CAGE_SOURCE_SHA256 = "3d41ea2b5b30a17d0375325ef618b7e602a8b60134aeb81310d5c4f45701426b"
CAGE_GUEST_SHA256 = "00381d0f848e2ee128abe1a09ff5a7878f77966610367bcac4d535b3f7d08032"
MUSL_COPYRIGHT = "licenses/musl-COPYRIGHT.txt"
MUSL_COPYRIGHT_SHA256 = "f9bc4423732350eb0b3f7ed7e91d530298476f8fec0c6c427a1c04ade22655af"
ELF64_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
ELF64_PROGRAM_HEADER = struct.Struct("<IIQQQQQQ")
RUNTIME_LUA = {
    f"lua/{name}.lua"
    for name in (
        "bridge", "cage_gui", "cli", "codex", "common", "gui", "gui_app", "gui_status",
        "hosts", "mail", "main", "mcp", "policy",
        "provider", "registry", "service", "station",
    )
}
V2_BUILD_RULES = "cmake/HuaijinDependencies.cmake"
V2_NOTICES = "THIRD_PARTY.md"
NATIVE_BUILD_FILES = {
    V2_BUILD_RULES, V2_NOTICES, MUSL_COPYRIGHT, "CMakeLists.txt",
    "src/v2/adapter.c", CAGE_SOURCE, "src/v2/main.c", "src/v2/platforms.c", "src/v2/session.c",
    ICON_RESOURCE,
} | RUNTIME_LUA | ICON_DIGESTS.keys()
NATIVE_REGRESSION_FILES = {
    "tests/test_v4_idle.py", "tests/test_v4_reads.py", "tests/test_v4_service_contention.py",
    "tests/test_v4_writer.py",
    "tests/test_v5_bridge.py", "tests/test_v5_cage_gui.py", "tests/test_v5_gui.py",
    "tests/test_v5_gui_app.py", "tests/test_v5_status.py",
}
ANTIGRAVITY_CLI_EXAMPLE = "tools/antigravity/antigravity-cli.config.example.json"
ANTIGRAVITY_CLI_EXAMPLE_SHA256 = "1a934bc9ad4574ed0cc43441a258a632ca44affae0312645e82945dc207e062a"
PLATFORM_BUNDLES = (
    (
        {
            "tools/antigravity/antigravity-desktop-sidecar.ps1",
            "tools/antigravity/antigravity-desktop.config.example.json",
            "tools/antigravity/antigravity-desktop.integration.md",
            "tools/antigravity/antigravity-desktop.sidecar.example.json",
            ANTIGRAVITY_CLI_EXAMPLE,
        },
        {"tests/test_v5_antigravity.py"},
    ),
    (
        {
            "tools/dsh/index.mjs", "tools/dsh/native-proof.mjs", "tools/dsh/post-pipe.mjs",
            "tools/dsh/seat.mjs", "tools/dsh/package.json", "tools/dsh/README.md",
            "tools/dsh/desktop-profile.patch.example.yml",
        },
        {"tools/dsh/adapter.test.mjs", "tests/test_v5_dsh.py"},
    ),
    ({"tools/grok/grok_cloud.py"}, {"tests/test_v5_grok.py"}),
    (
        {"tools/cage/README.md", "tools/cage/claude-cage.mcp.example.json", CAGE_LAUNCHER},
        {"tests/test_v5_cage_launcher.py"},
    ),
)
PLATFORM_RUNTIME_FILES = {name for runtime, _ in PLATFORM_BUNDLES for name in runtime}
PLATFORM_FILES = {name for runtime, source_only in PLATFORM_BUNDLES for name in runtime | source_only}
DEPENDENCY_CACHE = (".local", "v2", "deps", "archives")
DEPENDENCY_DIGEST = {"SHA256": sha256, "SHA3_256": sha3_256}
DEPENDENCY_NAMES = {"cJSON-1.7.19.tar.gz", "lua-5.5.1.tar.gz", "sqlite-amalgamation-3550000.zip"}
DEPENDENCY_PIN = re.compile(
    r'(?m)^[ \t]*hjpost_fetch_dependency\("\$\{cache\}"\s+"https://[^"]+"\s+'
    r'"([A-Za-z0-9_.-]+)"\s+(SHA256|SHA3_256)\s+"([0-9a-f]{64})"'
)
ROOT_FILES = SOURCE_REQUIRED | RUNTIME_FILES | RUNTIME_LUA | PLATFORM_FILES | ICON_DIGESTS.keys() | {
    ".gitattributes", ".gitignore", "BDD.md", "CMakeLists.txt", "LICENSE",
    V2_BUILD_RULES, V2_NOTICES, ICON_RESOURCE, MUSL_COPYRIGHT, "tests/v2_fixture.py",
}
CODE_FILE = re.compile(r"(?:include/[A-Za-z0-9_-]+\.h|src/(?:v2/)?[A-Za-z0-9_-]+\.[ch]|tests/test_[A-Za-z0-9_-]+\.(?:c|py))")
COMPONENT = re.compile(r"[A-Za-z0-9_.-]+")
RESERVED = re.compile(r"(?i:CON|PRN|AUX|NUL|(?:COM|LPT)[0-9])(?:\.|$)")
MAX_SOURCE = 8 * 1024 * 1024
MAX_PAYLOAD = 64 * 1024 * 1024
MAX_ZIP = MAX_PAYLOAD + 1024 * 1024
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
EXECUTABLE = "huaijin-post.exe" if os.name == "nt" else "huaijin-post"
V2_EXECUTABLE = "hjpost.exe" if os.name == "nt" else "hjpost"
RUNTIME_BINARIES = {EXECUTABLE, V2_EXECUTABLE}
BINARY_MAGIC = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
BINARY_DRIVE_PATH = re.compile(r"(?i)[a-z]:(?:\\+|/(?!/))(?=[\w.$~-])")
EXAMPLE = re.compile(
    r"(?i)^(?:(?:example|fixture|sample|placeholder|synthetic|dummy|mock|test|redacted|your)"
    r"(?:[-_. ]|$)|0+$|<[^<>]+>$|\$\{[^{}]+\}$)"
)
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
EXAMPLE_DOMAIN = re.compile(r"(?i)(?:example\.(?:com|org|net)|(?:[A-Za-z0-9-]+\.)+(?:test|invalid|example|localhost))$")
AUTH_HEADER = re.compile(
    r"""(?i)\b(?:proxy-)?authorization["']?[ \t]*[:=][ \t]*["']?(?:bearer|basic)[ \t]+"""
    r"([A-Za-z0-9._~+/-]{6,}=*)"
)
URL_USERINFO = re.compile(
    r"""(?i)\b(?:https?|s?ftp|ssh|smtps?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|amqps?)://"""
    r"""([^\s:/@"'<>]+(?::[^\s/@"'<>]+)?)@"""
)
QUERY_SECRET = re.compile(
    r"""(?i)[?&](?:api[_-]?key|auth[_-]?token|access[_-]?token|password|token|secret)=([^&#\s"'<>]{6,})"""
)
PROVIDER_ENDPOINT = re.compile(
    r"""(?i)\b(?:hjpost_claude|anthropic)_base_url\b["']?[ \t]*[:=][ \t]*["']?"""
    r"""(https?://[^\s"'<>\\)\x00-\x1f\x60]+)"""
)
RULES = (
    ("credential", re.compile(
        r"(?i)(?<![\w-])(?:sk-[A-Za-z0-9_-]{18,}|gh[pousr]_[A-Za-z0-9]{20,}|"
        r"github_pat_[A-Za-z0-9_]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
        r"xox[baprs]-[A-Za-z0-9-]{16,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    )),
    ("local-path", re.compile(
        r"(?i)(?<![\w])(?:[a-z]:[\\/]+(?=[\w.$~-])|"
        r"\\{2,4}(?:[?.][\\/]+(?:UNC[\\/]+)?[\w.-]+[\\/]+|[\w][\w.-]*[\\/]+)(?=[\w.$~-])|"
        r"file:" r"//(?=[^\s\"'<>])|"
        r"/(?:home|users|root|tmp|private|mnt|media|volumes|workspaces?|opt|var/(?:tmp|folders))/(?=[\w.]))"
    )),
    ("local-path", re.compile(
        r"""(?i)\b(?:claude_config_dir|dsh_home|hjpost_dsh_patch|hjpost_seat_file|hjpost_cage_cli)\b["']?[ \t]*[:=][ \t]*["']?"""
        r"""(?:[a-z]:[\\/]|[\\/]{1,2})(?=[^\s"'<>])"""
    )),
    ("account-id", re.compile(
        r"(?i)\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b"
    )),
    ("session-receipt", re.compile(
        r"(?i)HJPOST/1[ \t]+(?:(?:ACK|BOUND|CLAIM|SEND)[ \t]+[0-9a-f]{32}[ \t]+|READY[ \t]+)[0-9a-f]{32}(?![0-9a-f])"
        r"""|\b(?:worker[_-]?epoch|epoch|receipt[_-]?code|nonce|proof)\b["']?"""
        r"""[ \t]*[:=][ \t]*["']?[0-9a-f]{32}\b"""
    )),
    ("embedded-archive", re.compile(r"(?<![0-9A-Za-z])(?:UEsDB|UEsFB|H4sI|N3q8ry)[A-Za-z0-9+/=]{8,}")),
)


def assigned_value(keys):
    return re.compile(
        rf"""(?im)\b(?:{keys})\b["']?[ \t]*[:=][ \t]*"""
        r"""(?:"([^"\r\n]{6,})"|'([^'\r\n]{6,})'|([A-Za-z0-9_.-]{6,})(?=[ \t]*(?:[,;#)}]|\]|$)))"""
    )


VALUE_RULES = (
    ("credential", assigned_value(
        r"api[_-]?key|auth[_-]?token|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
        r"secret[_-]?key|password|passwd|passphrase|credential|token|secret|"
        r"hjpost_claude_key|(?:anthropic|deepseek)_api_key"
    )),
    ("account-id", assigned_value(
        r"account(?:[_-]?(?:id|domain))?|user[_-]?id|conversation[_-]?id|chat[_-]?id|"
        r"session[_-]?id|thread[_-]?id|installation[_-]?id|native[_-]?id"
    )),
    ("transcript", assigned_value(
        r"transcript|raw[_-]?dialogue|conversation[_-]?text|private[_-]?message|message[_-]?content|chat[_-]?content"
    )),
)
LUA_REFERENCE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


class ReleaseError(Exception):
    def __init__(self, category, location):
        super().__init__(f"{category} at {location}")


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise ReleaseError("invalid-arguments", "command line")


def split_path(value):
    parts = value.split("/")
    if any(
        not COMPONENT.fullmatch(part) or part.endswith(".") or RESERVED.match(part)
        for part in parts
    ):
        raise ValueError
    return parts


def path_info(path, location, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if not kind(info.st_mode) or reparse or (not directory and info.st_nlink != 1):
        raise ReleaseError("unsafe-input", location)
    return info


def directory_path(root, parts, location, *, create=False):
    path_info(root, location, directory=True)
    current = root
    for part in parts:
        current = current / part
        if create:
            current.mkdir(exist_ok=True)
        path_info(current, location, directory=True)
    return current


def file_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def read_file(root, parts, location, limit):
    try:
        parent = directory_path(root, parts[:-1], location)
        before_dir = parent.lstat()
        path = parent / parts[-1]
        before = path_info(path, location)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if file_identity(before) != file_identity(opened) or opened.st_size > limit:
                raise ReleaseError("unsafe-input", location)
            content = stream.read(limit + 1)
            if len(content) != opened.st_size or file_identity(opened) != file_identity(os.fstat(stream.fileno())):
                raise ReleaseError("unsafe-input", location)
        directory_path(root, parts[:-1], location)
        if not os.path.samestat(before_dir, parent.lstat()) or file_identity(before) != file_identity(path_info(path, location)):
            raise ReleaseError("unsafe-input", location)
        return content
    except OSError:
        raise ReleaseError("unreadable-input", location) from None


def scan_matches(text, source_kind=""):
    for category, rule in RULES:
        for match in rule.finditer(text):
            if category == "account-id" and not match[0].replace("-", "").strip("0"):
                continue
            if (
                category == "local-path" and source_kind in {".c", ".h"}
                and match.start() > 0 and text[match.start() - 1] == '"'
                and match[0].startswith("\\\\") and not match[0].startswith("\\\\\\")
            ):
                # In a C string exactly two source slashes encode one
                # separator, not the opening pair of a network path.
                continue
            yield category, match.start()
    for match in EMAIL.finditer(text):
        if not EXAMPLE_DOMAIN.fullmatch(match[1]):
            yield "account-id", match.start()
    for rule in (AUTH_HEADER, QUERY_SECRET):
        for match in rule.finditer(text):
            if not EXAMPLE.match(match[1]):
                yield "credential", match.start()
    for match in URL_USERINFO.finditer(text):
        userinfo = match[1]
        if ":" in userinfo or (len(userinfo) >= 6 and not EXAMPLE.match(userinfo)):
            yield "credential", match.start()
    for match in PROVIDER_ENDPOINT.finditer(text):
        try:
            host = urlsplit(match[1]).hostname
        except ValueError:
            host = None
        if not host or not EXAMPLE_DOMAIN.fullmatch(host):
            yield "private-endpoint", match.start()
    for category, rule in VALUE_RULES:
        for match in rule.finditer(text):
            value = next(group for group in match.groups() if group is not None)
            if source_kind == ".lua" and category == "account-id" and match[3]:
                prefix = text[text.rfind("\n", 0, match.start()) + 1:match.start()]
                if "--" not in prefix and LUA_REFERENCE.fullmatch(value):
                    # A bare Lua identifier is a code reference; quoted
                    # account values and unquoted numeric values still scan.
                    continue
            if not EXAMPLE.match(value):
                yield category, match.start()


def scan_text(name, content):
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        line = content.count(b"\n", 0, error.start) + 1
        raise ReleaseError("non-text", f"{name}:{line}") from None
    for offset, char in enumerate(text):
        if char not in "\t\r\n" and unicodedata.category(char) in {"Cc", "Cf", "Cs"}:
            line = text.count("\n", 0, offset) + 1
            raise ReleaseError("non-text", f"{name}:{line}")
    finding = min(scan_matches(text, Path(name).suffix), key=lambda item: item[1], default=None)
    if finding:
        category, offset = finding
        raise ReleaseError(category, f"{name}:{text.count(chr(10), 0, offset) + 1}")
    return text


def scan_binary(name, content):
    if not content.startswith(BINARY_MAGIC):
        raise ReleaseError("invalid-runtime", name)

    def check(text, encoding, errors, start):
        # A decoded wide literal can start after unrelated bytes interpreted
        # as a word character. A single drive separator still anchors a path.
        drive_paths = (("local-path", match.start()) for match in BINARY_DRIVE_PATH.finditer(text))
        finding = min(chain(scan_matches(text), drive_paths), key=lambda item: item[1], default=None)
        if finding:
            category, offset = finding
            byte = start + len(text[:offset].encode(encoding, errors=errors))
            raise ReleaseError(category, f"{name}:byte {byte}")

    for span in re.finditer(rb"[\x20-\x7e\x80-\xff]{6,}", content):
        check(span[0].decode("utf-8", errors="surrogateescape"), "utf-8", "surrogateescape", span.start())
    for width in (2, 4):
        for endian in ("le", "be"):
            encoding = f"utf-{width * 8}-{endian}"
            for start in range(width):
                end = len(content) - (len(content) - start) % width
                check(content[start:end].decode(encoding, errors="replace"), encoding, "replace", start)


def scan_member(name, content):
    if name in ICON_DIGESTS:
        if sha256(content).hexdigest() != ICON_DIGESTS[name]:
            raise ReleaseError("asset-digest", name)
    elif name == MUSL_COPYRIGHT:
        # The exact approved upstream notice includes public contact addresses.
        if sha256(content).hexdigest() != MUSL_COPYRIGHT_SHA256:
            raise ReleaseError("musl-license-digest", name)
    elif name in RUNTIME_BINARIES:
        scan_binary(name, content)
    elif name == CAGE_GUEST:
        scan_cage_guest(content)
    elif name == CAGE_GUEST_CHECKSUM:
        if content != cage_guest_checksum():
            raise ReleaseError("cage-guest-checksum", name)
    else:
        scan_text(name, content)
        if name == ICON_RESOURCE and content != ICON_RESOURCE_DECLARATION:
            raise ReleaseError("icon-resource", name)
        if name == ANTIGRAVITY_CLI_EXAMPLE and sha256(content).hexdigest() != ANTIGRAVITY_CLI_EXAMPLE_SHA256:
            raise ReleaseError("cli-example-digest", name)


def cage_guest_checksum():
    return f"{CAGE_GUEST_SHA256}  {Path(CAGE_GUEST).name}\n".encode("ascii")


def require_static_linux_guest(content):
    if len(content) < ELF64_HEADER.size:
        raise ReleaseError("cage-guest-format", CAGE_GUEST)
    (
        ident, kind, machine, version, entry, program_offset, _, _, header_size,
        program_size, program_count, _, _, _,
    ) = ELF64_HEADER.unpack_from(content)
    if (
        ident[:7] != b"\x7fELF\x02\x01\x01" or ident[7] not in (0, 3)
        or kind != 2 or machine != 62 or version != 1
        or header_size != ELF64_HEADER.size or program_offset < header_size
        or program_size != ELF64_PROGRAM_HEADER.size or not program_count
        or program_offset + program_count * program_size > len(content)
    ):
        raise ReleaseError("cage-guest-format", CAGE_GUEST)
    executable_entry = False
    for number in range(program_count):
        offset = program_offset + number * program_size
        segment, flags, start, address, _, file_size, memory_size, _ = ELF64_PROGRAM_HEADER.unpack_from(content, offset)
        if segment in (2, 3) or start + file_size > len(content):
            raise ReleaseError("cage-guest-format", CAGE_GUEST)
        if segment == 1:
            if file_size > memory_size:
                raise ReleaseError("cage-guest-format", CAGE_GUEST)
            if flags & 1 and address <= entry < address + file_size:
                executable_entry = True
    if not executable_entry:
        raise ReleaseError("cage-guest-format", CAGE_GUEST)


def scan_cage_guest(content):
    if sha256(content).hexdigest() != CAGE_GUEST_SHA256:
        raise ReleaseError("cage-guest-digest", CAGE_GUEST)
    require_static_linux_guest(content)
    scan_binary(CAGE_GUEST, content)


def cage_guest_files(root, files, guest_parts):
    if guest_parts is None:
        raise ReleaseError("cage-guest-required", "--cage-guest")
    if sha256(files[CAGE_SOURCE]).hexdigest() != CAGE_SOURCE_SHA256:
        raise ReleaseError("cage-source-digest", CAGE_SOURCE)
    binary = read_file(root, guest_parts, CAGE_GUEST, MAX_SOURCE)
    scan_cage_guest(binary)
    return {CAGE_GUEST: binary, CAGE_GUEST_CHECKSUM: cage_guest_checksum()}


def has_native_sources(names):
    return (
        V2_BUILD_RULES in names or V2_NOTICES in names or MUSL_COPYRIGHT in names or bool(ICON_DIGESTS.keys() & names)
        or not PLATFORM_FILES.isdisjoint(names)
        or any(name.startswith(("src/v2/", "lua/")) for name in names)
    )


def collect_sources(root):
    manifest = read_file(root, MANIFEST.split("/"), "manifest", MAX_SOURCE)
    try:
        listing = manifest.decode("utf-8")
    except UnicodeDecodeError:
        raise ReleaseError("invalid-manifest", "manifest") from None
    names = {}
    for line, name in enumerate(listing.split("\n"), 1):
        name = name.removesuffix("\r")
        if not name:
            continue
        location = f"manifest:{line}"
        try:
            split_path(name)
        except ValueError:
            raise ReleaseError("invalid-manifest", location) from None
        if (name not in ROOT_FILES and not CODE_FILE.fullmatch(name)) or name.lower() in names:
            raise ReleaseError("invalid-manifest", location)
        names[name.lower()] = (name, location)
    listed = {name for name, _ in names.values()}
    if not SOURCE_REQUIRED <= listed:
        raise ReleaseError("incomplete-manifest", "manifest")
    if has_native_sources(listed):
        missing = (NATIVE_BUILD_FILES | NATIVE_REGRESSION_FILES | PLATFORM_FILES) - listed
        if missing:
            raise ReleaseError("incomplete-manifest", min(missing))
    scan_text(MANIFEST, manifest)

    files = {}
    total = 0
    for name, location in sorted(names.values()):
        value = read_file(root, name.split("/"), location, MAX_SOURCE)
        if name == MANIFEST and value != manifest:
            raise ReleaseError("changed-input", location)
        if name not in ICON_DIGESTS and name != MUSL_COPYRIGHT:
            # Match the public repository's LF text attributes across checkouts.
            value = value.replace(b"\r\n", b"\n")
        scan_member(name, value)
        total += len(value)
        if total > MAX_PAYLOAD:
            raise ReleaseError("bundle-too-large", "manifest")
        files[name] = value
    return files


def build_environment():
    # Keep the toolchain path, the Windows process environment, and settings
    # needed for locale and certificate trust when retrieving pinned archives.
    system_keys = (
        "PATH", "PATHEXT", "SystemRoot", "SystemDrive", "ComSpec", "WINDIR", "OS",
        "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432", "NUMBER_OF_PROCESSORS",
        "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR",
    )
    env = {name: value for name in system_keys if (value := os.environ.get(name)) is not None}
    env.update(TEMP=".", TMP=".", TMPDIR=".", SOURCE_DATE_EPOCH="315532800")
    return env


def stage_dependency_archives(root, staging, rules, offline):
    pins = DEPENDENCY_PIN.findall(rules.decode("utf-8"))
    if len(pins) != len(DEPENDENCY_NAMES) or {name for name, _, _ in pins} != DEPENDENCY_NAMES:
        raise ReleaseError("dependency-pins", V2_BUILD_RULES)
    try:
        cache = directory_path(root, DEPENDENCY_CACHE, "dependency cache")
    except FileNotFoundError:
        if offline:
            raise ReleaseError("dependency-missing", "offline cache") from None
        return False

    missing = []
    archives = directory_path(staging, DEPENDENCY_CACHE, "build cache", create=True)
    for name, algorithm, digest in pins:
        try:
            path_info(cache / name, name)
        except FileNotFoundError:
            missing.append(name)
            continue
        content = read_file(root, [*DEPENDENCY_CACHE, name], name, MAX_SOURCE)
        if DEPENDENCY_DIGEST[algorithm](content).hexdigest() != digest:
            raise ReleaseError("dependency-digest", name)
        (archives / name).write_bytes(content)
    if missing and offline:
        raise ReleaseError("dependency-missing", missing[0])
    return not missing


def verify_cmake_dependencies(root, staging, build_dir, files, dependencies):
    prefix = staging / ".local" / "v2" / "deps" / "sources"
    allowed = {(staging / name).resolve() for name in files}
    entries = [line.strip() for line in dependencies.decode("utf-8").splitlines() if line.startswith("    ")]
    if not entries:
        raise ReleaseError("runtime-dependency", "Ninja")
    for entry in entries:
        path = (build_dir / entry).resolve()
        if path.is_relative_to(root) and path not in allowed and not path.is_relative_to(prefix):
            raise ReleaseError("runtime-dependency", "Ninja")


def build_v2_runtime(root, files, scratch, offline):
    with tempfile.TemporaryDirectory(prefix="build-v2-", dir=scratch) as directory:
        staging = Path(directory)
        for name, content in files.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        use_offline = stage_dependency_archives(root, staging, files[V2_BUILD_RULES], offline)
        cmake, ninja, gcc = (shutil.which(tool) for tool in ("cmake", "ninja", "gcc"))
        if not all((cmake, ninja, gcc)):
            raise ReleaseError("runtime-build-unavailable", "CMake/Ninja/GCC")
        env = build_environment()
        env["CFLAGS"] = f'-Werror=date-time "-ffile-prefix-map={staging.as_posix()}=."'
        env["LDFLAGS"] = "-s -Wl,--no-insert-timestamp" if os.name == "nt" else "-s"
        compiler = Path(gcc).as_posix()

        def run_build(argv, step, *, capture=False):
            result = subprocess.run(
                argv, cwd=staging, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=False, timeout=180,
            )
            if result.returncode:
                raise ReleaseError("runtime-build-failed", step)
            return result.stdout

        run_build(
            [cmake, "-S", ".", "-B", "build", "-G", "Ninja", f"-DCMAKE_C_COMPILER={compiler}",
             "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_TESTING=OFF",
             f"-DHJPOST_OFFLINE={'ON' if use_offline else 'OFF'}"],
            "CMake configure",
        )
        run_build(
            [cmake, "--build", "build", "--target", "hjpost", "huaijin-post", "--parallel", "1"],
            "CMake compile",
        )
        dependencies = run_build([ninja, "-C", "build", "-t", "deps"], "Ninja dependencies", capture=True)
        verify_cmake_dependencies(root, staging, staging / "build", files, dependencies)

        binaries = {}
        for name in RUNTIME_BINARIES:
            binary = read_file(staging, ["build", name], name, MAX_SOURCE)
            scan_binary(name, binary)
            binaries[name] = binary
    return binaries


def build_legacy_runtime(files, scratch):
    compiler = shutil.which("gcc")
    sources = [name for name in files if name.startswith("src/") and name.endswith(".c")]
    if compiler is None or not sources:
        raise ReleaseError("runtime-build-unavailable", "GCC C23")
    with tempfile.TemporaryDirectory(prefix="build-", dir=scratch) as staging:
        staging = Path(staging)
        for name in files:
            if name.startswith(("src/", "include/")):
                target = staging / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(files[name])
        env = build_environment()

        def run_compiler(arguments):
            result = subprocess.run(
                [compiler, *arguments], cwd=staging, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=120,
            )
            if result.returncode:
                raise ReleaseError("runtime-build-failed", "GCC C23")

        allowed_dependencies = {name.encode("ascii") for name in files if name.startswith(("src/", "include/"))}
        objects = []
        for index, source in enumerate(sources):
            object_file = f"part-{index}.o"
            dependency_file = f"part-{index}.d"
            # Explicit relative object paths keep MinGW's assembler out of the Windows temp API.
            run_compiler(["-std=c23", "-O2", "-pipe", "-Werror=date-time",
                          f"-ffile-prefix-map={staging}=.", "-Iinclude", "-MMD", "-MF", dependency_file,
                          "-c", source, "-o", object_file])
            dependencies = read_file(staging, [dependency_file], source, MAX_SOURCE)
            # Relative source paths in the generated Make rule contain no spaces.
            rule = dependencies.replace(b"\r\n", b"\n").replace(b"\\\n", b" ")
            target, separator, listed = rule.partition(b":")
            declared = set(listed.split())
            if (
                not separator or target != object_file.encode("ascii")
                or source.encode("ascii") not in declared or not declared <= allowed_dependencies
            ):
                raise ReleaseError("runtime-dependency", source)
            objects.append(object_file)
        link_flags = []
        if os.name == "nt":
            # GNU ld handles PE startup sections itself. The collect2 wrapper's
            # narrow Windows temp paths cannot address this Unicode checkout.
            (staging / "native-link.specs").write_text("*linker:\nld\n\n", encoding="ascii")
            link_flags = ["-specs=native-link.specs", "-fno-use-linker-plugin", "-Wl,--no-insert-timestamp"]
        run_compiler(["-s", *link_flags, *objects, "-o", EXECUTABLE])
        binary = read_file(staging, [EXECUTABLE], EXECUTABLE, MAX_SOURCE)
        scan_binary(EXECUTABLE, binary)
    return {EXECUTABLE: binary}


def build_runtime(root, files, offline, guest_parts):
    if not RUNTIME_FILES <= files.keys():
        raise ReleaseError("incomplete-manifest", "runtime files")
    scratch = directory_path(root, [".local", "g6", "package"], "runtime build", create=True)
    if has_native_sources(files):
        guest = cage_guest_files(root, files, guest_parts)
        binaries = build_v2_runtime(root, files, scratch, offline)
        runtime_files = (
            RUNTIME_FILES | RUNTIME_LUA | {V2_NOTICES, MUSL_COPYRIGHT} | ICON_DIGESTS.keys()
            | PLATFORM_RUNTIME_FILES
        )
        binaries.update(guest)
    else:
        if guest_parts is not None:
            raise ReleaseError("invalid-arguments", "--cage-guest")
        binaries = build_legacy_runtime(files, scratch)
        runtime_files = RUNTIME_FILES
    return {name: files[name] for name in runtime_files} | binaries


def zip_payload(files):
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_STORED, allowZip64=False) as archive:
        for name, content in sorted(files.items()):
            member = ZipInfo(name, ZIP_EPOCH)
            member.create_system = 3
            permission = 0o755 if name in RUNTIME_BINARIES or name in {CAGE_GUEST, CAGE_LAUNCHER} else 0o644
            member.external_attr = (stat.S_IFREG | permission) << 16
            archive.writestr(member, content)
    return buffer.getvalue()


def verify_zip(archive_bytes, files, expected_digest):
    if sha256(archive_bytes).hexdigest() != expected_digest:
        raise ReleaseError("archive-changed", "ZIP")
    with ZipFile(BytesIO(archive_bytes), "r") as archive:
        if archive.namelist() != sorted(files):
            raise ReleaseError("unexpected-members", "ZIP")
        for member in archive.infolist():
            name = member.filename
            if member.file_size != len(files[name]) or member.compress_type != ZIP_STORED:
                raise ReleaseError("invalid-member", name)
            content = archive.read(member)
            if content != files[name]:
                raise ReleaseError("changed-member", name)
            scan_member(name, content)


def build_release(root, output_parts, runtime, offline=False, guest_parts=None):
    output = directory_path(root, output_parts, "output directory", create=True)
    output_identity = output.lstat()
    package = "huaijin-post-runtime.zip" if runtime else "huaijin-post-source.zip"
    checksum = package + ".sha256"
    lock = output / ("." + package + ".lock")
    try:
        lock.mkdir()
    except FileExistsError:
        raise ReleaseError("output-locked", package) from None

    def checked_output():
        path = directory_path(root, output_parts, "output directory")
        if not os.path.samestat(path.lstat(), output_identity):
            raise ReleaseError("output-changed", "output directory")
        return path

    def remove_publication():
        directory = checked_output()
        for name in (package, checksum):
            (directory / name).unlink(missing_ok=True)

    try:
        remove_publication()
        files = collect_sources(root)
        if runtime:
            files = build_runtime(root, files, offline, guest_parts)
        content = zip_payload(files)
        digest = sha256(content).hexdigest()
        digest_bytes = f"{digest}  {package}\n".encode("ascii")
        with tempfile.TemporaryDirectory(prefix=".release-", dir=checked_output()) as directory:
            stage = Path(directory)
            (stage / package).write_bytes(content)
            (stage / checksum).write_bytes(digest_bytes)
            verify_zip(read_file(stage, [package], package, MAX_ZIP), files, digest)
            (stage / package).replace(checked_output() / package)
            verify_zip(read_file(root, [*output_parts, package], package, MAX_ZIP), files, digest)
            if sha256(read_file(root, [*output_parts, package], package, MAX_ZIP)).hexdigest() != digest:
                raise ReleaseError("archive-changed", package)
            (stage / checksum).replace(checked_output() / checksum)
            if (
                read_file(root, [*output_parts, checksum], checksum, 256) != digest_bytes
                or sha256(read_file(root, [*output_parts, package], package, MAX_ZIP)).hexdigest() != digest
            ):
                raise ReleaseError("publication-changed", package)
    except BaseException:
        remove_publication()
        raise
    finally:
        checked_output()
        lock.rmdir()
    return package, digest


def main(argv=None):
    parser = Arguments(description=__doc__)
    parser.add_argument("--runtime", action="store_true", help="rebuild and bundle the native programs and runtime resources")
    parser.add_argument("--offline", action="store_true", help="build using only verified local dependency archives")
    parser.add_argument("--cage-guest", metavar="PROJECT_PATH", help="approved Linux Cage guest file within the project")
    parser.add_argument("--output-dir", default="dist", help="project-relative output directory (default: dist)")
    try:
        args = parser.parse_args(argv)
        if (args.offline or args.cage_guest is not None) and not args.runtime:
            raise ReleaseError("invalid-arguments", "command line")
        try:
            output_parts = split_path(args.output_dir)
        except ValueError:
            raise ReleaseError("unsafe-output", "output directory") from None
        guest_parts = None
        if args.cage_guest is not None:
            try:
                guest_parts = split_path(args.cage_guest)
            except ValueError:
                raise ReleaseError("unsafe-cage-guest", "--cage-guest") from None
        root = Path(__file__).resolve().parents[1]
        package, digest = build_release(root, output_parts, args.runtime, args.offline, guest_parts)
    except ReleaseError as error:
        print(f"release blocked: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("release blocked: interrupted at release pipeline", file=sys.stderr)
        return 1
    except Exception:
        print("release blocked: processing-error at release pipeline", file=sys.stderr)
        return 1
    print(f"{'/'.join(output_parts)}/{package}  SHA-256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
