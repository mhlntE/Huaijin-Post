"""One-shot Grok Build Cloud Agents adapter for an operator-authorized seat."""

import argparse
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import ssl
import subprocess
import threading
import time


KEY_ENV = "HJPOST_GROK_BUILD_API_KEY"
HOST = "api.cursor.com"
PLATFORM = "grok-desktop"
SOURCE = "cloud_agent_api"
TIMEOUT = 10
MAX_FRAME = 32768
MAX_RESPONSE = 512 * 1024
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
AGENT_ID = re.compile("bc-" + UUID)
RUN_ID = re.compile("run-" + UUID)
THREAD_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REF = re.compile("[0-9a-f]{32}")
SCOPE = re.compile("[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}")
KEY = re.compile(r"crsr_[A-Za-z0-9_-]{32,256}")
NOTICE = re.compile(r"HJPOST/1 (?:BIND|MAIL) [0-9a-f]{32}")
AGENT_PATH = "/v1/agents/bc-" + UUID
READ_ROUTE = re.compile(AGENT_PATH + "(?:/runs/run-" + UUID + ")?")
WRITE_ROUTE = re.compile(AGENT_PATH + "/runs")
RUNNING = ("CREATING", "RUNNING", "WAITING_FOR_BACKGROUND_WORK")
TERMINAL = ("FINISHED", "ERROR", "CANCELLED", "EXPIRED")


class AdapterError(Exception):
    pass


def require(condition, code):
    if not condition:
        raise AdapterError(code)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def safe_result(state, **fields):
    return {"ok": True, "state": state, "proof_source": SOURCE,
            "wake_verified": False, "record_eligible": False, **fields}


def json_object(raw, error):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, error)
            value[key] = item
        return value

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError):
        raise AdapterError(error) from None
    require(isinstance(value, dict), error)
    return value


def fixed_body(body):
    if not isinstance(body, dict) or set(body) != {"prompt"}:
        return False
    prompt = body["prompt"]
    return isinstance(prompt, dict) and set(prompt) == {"text"} and matches(NOTICE, prompt["text"])


class HttpsTransport:
    """Direct, validated TLS to the documented API origin, with a wall time limit."""

    def __init__(self, credential):
        require(matches(KEY, credential), "cloud_credential_required")
        self._credential = credential

    def request(self, method, path, body=None):
        read = method == "GET" and matches(READ_ROUTE, path) and body is None
        write = method == "POST" and matches(WRITE_ROUTE, path) and fixed_body(body)
        require(read or write, "invalid_cloud_route")
        result = queue.Queue(maxsize=1)
        deadline = time.monotonic() + TIMEOUT

        def perform():
            try:
                result.put(self._exchange(method, path, body, deadline))
            except AdapterError as error:
                result.put(error)
            except TimeoutError:
                result.put(AdapterError("cloud_timeout"))
            except (OSError, http.client.HTTPException, ValueError):
                result.put(AdapterError("cloud_transport_error"))

        threading.Thread(target=perform, daemon=True).start()
        try:
            response = result.get(timeout=TIMEOUT)
        except queue.Empty:
            raise AdapterError("cloud_timeout") from None
        if isinstance(response, AdapterError):
            raise response
        return response

    def _exchange(self, method, path, body, deadline):
        # A direct context keeps certificate verification without SSLKEYLOGFILE.
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_default_certs()
        headers = {"Authorization": "Bearer " + self._credential, "Accept": "application/json"}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        with closing(http.client.HTTPSConnection(HOST, port=443, timeout=TIMEOUT, context=tls)) as conn:
            conn.connect()
            require(time.monotonic() < deadline, "cloud_timeout")
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            if response.status not in (200, 201, 409):
                return response.status, {}
            raw = response.read(MAX_RESPONSE + 1)
            require(len(raw) <= MAX_RESPONSE, "cloud_invalid_response")
            return response.status, json_object(raw, "cloud_invalid_response")


