"""V5-02/04/05/06 Grok Cloud contract tests. All boundary calls are synthetic."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import UUID
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "tools" / "grok" / "grok_cloud.py"
SCRATCH = ROOT / ".local" / "v5" / "grok-desktop"
AGENT = f"bc-{UUID(int=1)}"
OTHER = f"bc-{UUID(int=2)}"
RUN = f"run-{UUID(int=3)}"
THREAD = str(UUID(int=4))
REF = "a" * 32
KEY = "crsr_" + "z" * 64
AGENT_ROUTE = "/v1/agents/" + AGENT
RUN_ROUTE = AGENT_ROUTE + "/runs/" + RUN


class FakeTransport:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        return response


class FakePipe:
    def __init__(self, *, assigned=True, thread=THREAD, kind="MAIL", ref=REF):
        self.assigned = assigned
        self.thread = thread
        self.notice = {"state": "available", "ref": ref, "notice": f"HJPOST/1 {kind} {ref}"}
        self.calls = []

    def invoke(self, operation, args):
        self.calls.append((operation, args))
        if operation == "whoami":
            seat = {"platform": "grok-desktop", "kind": "gui", "proof_source": "native_gui",
                    "assigned": self.assigned}
            seat["thread_id"] = self.thread
            return seat
        if operation == "next":
            return self.notice
        raise AssertionError(f"Unexpected GUI method: {operation}")


def agent_reply(agent=AGENT, status="ACTIVE", latest=RUN):
    return 200, {"id": agent, "status": status, "env": {"type": "cloud"},
                 "latestRunId": latest, "url": "https://cursor.com/agents/" + agent,
                 "name": KEY, "createdAt": "2026-10-01T00:00:00Z"}


def run_reply(agent=AGENT, run=RUN, status="FINISHED"):
    return {"id": run, "agentId": agent, "status": status, "result": KEY,
            "createdAt": "2026-10-01T00:00:00Z", "updatedAt": "2026-10-01T00:00:05Z"}


def idle():
    return [agent_reply(), (200, run_reply())]


class GrokCloudTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(ENTRY.is_file(), "Grok Cloud adapter entrypoint is unavailable")
        spec = importlib.util.spec_from_file_location("grok_cloud", ENTRY)
        self.grok = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.grok)
        SCRATCH.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(prefix="grok-adapter-", dir=SCRATCH)
        self.addCleanup(directory.cleanup)
        self.ledger_path = Path(directory.name) / "grok-dispatch.sqlite3"
        self.ledger = self.grok.DispatchLedger(self.ledger_path)

    def remind(self, transport, pipe, kind="MAIL", ref=REF):
        return self.grok.remind(self.grok.CloudApi(transport), pipe, self.ledger,
                                agent_id=AGENT, expected_thread=THREAD, kind=kind, ref=ref)

    def test_read_only_status_matches_both_ids_and_hides_vendor_content(self):
        transport = FakeTransport(idle())
        status = self.grok.CloudApi(transport).status(AGENT, RUN)
        self.assertEqual(status["agent_id"], AGENT)
        self.assertEqual(status["run_id"], RUN)
        self.assertEqual(status["run_status"], "FINISHED")
        self.assertEqual(status["proof_source"], "cloud_agent_api")
        self.assertFalse(status["record_eligible"])
        self.assertFalse(status["wake_verified"])
        self.assertNotIn(KEY, json.dumps(status))
        self.assertFalse(self.ledger_path.exists())
        self.assertEqual(transport.calls, [("GET", AGENT_ROUTE, None), ("GET", RUN_ROUTE, None)])

    def test_cloud_status_rejects_cross_target_response(self):
        for responses in ([agent_reply(OTHER), (200, run_reply())], [agent_reply(), (200, run_reply(OTHER))]):
            with self.subTest(responses=responses):
                api = self.grok.CloudApi(FakeTransport(responses))
                with self.assertRaisesRegex(self.grok.AdapterError, "^cloud_target_mismatch$"):
                    api.status(AGENT, RUN)

    def test_mail_requires_active_binding_and_exact_local_notice(self):
        transport = FakeTransport(idle() + [(201, {"run": run_reply(status="CREATING")})])
        pipe = FakePipe()
        reply = self.remind(transport, pipe)
        self.assertEqual(reply["state"], "accepted")
        self.assertEqual(reply["ref"], REF)
        self.assertFalse(reply["wake_verified"])
        self.assertFalse(reply["record_eligible"])
        self.assertEqual(reply["proof_source"], "cloud_agent_api")
        self.assertEqual(pipe.calls, [("whoami", {}), ("next", {"ref": REF})])
        self.assertEqual(transport.calls[-1],
                         ("POST", AGENT_ROUTE + "/runs", {"prompt": {"text": "HJPOST/1 MAIL " + REF}}))
        self.assertEqual(len(transport.calls), 3)

    def test_bind_bootstrap_is_exact_and_leaves_no_gui_receipt(self):
        transport = FakeTransport(idle() + [(201, {"run": run_reply(status="CREATING")})])
        pipe = FakePipe(assigned=False, kind="BIND")
        reply = self.remind(transport, pipe, "BIND")
        self.assertEqual(reply["state"], "accepted")
        self.assertFalse(reply["record_eligible"])
        self.assertEqual(pipe.calls, [("whoami", {}), ("next", {"ref": REF})])
        self.assertEqual(transport.calls[-1][2], {"prompt": {"text": "HJPOST/1 BIND " + REF}})

    def test_wrong_thread_or_unbound_mail_never_claims_or_posts(self):
        for pipe, code in ((FakePipe(thread=AGENT), "gui_target_mismatch"),
                           (FakePipe(assigned=False), "gui_seat_unbound")):
            with self.subTest(code=code):
                transport = FakeTransport(idle() + [(201, {"run": run_reply()})])
                with self.assertRaisesRegex(self.grok.AdapterError, f"^{code}$"):
                    self.remind(transport, pipe)
                self.assertEqual(pipe.calls, [("whoami", {})])
                self.assertEqual(transport.calls, [])

    def test_empty_or_wrong_notice_never_posts(self):
        examples = [
            ({"state": "empty"}, "gui_notice_unavailable"),
            ({"state": "available", "ref": "b" * 32, "notice": "HJPOST/1 MAIL " + REF}, "gui_notice_mismatch"),
            ({"state": "available", "ref": REF, "notice": "HJPOST/1 BIND " + REF}, "gui_notice_mismatch"),
            ({"state": "available", "ref": REF, "notice": "HJPOST/1 MAIL " + REF + "\nACTION"}, "gui_notice_mismatch"),
        ]
        for response, code in examples:
            with self.subTest(response=response):
                transport = FakeTransport(idle())
                pipe = FakePipe()
                pipe.notice = response
                with self.assertRaisesRegex(self.grok.AdapterError, f"^{code}$"):
                    self.remind(transport, pipe)
                self.assertEqual(len(transport.calls), 2)
                self.assertFalse(self.ledger_path.exists())

    def test_busy_preflight_does_not_claim_or_post(self):
        transport = FakeTransport([agent_reply(), (200, run_reply(status="RUNNING"))])
        pipe = FakePipe()
        with self.assertRaisesRegex(self.grok.AdapterError, "^cloud_agent_busy$"):
            self.remind(transport, pipe)
        self.assertEqual(pipe.calls, [("whoami", {})])
        self.assertEqual(len(transport.calls), 2)

    def test_vendor_busy_race_takes_one_post_and_replay_is_rejected(self):
        transport = FakeTransport(idle() + [(409, {"error": {"code": "agent_busy", "message": KEY}})])
        with self.assertRaisesRegex(self.grok.AdapterError, "^cloud_agent_busy$"):
            self.remind(transport, FakePipe())
        self.assertEqual(sum(call[0] == "POST" for call in transport.calls), 1)
        self.ledger = self.grok.DispatchLedger(self.ledger_path)
        replay, pipe = FakeTransport(idle()), FakePipe()
        with self.assertRaisesRegex(self.grok.AdapterError, "^dispatch_replay$"):
            self.remind(replay, pipe)
        self.assertEqual(replay.calls, [])
        self.assertEqual(pipe.calls, [])

    def test_timeout_or_ambiguous_success_is_unknown_and_never_retried(self):
        for response, char in ((TimeoutError(KEY), "a"), ((201, {"run": run_reply(OTHER)}), "b"),
                               ((202, {"delivery": "queued"}), "c"), ((500, {"error": KEY}), "d")):
            with self.subTest(response_type=type(response), char=char):
                ref = char * 32
                transport = FakeTransport(idle() + [response])
                with self.assertRaisesRegex(self.grok.AdapterError, "^cloud_dispatch_unknown$"):
                    self.remind(transport, FakePipe(ref=ref), ref=ref)
                self.assertEqual(sum(call[0] == "POST" for call in transport.calls), 1)
                self.ledger = self.grok.DispatchLedger(self.ledger_path)
                with self.assertRaisesRegex(self.grok.AdapterError, "^dispatch_replay$"):
                    self.remind(FakeTransport([]), FakePipe(ref=ref), ref=ref)

    def test_missing_opt_in_or_inference_key_uses_no_transport(self):
        for args, key, code in (
            (["status", "--agent-id", AGENT], KEY, "cloud_authorization_required"),
            (["status", "--authorize", "--agent-id", AGENT], "sk-inference", "cloud_credential_required"),
            (["status", "--authorize", "--agent-id", AGENT], KEY + "\n", "cloud_credential_required"),
        ):
            with self.subTest(code=code), mock.patch.dict(os.environ, {self.grok.KEY_ENV: key}), \
                    mock.patch.object(self.grok, "HttpsTransport") as transport, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertNotEqual(self.grok.main(args), 0)
                self.assertEqual(json.loads(output.getvalue())["error"], code)
                self.assertNotIn(key, output.getvalue())
                transport.assert_not_called()

    def test_no_redirect_or_arbitrary_target_even_with_valid_key(self):
        with mock.patch.object(self.grok.http.client, "HTTPSConnection") as https:
            conn = https.return_value
            conn.getresponse.return_value.status = 307
            conn.getresponse.return_value.read.return_value = b'{"location":"https://example.invalid"}'
            t = self.grok.HttpsTransport(KEY)
            with self.assertRaisesRegex(self.grok.AdapterError, "^invalid_cloud_route$"):
                t.request("POST", "https://example.invalid/")
            https.assert_not_called()
            with self.assertRaisesRegex(self.grok.AdapterError, "^cloud_redirect_rejected$"):
                self.grok.CloudApi(t).status(AGENT)
            self.assertEqual(https.call_count, 1)
            self.assertEqual(https.call_args.args[0], "api.cursor.com")
            self.assertEqual(conn.request.call_count, 1)
            self.assertEqual(conn.request.call_args.args[:2], ("GET", AGENT_ROUTE))
            self.assertEqual(conn.request.call_args.kwargs["headers"]["Authorization"], "Bearer " + KEY)

    def test_post_rejects_bodies_other_than_fixed_reminder(self):
        with mock.patch.object(self.grok.http.client, "HTTPSConnection") as https:
            transport = self.grok.HttpsTransport(KEY)
            for body in ({"prompt": {"text": "run arbitrary instructions"}},
                         {"prompt": {"text": "HJPOST/1 BIND " + REF}, "delivery": "steer"}):
                with self.assertRaisesRegex(self.grok.AdapterError, "^invalid_cloud_route$"):
                    transport.request("POST", AGENT_ROUTE + "/runs", body)
            https.assert_not_called()


    def test_operator_cli_uses_exact_stdio_frames_and_never_passes_key_to_hjpost(self):
        class Sent(io.BytesIO):
            def close(self):
                self.frames = [json.loads(line) for line in self.getvalue().splitlines()]
                super().close()

        home = self.ledger_path.parent
        executable = home / "hjpost.exe"
        executable.touch()
        base = {"platform": "grok-desktop", "kind": "gui", "proof_source": "native_gui"}
        base["thread_id"] = THREAD
        frames = [
            {"jsonrpc": "2.0", "method": "gui/ready", "params": base},
            {"jsonrpc": "2.0", "id": 1, "result": {**base, "assigned": True}},
            {"jsonrpc": "2.0", "id": 2, "result": FakePipe().notice},
        ]
        process = mock.Mock()
        process.stdin = Sent()
        process.stdout = io.BytesIO(b"".join(json.dumps(frame).encode("utf-8") + b"\n" for frame in frames))
        transport = FakeTransport(idle() + [(201, {"run": run_reply(status="CREATING")})])
        args = ["remind", "--authorize", "--agent-id", AGENT, "--thread-id", THREAD,
                "--hjpost", str(executable), "--home", str(home), "--scope", "test-scope",
                "--title", "授权 合成席", "--kind", "MAIL", "--ref", REF]
        with mock.patch.dict(os.environ, {self.grok.KEY_ENV: KEY, "CODEX_THREAD_ID": THREAD}), \
                mock.patch.object(self.grok, "HttpsTransport", return_value=transport), \
                mock.patch.object(self.grok.subprocess, "Popen", return_value=process) as launch, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.grok.main(args), 0)
        self.assertEqual(json.loads(output.getvalue())["state"], "accepted")
        self.assertNotIn(KEY, output.getvalue())
        self.assertEqual(launch.call_args.args[0],
                         [str(executable), "--home", str(home), "--operator", "gui",
                          "grok-desktop", "授权 合成席", "test-scope", AGENT])
        self.assertNotIn(self.grok.KEY_ENV, launch.call_args.kwargs["env"])
        self.assertEqual(launch.call_args.kwargs["env"]["CODEX_THREAD_ID"], THREAD)
        self.assertFalse(launch.call_args.kwargs["shell"])
        self.assertEqual(process.stdin.frames, [
            {"jsonrpc": "2.0", "id": 1, "method": "gui/invoke",
             "params": {"native_id": AGENT, "operation": "whoami", "args": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "gui/invoke",
             "params": {"native_id": AGENT, "operation": "next", "args": {"ref": REF}}},
        ])

    def test_sqlite_reservation_is_atomic_across_ledger_handles(self):
        other = self.grok.DispatchLedger(self.ledger_path)
        self.ledger.reserve(REF)
        with self.assertRaisesRegex(self.grok.AdapterError, "^dispatch_replay$"):
            other.reserve(REF)
        self.assertTrue(other.seen(REF))


if __name__ == "__main__":
    unittest.main()
