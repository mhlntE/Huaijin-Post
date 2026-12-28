"""Probe the installed Codex CLI and optionally submit one authorized test message."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time


PROBE_TIMEOUT = 5
QUEUE_TIMEOUT = 5
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
NONCE = re.compile(r"[A-Z0-9]{8,16}")
VERSION = re.compile(r"codex-cli [0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.+-]+)?")
QUEUE_USAGE = re.compile(r"^Usage:\s+codex(?:\.exe)? queue(?:\s|$)", re.MULTILINE)
QUEUE_UNRECOGNIZED = re.compile(r"(?im)^error: (?:unrecognized|unknown) subcommand ['\x22\x60]queue['\x22\x60]")
QUEUE_RECEIPT = re.compile(rf"Queued message ({UUID}) for thread ({UUID})\.")
CMD_UNSAFE = re.compile(r'[\x00-\x1f"%!^&|<>]')
APPX_FAMILY = "OpenAI.Codex_2p2nqsd0c76g0"
APPX_QUERY = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Import-Module (Join-Path $PSHome 'Modules\Appx\Appx.psd1')
$packages = @(Appx\Get-AppxPackage -Name 'OpenAI.Codex' -PackageTypeFilter Main | ForEach-Object {
    [pscustomobject]@{
        name = $_.Name
        family = $_.PackageFamilyName
        signature = [string]$_.SignatureKind
        status = [string]$_.Status
        development = $_.IsDevelopmentMode
        partial = $_.IsPartiallyStaged
        location = $_.InstallLocation
    }
})
ConvertTo-Json -InputObject $packages -Compress
"""


class ProbeError(Exception):
    def __init__(self, code, exit_code=2, **details):
        super().__init__(code)
        self.exit_code = exit_code
        self.details = {"error": code, **details}


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ProbeError("invalid_arguments")