def remote_error(status, result):
    if 300 <= status < 400:
        return "cloud_redirect_rejected"
    if status == 409:
        error = result.get("error") if isinstance(result, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if code == "agent_busy":
            return "cloud_agent_busy"
        if code == "agent_archived":
            return "cloud_agent_archived"
    return {
        400: "cloud_request_rejected", 401: "cloud_credential_rejected",
        403: "cloud_access_denied", 404: "cloud_target_unavailable",
        409: "cloud_request_rejected", 429: "cloud_rate_limited",
    }.get(status, "cloud_unavailable")


def check_run(value, agent_id, run_id=None):
    require(isinstance(value, dict) and value.get("agentId") == agent_id, "cloud_target_mismatch")
    run = value.get("id")
    require(matches(RUN_ID, run) and (run_id is None or run == run_id), "cloud_target_mismatch")
    status = value.get("status")
    require(status in RUNNING + TERMINAL, "cloud_invalid_response")
    return run, status


class CloudApi:
    def __init__(self, transport):
        self.transport = transport

    def _get(self, route):
        try:
            status, result = self.transport.request("GET", route)
        except TimeoutError:
            raise AdapterError("cloud_timeout") from None
        except OSError:
            raise AdapterError("cloud_transport_error") from None
        require(status == 200, remote_error(status, result))
        require(isinstance(result, dict), "cloud_invalid_response")
        return result

    def status(self, agent_id, run_id=None):
        require(matches(AGENT_ID, agent_id), "invalid_cloud_agent_id")
        require(run_id is None or matches(RUN_ID, run_id), "invalid_cloud_run_id")
        path = f"/v1/agents/{agent_id}"
        agent = self._get(path)
        require(agent.get("id") == agent_id, "cloud_target_mismatch")
        env = agent.get("env")
        require(isinstance(env, dict) and env.get("type") == "cloud", "cloud_target_unsupported")
        state = agent.get("status")
        require(state in ("ACTIVE", "IDLE", "ARCHIVED"), "cloud_invalid_response")
        result = safe_result("status", agent_id=agent_id, agent_status=state)
        latest = agent.get("latestRunId")
        require(latest is None or matches(RUN_ID, latest), "cloud_invalid_response")
        query_run = run_id if run_id is not None else latest
        if query_run is not None:
            run, state = check_run(self._get(f"{path}/runs/{query_run}"), agent_id, query_run)
            result.update(run_id=run, run_status=state)
        return result

    def require_idle(self, agent_id):
        status = self.status(agent_id)
        require(status["agent_status"] != "ARCHIVED", "cloud_agent_archived")
        require(status.get("run_status") not in RUNNING, "cloud_agent_busy")
        require(status.get("run_status") in TERMINAL or status["agent_status"] == "IDLE",
                "cloud_idle_unverified")

    def dispatch(self, agent_id, text):
        require(matches(AGENT_ID, agent_id) and matches(NOTICE, text), "invalid_cloud_route")
        route = f"/v1/agents/{agent_id}/runs"
        try:
            status, result = self.transport.request("POST", route, {"prompt": {"text": text}})
            if status == 201:
                require(isinstance(result, dict), "cloud_invalid_response")
                return check_run(result.get("run"), agent_id)
        except (AdapterError, OSError):
            raise AdapterError("cloud_dispatch_unknown") from None
        if status in (400, 401, 403, 404, 409, 429) or 300 <= status < 400:
            raise AdapterError(remote_error(status, result))
        raise AdapterError("cloud_dispatch_unknown")


class DispatchLedger:
    """A durable pre-POST reservation, including ambiguous and refused attempts."""

    def __init__(self, path):
        self.path = path

    def _connect(self):
        require(not self.path.is_symlink(), "dispatch_ledger_unavailable")
        return sqlite3.connect(self.path, timeout=2)

    def seen(self, ref):
        require(not self.path.is_symlink(), "dispatch_ledger_unavailable")
        if not self.path.exists():
            return False
        try:
            with closing(self._connect()) as db:
                row = db.execute("SELECT 1 FROM attempts WHERE ref = ?", (ref,)).fetchone()
                return row is not None
        except sqlite3.Error:
            raise AdapterError("dispatch_ledger_unavailable") from None

    def reserve(self, ref):
        try:
            with closing(self._connect()) as db, db:
                db.execute("PRAGMA synchronous = FULL")
                db.execute("CREATE TABLE IF NOT EXISTS attempts (ref TEXT PRIMARY KEY) WITHOUT ROWID")
                db.execute("INSERT INTO attempts (ref) VALUES (?)", (ref,))
        except sqlite3.IntegrityError:
            raise AdapterError("dispatch_replay") from None
        except sqlite3.Error:
            raise AdapterError("dispatch_ledger_unavailable") from None


def seat_matches(value, expected_thread):
    return isinstance(value, dict) and value.get("thread_id") == expected_thread \
        and value.get("platform") == PLATFORM and value.get("kind") == "gui" \
        and value.get("proof_source") == "native_gui"


class GuiPipe:
    """Talk only to the installed local operator-mode hjpost over framed stdio."""

    def __init__(self, executable, home, title, scope, agent_id, expected_thread):
        self.command = [str(executable), "--home", str(home), "--operator", "gui",
                        PLATFORM, title, scope, agent_id]
        self.home = home
        self.agent_id = agent_id
        self.expected_thread = expected_thread
        self.frames = queue.Queue(maxsize=4)
        self.sequence = 0
        self.process = None

    def _read_stdout(self):
        try:
            while raw := self.process.stdout.readline(MAX_FRAME + 1):
                require(len(raw) <= MAX_FRAME and raw.endswith(b"\n"), "gui_protocol_invalid")
                self.frames.put_nowait(json_object(raw, "gui_protocol_invalid"))
        except (AdapterError, OSError, ValueError, queue.Full):
            pass
        finally:
            try:
                self.frames.put_nowait(None)
            except queue.Full:
                pass

    def _receive(self):
        try:
            frame = self.frames.get(timeout=TIMEOUT)
        except queue.Empty:
            raise AdapterError("gui_pipe_timeout") from None
        require(frame is not None and frame.get("jsonrpc") == "2.0", "gui_pipe_unavailable")
        return frame

    def __enter__(self):
        allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TMP",
                   "TEMP", "TMPDIR", "LANG", "LC_ALL", "CODEX_THREAD_ID"}
        child_env = {name: value for name, value in os.environ.items() if name.upper() in allowed}
        try:
            self.process = subprocess.Popen(self.command, cwd=self.home, env=child_env,
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, shell=False)
        except OSError:
            raise AdapterError("gui_pipe_unavailable") from None
        threading.Thread(target=self._read_stdout, daemon=True).start()
        try:
            ready = self._receive()
            require(ready.get("method") == "gui/ready" and "id" not in ready
                    and seat_matches(ready.get("params"), self.expected_thread), "gui_target_mismatch")
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                self.process.kill()
                self.process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.process.stdout.close()

    def invoke(self, operation, args):
        require((operation == "whoami" and args == {}) or
                (operation == "next" and set(args) == {"ref"} and matches(REF, args["ref"])),
                "gui_operation_forbidden")
        self.sequence += 1
        params = {"operation": operation, "args": args}
        params["native_id"] = self.agent_id
        request = {"jsonrpc": "2.0", "id": self.sequence, "method": "gui/invoke", "params": params}
        try:
            self.process.stdin.write(json.dumps(request).encode("utf-8") + b"\n")
            self.process.stdin.flush()
        except OSError:
            raise AdapterError("gui_pipe_unavailable") from None
        response = self._receive()
        require(type(response.get("id")) is int and response["id"] == self.sequence,
                "gui_protocol_invalid")
        require("error" not in response and isinstance(response.get("result"), dict),
                "gui_request_rejected")
        return response["result"]


