"""Synthetic BDD ID-01/02 and PATH-01/02 coverage for the roster CLI."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from uuid import NAMESPACE_OID, UUID, uuid5

ROOT = Path(__file__).resolve().parents[1]
AREA = ROOT / ".local" / "roster"
TOOL = ROOT / "tools" / "codex_roster.py"
PREFIX = "HJLab-SAMPLE12-"
MARKER = "private fixture preview"

FAKE = r'''
import json
import os
from pathlib import Path
import sys
from uuid import NAMESPACE_OID, UUID, uuid5

def fixture_id(seat):
    bits = uuid5(NAMESPACE_OID, f"roster fixture {seat}").int
    return str(UUID(int=(bits & ~(0xf << 76)) | (7 << 76)))

mode = os.environ["ROSTER_MODE"]
if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.177.0" if mode == "old" else "codex-cli 0.178.0")
    sys.exit()
if sys.argv[1:] != ["app-server", "--stdio"]:
    sys.exit(11)
workspace = str(Path.cwd())
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    with open(os.environ["ROSTER_LOG"], "a", encoding="utf-8") as log:
        log.write(line)
    if method == "initialized":
        continue
    params = request["params"]
    if method == "initialize":
        result = {}
    elif method == "thread/list":
        cursor = params.get("cursor")
        seats = [4, 3, 2, 1] if cursor is None else [8, 7, 6, 5] if cursor == "first" else [10, 9]
        rows = [{
            "cwd": workspace, "name": f"HJLab-SAMPLE12-{seat:02}",
            "source": "vscode", "preview": "private fixture preview", "id": fixture_id(seat),
        } for seat in seats]
        if cursor is None:
            if mode == "other_cwd":
                rows[0]["cwd"] = workspace + " other"
            if mode == "title":
                rows[0]["name"] += " extra"
            if mode == "dupe_id":
                rows[0]["id"] = rows[1]["id"]
            if mode == "dupe_title":
                rows[0]["name"] = rows[1]["name"]
            if mode == "unknown_source":
                rows[0]["source"] = "unknown"
            if mode == "bad_id":
                rows[0]["id"] = "potentially private opaque value"
        if mode == "incomplete" and cursor == "second":
            rows.pop()
        next_cursor = "first" if cursor is None or mode == "loop" else "second" if cursor == "first" else None
        result = {"data": rows, "nextCursor": next_cursor}
    elif method == "thread/read":
        assert params == {"threadId": fixture_id(9), "includeTurns": False}
        result = {"thread": {
            "cwd": workspace, "id": fixture_id(9),
            "turns": [{"private": "private fixture preview"}] if mode == "read_turns" else [],
            "forkedFromId": fixture_id(1) if mode == "fork" else fixture_id(2) if mode == "other_fork" else None,
        }}
    else:
        sys.exit(12)
    print(json.dumps({"id": request["id"], "result": result}), flush=True)
'''


def fixture_id(seat):
    bits = uuid5(NAMESPACE_OID, f"roster fixture {seat}").int
    return str(UUID(int=(bits & ~(0xf << 76)) | (7 << 76)))


class CodexRosterTest(unittest.TestCase):
    def setUp(self):
        if not AREA.resolve().is_relative_to(ROOT):
            raise RuntimeError("Roster test directory points outside the project")
        AREA.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=AREA)
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name).resolve()
        self.workspace = directory / "项目 space"
        self.workspace.mkdir()
        self.outside = directory / "outside cwd"
        self.outside.mkdir()
        install = directory / "Codex 安装"
        install.mkdir()
        script = install / "fixture.py"
        script.write_text(FAKE, encoding="utf-8")
        wrapper = install / ("codex.cmd" if os.name == "nt" else "codex")
        if os.name == "nt":
            wrapper.write_text(
                f'@echo off\n@"{sys.executable}" -B -I "%~dp0fixture.py" %*\n',
                encoding="utf-8",
            )
        else:
            wrapper.write_text(
                f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -B -I {shlex.quote(str(script))} "$@"\n',
                encoding="utf-8",
            )
            wrapper.chmod(0o700)
        self.log = directory / "rpc.jsonl"
        self.env = os.environ | {
            "HJPOST_CODEX": str(wrapper), "ROSTER_LOG": str(self.log), "ROSTER_MODE": "",
            "TMP": str(directory), "TEMP": str(directory), "TMPDIR": str(directory),
        }

    def roster(self, *flags, mode="", args=None):
        if self.log.exists():
            self.log.unlink()
        result = subprocess.run(
            [sys.executable, "-B", "-I", str(TOOL),
             *(args if args is not None else ["--workspace", str(self.workspace), "--prefix", PREFIX]),
             *flags],
            cwd=self.outside, env=self.env | {"ROSTER_MODE": mode},
            capture_output=True, encoding="utf-8", timeout=25,
        )
        calls = []
        if self.log.exists():
            calls = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return result, calls

    def test_id_01_anonymous_exact_pages_from_foreign_cwd(self):
        result, calls = self.roster()
        self.assertEqual(result.returncode, 0, "The roster must succeed through its public command.")
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {
            "count": 10, "pages": 3, "source_kinds": ["vscode"], "fork_09_from_01": "unknown",
        })
        self.assertEqual([call["method"] for call in calls],
                         ["initialize", "initialized", "thread/list", "thread/list", "thread/list"])
        for request in calls[2:]:
            self.assertEqual(request["params"]["cwd"], str(self.workspace))
            self.assertEqual(request["params"]["searchTerm"], PREFIX)
            self.assertIs(request["params"]["useStateDbOnly"], True)
            self.assertIs(request["params"]["currentAccountOnly"], True)
            self.assertEqual(request["params"]["sourceKinds"], ["cli", "vscode", "appServer"])

    def test_id_01_ids_need_opt_in_and_are_sorted_by_seat(self):
        result, _ = self.roster("--emit-ids")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.splitlines(), [fixture_id(seat) for seat in range(1, 11)])

    def test_id_01_refuses_invalid_or_incomplete_rosters_without_output(self):
        modes = {
            "other_cwd": "unexpected_workspace", "dupe_id": "duplicate_thread",
            "dupe_title": "duplicate_thread", "title": "unexpected_title",
            "unknown_source": "unexpected_source", "bad_id": "invalid_thread_id",
            "incomplete": "incomplete_roster", "loop": "invalid_cursor",
        }
        for mode, error in modes.items():
            with self.subTest(mode=mode):
                result, _ = self.roster("--emit-ids", mode=mode)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(json.loads(result.stderr), {"error": error})

    def test_id_02_fork_reads_only_seat_09_without_turns(self):
        for mode, verified in (("fork", True), ("other_fork", False), ("", "unknown")):
            with self.subTest(mode=mode):
                result, calls = self.roster("--verify-fork", mode=mode)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)["fork_09_from_01"], verified)
                self.assertEqual([call["params"] for call in calls if call["method"] == "thread/read"],
                                 [{"threadId": fixture_id(9), "includeTurns": False}])
        result, _ = self.roster("--verify-fork", mode="read_turns")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn(MARKER, result.stderr)

    def test_path_02_scope_validation_happens_before_starting_server(self):
        workspace = ["--workspace", str(self.workspace)]
        invalid = [
            [], ["--workspace", "relative", "--prefix", PREFIX],
            [*workspace, "--prefix", "HJLab-ab7777-"],
            [*workspace, "--prefix", "HJLab-ABC12-"],
            [*workspace, "--prefix", "HJLab-ABCDEFGHIJKLMNOPQ-"],
            ["--workspace", str(self.workspace / "missing"), "--prefix", PREFIX],
            [*workspace, *workspace, "--prefix", PREFIX],
            [*workspace, "--prefix", PREFIX, "--verify-fork", "--emit-ids"],
        ]
        for args in invalid:
            with self.subTest(args=args):
                result, calls = self.roster(args=args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertEqual(calls, [])

    def test_path_02_unsupported_cli_does_not_issue_an_unfiltered_list(self):
        result, calls = self.roster(mode="old")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stderr), {"error": "unsupported_codex_version"})
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