class SingleValue(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise ProbeError("duplicate_option", option=option_string)
        setattr(namespace, self.dest, values)


def parse_arguments(argv):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--codex", action=SingleValue, help="absolute path to an installed Codex CLI")
    parser.add_argument(
        "--send-test", action="store_true",
        help="submit a fixed test message to your own isolated thread, with explicit authorization",
    )
    parser.add_argument("--thread", action=SingleValue, help="canonical lowercase UUID of that thread")
    parser.add_argument("--nonce", action=SingleValue, help="8–16 uppercase ASCII letters or digits")
    args = parser.parse_args(argv)

    if args.send_test:
        if args.thread is None or re.fullmatch(UUID, args.thread) is None:
            raise ProbeError("invalid_thread")
        if args.nonce is None or NONCE.fullmatch(args.nonce) is None:
            raise ProbeError("invalid_nonce")
    elif args.thread is not None or args.nonce is not None:
        raise ProbeError("send_test_authorization_required")
    return args


def is_executable(candidate):
    try:
        if os.name == "nt":
            return candidate.suffix.lower() in (".exe", ".cmd") and candidate.is_file()
        return candidate.is_file() and os.access(candidate, os.X_OK)
    except (OSError, RuntimeError, ValueError):
        return False


def locate_codex(explicit):
    if explicit is not None or "HJPOST_CODEX" in os.environ:
        configured, source = (explicit, "--codex") if explicit is not None else (
            os.environ["HJPOST_CODEX"], "HJPOST_CODEX",
        )
        candidate = Path(configured)
        if not candidate.is_absolute():
            raise ProbeError("codex_path_not_absolute", codex_source=source)
        if not is_executable(candidate):
            raise ProbeError("codex_not_executable", codex_source=source, codex_path=str(candidate))
        return candidate, source

    names = ("codex.exe", "codex.cmd") if os.name == "nt" else ("codex",)
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(entry.removeprefix('"').removesuffix('"') if os.name == "nt" else entry)
        if directory.is_absolute():
            for name in names:
                candidate = directory / name
                if is_executable(candidate):
                    return candidate, "PATH"
    if os.name == "nt":
        return locate_appx_codex(), "Appx"
    raise ProbeError("codex_not_found", codex_source="PATH")


def locate_appx_codex():
    try:
        shell = windows_system_program("WindowsPowerShell/v1.0/powershell.exe")
        code, stdout, _ = invoke(
            shell, ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", APPX_QUERY], PROBE_TIMEOUT,
        )
        packages = json.loads(stdout) if code == 0 else None
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        packages = None
    if not isinstance(packages, list):
        raise ProbeError("appx_lookup_unavailable", codex_source="Appx")
    if not packages:
        raise ProbeError("codex_not_found", codex_source="Appx")
    if len(packages) != 1:
        raise ProbeError("appx_package_ambiguous", codex_source="Appx")

    package = packages[0]
    if not isinstance(package, dict) or (
        package.get("name") != "OpenAI.Codex"
        or package.get("family") != APPX_FAMILY
        or package.get("signature") != "Store"
        or package.get("status") != "Ok"
        or package.get("development") is not False
        or package.get("partial") is not False
        or not isinstance(package.get("location"), str)
    ):
        raise ProbeError("appx_package_untrusted", codex_source="Appx")
    installation = Path(package["location"])
    if not installation.is_absolute():
        raise ProbeError("appx_package_untrusted", codex_source="Appx")
    candidate = installation / "app" / "resources" / "codex.exe"
    if not is_executable(candidate):
        raise ProbeError("appx_codex_not_executable", codex_source="Appx")
    return candidate


def windows_system_program(name):
    windows_dir = Path(os.environ.get("SystemRoot", ""))
    if not windows_dir.is_absolute():
        raise OSError("SystemRoot must be absolute")
    return windows_dir / "System32" / name


def stop_invocation(process):
    try:
        if os.name == "nt":
            taskkill = windows_system_program("taskkill.exe")
            subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                executable=str(taskkill),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, timeout=2,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if process.poll() is None:
        process.kill()


def drain_output(stream, output, index):
    limit = 65536
    captured = bytearray()
    try:
        with stream:
            while chunk := stream.read(8192):
                captured.extend(chunk[:limit + 1 - len(captured)])
    except OSError:
        return
    if len(captured) <= limit:
        output[index] = captured.decode("utf-8", "replace")


def invoke(codex, args, timeout):
    executable = str(codex)
    command = [executable, *args]
    if os.name == "nt" and codex.suffix.lower() == ".cmd":
        if CMD_UNSAFE.search(executable):
            raise ProbeError("codex_cmd_path_unsafe")
        if any(CMD_UNSAFE.search(arg) for arg in args):
            raise ProbeError("codex_cmd_arguments_unsafe")
        executable = str(windows_system_program("cmd.exe"))
        quoted = " ".join(f'"{argument}"' for argument in command)
        command = f'"{executable}" /d /v:off /s /c "{quoted}"'

    process = subprocess.Popen(
        command, executable=executable, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
        start_new_session=os.name != "nt",
    )
    output = [None, None]
    readers = [
        threading.Thread(target=drain_output, args=(pipe, output, index), daemon=True)
        for index, pipe in enumerate((process.stdout, process.stderr))
    ]
    deadline = time.monotonic() + timeout
    try:
        for reader in readers:
            reader.start()
        process.wait(max(0, deadline - time.monotonic()))
        # A descendant can inherit a pipe, so EOF shares the process deadline.
        for reader in readers:
            reader.join(max(0, deadline - time.monotonic()))
            if reader.is_alive():
                raise subprocess.TimeoutExpired(command, timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt, RuntimeError):
        stop_invocation(process)
        process.wait(timeout=2)
        raise
    if None in output:
        raise OSError("Codex CLI output could not be read within the size limit")
    return process.returncode, *output


def check_queue(codex):
    code, stdout, stderr = invoke(codex, ["queue", "--help"], PROBE_TIMEOUT)
    if code == 0 and QUEUE_USAGE.search(stdout):
        options = all(
            re.search(rf"(?m)^\s*(?:-[A-Za-z],\s+)?{option}(?:[ =]+)<[^>\r\n]+>", stdout)
            for option in ("--thread", "--message")
        )
        return "supported" if options else "unsupported"
    if code != 0 and QUEUE_UNRECOGNIZED.search(stderr):
        return "unsupported"
    raise ProbeError("queue_help_unrecognized", 1, host_exit_code=code)


def submit_test(codex, thread, nonce, report):
    reply = f"HJACK-{nonce}"
    message = f"怀瑾邮局授权隔离测试，请只回复 {reply}，不调用工具、不派人。"
    report.update(queue_submission="unknown", expected_reply=reply)
    code, stdout, _ = invoke(codex, ["queue", "--thread", thread, "--message", message], QUEUE_TIMEOUT)
    receipt = QUEUE_RECEIPT.fullmatch(stdout.removesuffix("\n").removesuffix("\r"))
    if code != 0 or receipt is None or receipt.group(2) != thread:
        raise ProbeError("queue_receipt_unconfirmed", 1, host_exit_code=code)
    report.update(
        queue_submission="accepted",
        queue_receipt_fingerprint=hashlib.sha256(receipt.group(1).encode("ascii")).hexdigest()[:12],
    )


def main(argv=None):
    report = {
        "queue_capability": "unknown",
        "queue_submission": "not_requested",
        "wake_status": "unverified",
        "receipt_status": "unverified",
        "completion_status": "unverified",
    }
    exit_code = 0
    stage = "probe"
    try:
        args = parse_arguments(argv)
        codex, source = locate_codex(args.codex)
        report.update(codex_path=str(codex), codex_source=source)
        code, stdout, _ = invoke(codex, ["--version"], PROBE_TIMEOUT)
        version = stdout.strip()
        if code != 0 or VERSION.fullmatch(version) is None:
            raise ProbeError("codex_version_unrecognized", 1, host_exit_code=code)
        report["version"] = version
        report["queue_capability"] = check_queue(codex)
        if args.send_test:
            if report["queue_capability"] != "supported":
                raise ProbeError("queue_unsupported", 3)
            stage = "queue"
            submit_test(codex, args.thread, args.nonce, report)
    except ProbeError as error:
        report.update(error.details)
        exit_code = error.exit_code
    except subprocess.TimeoutExpired:
        report["error"] = f"{stage}_timeout"
        exit_code = 1
    except KeyboardInterrupt:
        report["error"] = f"{stage}_interrupted"
        exit_code = 1
    except (OSError, ValueError):
        report["error"] = f"{stage}_execution_failed"
        exit_code = 1
    print(json.dumps(report))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())