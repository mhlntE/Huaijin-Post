"""Discover exactly ten authorized test threads through the local Codex app-server."""

import json
import os
from pathlib import Path
from queue import Queue
import re
import runpy
import subprocess
import sys
from threading import Thread
from uuid import UUID

# Isolated Python does not add the script directory to the module search path.
probe = runpy.run_path(str(Path(__file__).resolve().with_name("codex_probe.py")))
ProbeError = probe["ProbeError"]
MIN_VERSION = (0, 178, 0)  # First locally verified protocol with all required filters.
PREFIX = re.compile(r"HJLab-[A-Z0-9]{6,16}-")
SOURCES = ("cli", "vscode", "appServer")
SEAT_COUNT = 10
MAX_PAGES = 11
MAX_FRAME_BYTES = 2 * 1024 * 1024
SERVER_TIMEOUT = 12


def options(argv):
    parser = probe["ArgumentParser"](description=__doc__, allow_abbrev=False)
    parser.add_argument("--workspace", required=True, action=probe["SingleValue"],
                        help="absolute path to the authorized workspace")
    parser.add_argument("--prefix", required=True, action=probe["SingleValue"],
                        help="HJLab- followed by 6 to 16 uppercase ASCII letters or digits and a hyphen")
    parser.add_argument("--codex", action=probe["SingleValue"],
                        help="absolute path to an installed Codex CLI")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--emit-ids", action="store_true", help="emit only the ten IDs in seat order")
    output.add_argument("--verify-fork", action="store_true",
                        help="after closing the roster, check metadata for whether 09 forked from 01")
    args = parser.parse_args(argv)
    workspace = Path(args.workspace)
    if not workspace.is_absolute():
        raise ProbeError("workspace_not_absolute")
    try:
        workspace = workspace.resolve(strict=True)
        if not workspace.is_dir():
            raise ProbeError("workspace_unavailable")
    except (OSError, ValueError, RuntimeError) as error:
        raise ProbeError("workspace_unavailable") from error
    if PREFIX.fullmatch(args.prefix) is None:
        raise ProbeError("invalid_experiment_prefix")
    return args, str(workspace)


def choose_cli(explicit):
    codex, _ = probe["locate_codex"](explicit)
    code, stdout, _ = probe["invoke"](codex, ["--version"], probe["PROBE_TIMEOUT"])
    version = re.fullmatch(r"codex-cli ([0-9]+)\.([0-9]+)\.([0-9]+)([-+][A-Za-z0-9.+-]+)?",
                           stdout.strip())
    if code != 0 or version is None:
        raise ProbeError("unsupported_codex_version", 1)
    numbers = tuple(int(version[index]) for index in (1, 2, 3))
    suffix = version[4] or ""
    if numbers < MIN_VERSION or (numbers == MIN_VERSION and suffix.startswith("-")):
        raise ProbeError("unsupported_codex_version", 1)
    return codex