def remind(api, pipe, ledger, *, agent_id, expected_thread, kind, ref):
    require(matches(AGENT_ID, agent_id) and matches(THREAD_ID, expected_thread)
            and kind in ("MAIL", "BIND") and matches(REF, ref), "invalid_reminder")
    require(not ledger.seen(ref), "dispatch_replay")
    seat = pipe.invoke("whoami", {})
    require(seat_matches(seat, expected_thread) and type(seat.get("assigned")) is bool, "gui_target_mismatch")
    require(kind == "BIND" or seat["assigned"], "gui_seat_unbound")
    api.require_idle(agent_id)
    notice = pipe.invoke("next", {"ref": ref})
    require(isinstance(notice, dict) and notice.get("state") != "empty", "gui_notice_unavailable")
    text = f"HJPOST/1 {kind} {ref}"
    require(notice.get("state") == "available" and notice.get("ref") == ref
            and notice.get("notice") == text, "gui_notice_mismatch")
    ledger.reserve(ref)
    run, status = api.dispatch(agent_id, text)
    result = safe_result("accepted", agent_id=agent_id, ref=ref, run_id=run, run_status=status)
    result["thread_id"] = expected_thread
    return result


class ArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        raise AdapterError("invalid_arguments")


def parse_args(args):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="Read the exact cloud agent and run", allow_abbrev=False)
    reminder = commands.add_parser("remind", help="Dispatch one matched reminder", allow_abbrev=False)
    for command in (status, reminder):
        command.add_argument("--authorize", action="store_true")
        command.add_argument("--agent-id", required=True)
    status.add_argument("--run-id")
    reminder.add_argument("--hjpost", required=True, type=Path)
    reminder.add_argument("--home", required=True, type=Path)
    reminder.add_argument("--scope", required=True)
    reminder.add_argument("--title", required=True)
    reminder.add_argument("--thread-id", required=True)
    reminder.add_argument("--kind", required=True, choices=("BIND", "MAIL"))
    reminder.add_argument("--ref", required=True)
    return parser.parse_args(args)


