"""Synthetic Codex app-server and queue fixture for the V2 binary."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import NAMESPACE_OID, UUID, uuid5


ROOT = Path(__file__).resolve().parents[1]


def thread_id(number):
    value = uuid5(NAMESPACE_OID, f"hjpost synthetic thread {number}").int
    return str(UUID(int=(value & ~(15 << 76)) | (7 << 76)))


def thread_row(number, workspace, title=None, source="vscode"):
    return {"id": thread_id(number), "cwd": str(workspace),
            "name": f"Project {number}" if title is None else title, "source": source}


def final_turn(number, final, notice=None, *, status="completed", phase="final_answer", completed_at=None):
    items = []
    if notice is not None:
        items.append({"id": f"synthetic-user-{number}", "type": "userMessage",
                      "content": [{"type": "text", "text": notice}]})
    items.append({"id": f"synthetic-final-{number}", "type": "agentMessage",
                  "phase": phase, "text": final})
    return {"id": f"synthetic-turn-{number}", "status": status, "items": items,
            "itemsView": "full", "completedAt": int(time.time()) if completed_at is None else completed_at}


class V2Case(unittest.TestCase):
    fixture_dir = "hub"
    fixture_epoch = "v2"
    maxDiff = None

    def setUp(self):
        configured = os.environ.get("HJPOST_TEST_EXE")
        filename = "hjpost.exe" if os.name == "nt" else "hjpost"
        self.exe = Path(configured or ROOT / ".local" / "build" / filename).resolve()
        if not self.exe.is_file():
            self.skipTest(f"V2 binary missing: {self.exe}")
        area = (ROOT / ".local" / self.fixture_epoch / self.fixture_dir).resolve()
        if not area.is_relative_to(ROOT):
            raise RuntimeError("V2 fixture directory must be inside the project")
        area.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="合成 测试 ", dir=area)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.workspace = self.base / "workspace 合成"
        self.workspace.mkdir()
        self.home = self.base / "data 合成"
        self.state_file = self.base / "state.json"
        self.log_file = self.base / "calls.jsonl"
        self.state = {"threads": [], "turns": {}, "queue": "accepted", "page_size": 5}
        self.write_state()
        if os.name == "nt":
            self.host = self.base / "fake codex.cmd"
            # CMD's default code page does not reliably decode absolute Unicode names.
            self.host.write_bytes(b'@echo off\r\n"%HJPOST_FIXTURE_PYTHON%" -B -I "%HJPOST_FIXTURE_SCRIPT%" %*\r\n')
        else:
            import shlex

            self.host = self.base / "fake codex"
            self.host.write_text(
                f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -B -I {shlex.quote(__file__)} \"$@\"\n",
                encoding="utf-8",
            )
            self.host.chmod(0o700)

    def write_state(self):
        staging = self.state_file.with_suffix(".next")
        staging.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        staging.replace(self.state_file)

    def set_threads(self, rows):
        self.state["threads"] = rows
        self.write_state()

    def set_turns(self, thread, rows):
        self.state["turns"][thread] = rows
        self.write_state()

    def calls(self):
        if not self.log_file.is_file():
            return []
        return [json.loads(line) for line in self.log_file.read_text(encoding="utf-8").splitlines()]

    def queue_calls(self):
        return [call for call in self.calls() if call.get("args", [None])[0] == "queue"]

    def child_env(self, thread=None, overrides=None):
        env = os.environ.copy()
        for name in ("CODEX_THREAD_ID", "HJPOST_HOME", "HJPOST_CODEX", "HJPOST_SEAT_FILE"):
            env.pop(name, None)
        env.update(HJPOST_FIXTURE_PYTHON=sys.executable,
                   HJPOST_FIXTURE_SCRIPT=str(Path(__file__).resolve()),
                   HJPOST_FIXTURE_STATE=str(self.state_file),
                   HJPOST_FIXTURE_LOG=str(self.log_file),
                   PYTHONUTF8="1", TMP=str(self.base), TEMP=str(self.base), TMPDIR=str(self.base))
        if thread is not None:
            env["CODEX_THREAD_ID"] = thread
        if overrides:
            env.update(overrides)
        return env

    def command(self, *args, executable=None):
        return [str(executable or self.exe), "--home", str(self.home), *map(str, args)]

    def run_post(self, *args, thread=None, ok=True, env=None, executable=None, pass_fds=()):
        completed = subprocess.run(self.command(*args, executable=executable), cwd=self.base,
                                   env=self.child_env(thread, env), capture_output=True, pass_fds=pass_fds,
                                   encoding="utf-8", timeout=25)
        actual_success = completed.returncode == 0
        self.assertEqual(actual_success, ok, (args, completed.stdout, completed.stderr))
        self.assertEqual(len(completed.stdout.splitlines()), 1, completed.stdout)
        reply = json.loads(completed.stdout)
        self.assertIs(reply["ok"], ok, reply)
        return reply

    def init(self, prefix="Project", profile="isolated", *, thread=None):
        prefix_args = ("--operator",) if thread is not None else ()
        return self.run_post(*prefix_args, "init", self.workspace, prefix, profile, self.host, thread=thread)


def fake_codex(args):
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    state_path = Path(os.environ["HJPOST_FIXTURE_STATE"])
    log_path = Path(os.environ["HJPOST_FIXTURE_LOG"])

    def record(event):
        with log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(event, ensure_ascii=False) + "\n")

    def current():
        return json.loads(state_path.read_text(encoding="utf-8"))

    if args == ["--version"]:
        print("codex-cli 0.180.0-alpha.5")
        return 0
    if len(args) == 5 and args[:2] == ["queue", "--thread"] and args[3] == "--message":
        record({"args": args, "thread": args[2], "message": args[4]})
        mode = current()["queue"]
        if mode == "block":
            time.sleep(20)
            return 1
        if mode in ("unknown", "malformed"):
            print("unconfirmed fixture queue")
            return 0 if mode == "malformed" else 1
        target = thread_id(9999) if mode == "wrong_target" else args[2]
        queue_id = uuid5(NAMESPACE_OID, f"hjpost fixture {args[2]} {args[4]}")
        print(f"Queued message {queue_id} for thread {target}.")
        return 0
    if args != ["app-server", "--stdio"]:
        return 11

    standalone = None
    thread_scope = {}
    turn_notice = None

    def emit(event):
        print(json.dumps(event), flush=True)

    for line in sys.stdin:
        request = json.loads(line)
        method = request.get("method")
        if method is None and standalone and request.get("id") == "synthetic-tool-result":
            result = request["result"]
            assert result["success"] and len(result["contentItems"]) == 1
            final = json.loads(result["contentItems"][0]["text"])["final"]
            turn = final_turn(1, final, turn_notice)
            state = current()
            state["turns"][standalone] = [turn]
            updated = state_path.with_suffix(".fake-next")
            updated.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            updated.replace(state_path)
            emit({"method": "turn/completed", "params": thread_scope | {"turn": turn}})
            continue
        record(request)
        if method == "initialized":
            continue
        params = request.get("params", {})
        state = current()
        if method in state.get("failed_methods", []):
            error = {"code": -32603, "message": "synthetic upstream failure"}
            print(json.dumps({"id": request["id"], "error": error}), flush=True)
            continue
        if method == "initialize":
            result = {"serverInfo": {"name": "synthetic-codex", "version": "1"}}
        elif method == "thread/start" and state.get("standalone"):
            standalone = state["standalone"]
            thread_scope["threadId"] = standalone
            result = {"thread": {"id": standalone, "cwd": params["cwd"], "ephemeral": False, "turns": []},
                      "cwd": params["cwd"], "model": params["model"], "approvalPolicy": "on-request",
                      "sandbox": {"type": "readOnly"}}
        elif method == "thread/name/set" and standalone:
            assert params["threadId"] == standalone
            result = {}
        elif method == "turn/start" and standalone:
            assert params["threadId"] == standalone and len(params["input"]) == 1
            turn_notice = params["input"][0]["text"]
            assert turn_notice.startswith("HJPOST/1 BIND ")
            partial_turn = final_turn(1, "synthetic pending", turn_notice, status="inProgress")
            partial_turn["items"].pop()
            emit({"id": request["id"], "result": {"turn": partial_turn}})
            tool_args = {"operation": "confirm", "args": [turn_notice.removeprefix("HJPOST/1 BIND ")]}
            tool = {"id": "synthetic-cli-call", "type": "dynamicToolCall", "status": "inProgress",
                    "tool": "hjpost", "arguments": tool_args}
            scope = thread_scope | {"turnId": partial_turn["id"]}
            emit({"method": "item/started", "params": scope | {"item": tool}})
            emit({"id": "synthetic-tool-result", "method": "item/tool/call",
                  "params": scope | {"callId": tool["id"], "tool": tool["tool"], "arguments": tool_args}})
            continue
        elif method == "thread/list":
            rows = state["threads"]
            start = int(params.get("cursor") or 0)
            end = start + min(state["page_size"], params.get("limit", 100))
            result = {"data": rows[start:end], "nextCursor": str(end) if end < len(rows) else None}
        elif method == "thread/read":
            row = next((row for row in state["threads"] if row["id"] == params["threadId"]), None)
            result = {"thread": {**row, "turns": []}} if row else {}
        elif method == "thread/turns/list":
            turns = state["turns"].get(params["threadId"], [])
            start = int(params.get("cursor") or 0)
            end = start + params.get("limit", len(turns))
            result = {"data": turns[start:end], "nextCursor": str(end) if end < len(turns) else None}
        elif method == "thread/items/list":
            turns = state["turns"].get(params["threadId"], [])
            turn = next((turn for turn in turns if turn["id"] == params["turnId"]), None)
            result = {"data": turn["items"] if turn else [], "nextCursor": None}
        else:
            return 12
        emit({"id": request["id"], "result": result})
    return 0


if __name__ == "__main__":
    sys.exit(fake_codex(sys.argv[1:]))