def start_server(codex, workspace):
    executable = str(codex)
    command = [executable, "app-server", "--stdio"]
    if os.name == "nt" and codex.suffix.lower() == ".cmd":
        if probe["CMD_UNSAFE"].search(executable):
            raise ProbeError("codex_cmd_path_unsafe")
        executable = str(probe["windows_system_program"]("cmd.exe"))
        quoted = " ".join(f'"{argument}"' for argument in command)
        command = f'"{executable}" /d /v:off /s /c "{quoted}"'
    return subprocess.Popen(
        command, executable=executable, cwd=workspace, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def send(process, request):
    process.stdin.write(json.dumps(request, ensure_ascii=True).encode("ascii") + b"\n")
    process.stdin.flush()


def rpc(process, request_id, method, params):
    send(process, {"id": request_id, "method": method, "params": params})
    while True:
        line = process.stdout.readline(MAX_FRAME_BYTES + 1)
        if not line or len(line) > MAX_FRAME_BYTES or not line.endswith(b"\n"):
            raise ProbeError("invalid_server_frame", 1)
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise ProbeError("invalid_server_reply", 1)
        if "method" in reply:
            continue
        if type(reply.get("id")) is not int or reply["id"] != request_id:
            raise ProbeError("unexpected_server_reply", 1)
        if "error" in reply:
            raise ProbeError("app_server_request_failed", 1)
        if not isinstance(reply.get("result"), dict):
            raise ProbeError("invalid_server_reply", 1)
        return reply["result"]


def canonical_thread_id(value):
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        thread_id = UUID(value)
    except ValueError:
        return False
    return thread_id.version == 7 and str(thread_id) == value


def check_workspace(thread, workspace):
    cwd = thread.get("cwd")
    if not isinstance(cwd, str) or str(Path(cwd)) != workspace:
        raise ProbeError("unexpected_workspace", 1)


def read_fork(process, request_id, ids, workspace):
    result = rpc(process, request_id, "thread/read", {"threadId": ids[8], "includeTurns": False})
    thread = result.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != ids[8] or thread.get("turns") not in (None, []):
        raise ProbeError("unexpected_fork_metadata", 1)
    check_workspace(thread, workspace)
    source = thread.get("forkedFromId")
    if source is None:
        return "unknown"
    if not canonical_thread_id(source):
        raise ProbeError("unexpected_fork_metadata", 1)
    return source == ids[0]


def collect(process, workspace, prefix, verify_fork):
    rpc(process, 0, "initialize", {
        "clientInfo": {"name": "huaijin-post-roster", "version": "1.0"},
        "capabilities": {"explicitGatewayOauth": True},
    })
    send(process, {"method": "initialized"})
    filters = {
        "cwd": workspace, "searchTerm": prefix, "useStateDbOnly": True,
        "currentAccountOnly": True, "sourceKinds": list(SOURCES), "modelProviders": [], "limit": 4,
    }
    names = [f"{prefix}{seat:02}" for seat in range(1, SEAT_COUNT + 1)]
    threads, seen_ids, cursors, sources = {}, set(), set(), set()
    for page in range(1, MAX_PAGES + 1):
        result = rpc(process, page, "thread/list", filters)
        rows = result.get("data")
        if not isinstance(rows, list):
            raise ProbeError("invalid_server_reply", 1)
        for row in rows:
            if not isinstance(row, dict):
                raise ProbeError("invalid_server_reply", 1)
            check_workspace(row, workspace)
            title, thread_id, source = row.get("name"), row.get("id"), row.get("source")
            if title not in names:
                raise ProbeError("unexpected_title", 1)
            if not canonical_thread_id(thread_id):
                raise ProbeError("invalid_thread_id", 1)
            if title in threads or thread_id in seen_ids:
                raise ProbeError("duplicate_thread", 1)
            if source not in SOURCES:
                raise ProbeError("unexpected_source", 1)
            threads[title] = thread_id
            seen_ids.add(thread_id)
            sources.add(source)
        cursor = result.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise ProbeError("invalid_cursor", 1)
        cursors.add(cursor)
        filters["cursor"] = cursor
    else:
        raise ProbeError("pagination_limit", 1)
    if len(threads) != SEAT_COUNT:
        raise ProbeError("incomplete_roster", 1)
    ids = [threads[name] for name in names]
    fork_status = read_fork(process, page + 1, ids, workspace) if verify_fork else "unknown"
    return ids, {"count": len(ids), "pages": page, "source_kinds": sorted(sources),
                 "fork_09_from_01": fork_status}


def transact(codex, workspace, args):
    process = start_server(codex, workspace)
    results = Queue(maxsize=1)

    def query():
        try:
            results.put(collect(process, workspace, args.prefix, args.verify_fork))
        except (ProbeError, OSError, ValueError, RecursionError) as error:
            results.put(error)

    reader = Thread(target=query, daemon=True)
    try:
        reader.start()
        reader.join(SERVER_TIMEOUT)
        if reader.is_alive():
            raise ProbeError("app_server_timeout", 1)
        if results.empty():
            raise ProbeError("app_server_execution_failed", 1)
        result = results.get_nowait()
        if isinstance(result, Exception):
            raise result
        process.stdin.close()
        process.wait(timeout=2)
        if process.returncode:
            raise ProbeError("app_server_execution_failed", 1)
        return result
    finally:
        if process.poll() is None or reader.is_alive():
            probe["stop_invocation"](process)
            process.wait(timeout=2)
        if reader.is_alive():
            reader.join(timeout=2)
        if not reader.is_alive():
            process.stdin.close()
            process.stdout.close()


def main(argv=None):
    try:
        args, workspace = options(argv)
        ids, summary = transact(choose_cli(args.codex), workspace, args)
        print("\n".join(ids) if args.emit_ids else json.dumps(summary))
        return 0
    except ProbeError as error:
        status, message = error.exit_code, error.details["error"]
    except subprocess.TimeoutExpired:
        status, message = 1, "codex_timeout"
    except KeyboardInterrupt:
        status, message = 1, "interrupted"
    except (OSError, ValueError, RuntimeError, RecursionError):
        status, message = 1, "app_server_execution_failed"
    print(json.dumps({"error": message}), file=sys.stderr)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