def run(args):
    options = parse_args(args)
    require(options.authorize, "cloud_authorization_required")
    require(matches(AGENT_ID, options.agent_id), "invalid_cloud_agent_id")
    credential = os.environ.get(KEY_ENV)
    require(matches(KEY, credential), "cloud_credential_required")
    api = CloudApi(HttpsTransport(credential))
    if options.command == "status":
        return api.status(options.agent_id, options.run_id)

    title = options.title
    require(title.strip() and len(title.encode("utf-8")) <= 1024
            and all(ord(char) >= 32 and ord(char) != 127 for char in title), "invalid_gui_title")
    require(matches(SCOPE, options.scope) and matches(THREAD_ID, options.thread_id)
            and matches(REF, options.ref), "invalid_reminder")
    require(options.hjpost.is_absolute() and options.home.is_absolute(), "absolute_local_paths_required")
    executable = options.hjpost.resolve(strict=True)
    home = options.home.resolve(strict=True)
    require(executable.name.lower() in ("hjpost", "hjpost.exe")
            and executable.is_file() and home.is_dir(), "invalid_local_paths")
    ledger = DispatchLedger(home / "grok-cloud-dispatch.sqlite3")
    require(not ledger.seen(options.ref), "dispatch_replay")
    with GuiPipe(executable, home, title, options.scope, options.agent_id, options.thread_id) as pipe:
        return remind(api, pipe, ledger, agent_id=options.agent_id, expected_thread=options.thread_id,
                      kind=options.kind, ref=options.ref)


def main(args=None):
    try:
        output = run(args)
    except AdapterError as error:
        output = {"ok": False, "error": str(error), "proof_source": SOURCE,
                  "record_eligible": False, "wake_verified": False}
    except (OSError, UnicodeError, RuntimeError, ValueError):
        output = {"ok": False, "error": "adapter_unavailable", "proof_source": SOURCE,
                  "record_eligible": False, "wake_verified": False}
    print(json.dumps(output, separators=(",", ":")))
    return 0 if output["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
