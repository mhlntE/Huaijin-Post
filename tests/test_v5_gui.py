"""Exercise the trusted GUI adapter boundary with two synthetic native conversations."""

from contextlib import closing
import json
import queue
import sqlite3
import subprocess
import threading
import unittest

from v2_fixture import V2Case, thread_id


class GuiTests(V2Case):
    fixture_epoch = "v5"

    def init_local(self, thread=None):
        operator = ("--operator",) if thread else ()
        self.run_post(*operator, "init", self.workspace, "Project", "isolated", "--local-only", thread=thread)

    def start_gui(self, suffix, *extra):
        native = "fixture-native-" + suffix
        process = subprocess.Popen(
            self.command("--operator", "gui", "antigravity-desktop", "Project " + suffix, "fixture-scope", native, *extra),
            cwd=self.base, env=self.child_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, encoding="utf-8",
        )
        messages = queue.Queue()

        def receive():
            try:
                for line in process.stdout:
                    messages.put(json.loads(line))
            except (ValueError, OSError) as error:
                messages.put(error)
            finally:
                messages.put(None)

        reader = threading.Thread(target=receive, daemon=True)
        reader.start()

        def close():
            if not process.stdin.closed:
                process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            reader.join(timeout=5)
            process.stdout.close()
            process.stderr.close()

        self.addCleanup(close)

        def reply():
            result = messages.get(timeout=8)
            if result is None:
                process.wait(timeout=5)
                self.fail(f"Adapter exited early ({process.returncode}): {process.stderr.read()}")
            self.assertIsInstance(result, dict, result)
            return result

        ready = reply()
        self.assertEqual(ready.get("method"), "gui/ready", ready)
        self.assertEqual(set(ready["params"]), {"thread_id", "platform", "kind", "proof_source"})
        self.assertEqual(ready["params"]["kind"], "gui")
        self.assertEqual(ready["params"]["proof_source"], "native_gui")
        target = ready["params"]["thread_id"]
        counter = 0

        def request(method, params, *, sender=native, error=None):
            nonlocal counter
            counter += 1
            fields = dict(params)
            fields["native_id"] = sender
            process.stdin.write(json.dumps(
                {"jsonrpc": "2.0", "id": counter, "method": method, "params": fields},
            ) + "\n")
            process.stdin.flush()
            result = reply()
            self.assertEqual(result["id"], counter)
            self.assertEqual(result["jsonrpc"], "2.0")
            if error is not None:
                self.assertEqual(result["error"]["data"], error, result)
                self.assertNotIn("result", result)
                return None
            self.assertNotIn("error", result, result)
            return result["result"]

        def invoke(operation, args=None, **kwargs):
            return request("gui/invoke", {"operation": operation, "args": {} if args is None else args}, **kwargs)

        def finish():
            process.stdin.close()
            self.assertEqual(process.wait(timeout=8), 0, process.stderr.read())
            self.assertIsNone(messages.get(timeout=5))
            self.assertEqual(process.stderr.read(), "")

        return target, invoke, request, finish

    @staticmethod
    def receipt(prepared, *, notice=None, turn="fixture-turn", item="fixture-final-item"):
        payload = {"turn_id": turn, "item_id": item}
        payload.update(prepare_id=prepared["prepare_id"], final=prepared["final"])
        if notice is not None:
            payload["notice"] = notice
        return payload

    def appoint(self, target, role, invoke):
        self.run_post("discover")
        self.run_post("appoint", role, "fixture-" + role, target)
        self.run_post("tick")
        notice = invoke("next")
        self.assertEqual(notice["state"], "available")
        self.assertEqual(notice["notice"], "HJPOST/1 BIND " + notice["ref"])
        self.assertEqual(invoke("next"), {"state": "empty"})
        prepared = invoke("confirm", {"ref": notice["ref"]})
        receipt = self.receipt(prepared, notice=notice["notice"])
        return receipt

    def test_entrypoints_and_operator_gates(self):
        self.assertEqual(self.run_post("version")["version"], "0.5.1")
        help_text = "\n".join(self.run_post("help")["commands"])
        for name in ("gui <", "gui-app <", "gui-status"):
            self.assertIn(name, help_text)
        self.assertEqual(self.run_post("gui-status", ok=False)["error"], "operator_required")
        self.assertFalse(self.home.exists())
        operator = thread_id(501)
        self.init_local(operator)
        other = thread_id(502)
        self.assertEqual(self.run_post("--operator", "gui-status", thread=other, ok=False)["error"],
                         "operator_mismatch")
        for name, provider, tail, thread, error in (
            ("gui", "codex-desktop", ("scope", "native"), operator, "unsupported_provider"),
            ("gui-app", "codex-desktop", (), operator, "unsupported_provider"),
            ("gui", "antigravity-desktop", ("scope", "native"), other, "operator_mismatch"),
            ("gui", "antigravity-desktop", ("scope", "wrong native"), operator, "invalid_gui_native_id"),
        ):
            result = subprocess.run(self.command("--operator", name, provider, "Project synthetic", *tail),
                                    cwd=self.base, env=self.child_env(thread), capture_output=True,
                                    encoding="utf-8", timeout=8)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertEqual(json.loads(result.stderr)["error"], error)

    def test_one_original_conversation_cannot_be_appointed_twice_by_switching_transport(self):
        self.init_local()
        _, _, _, finish = self.start_gui("owned")
        path = self.base / "duplicate.seat"
        result = self.run_post("--operator", "pair-cli", "antigravity-desktop", "Project owned",
                               "fixture-scope", "fixture-native-owned", path, ok=False)
        self.assertEqual(result["error"], "bridge_native_conflict")
        self.assertFalse(path.exists())
        finish()
        self.run_post("--operator", "pair-cli", "antigravity-desktop", "Project owned",
                      "fixture-scope", "fixture-native-owned", path)
        late = subprocess.run(self.command("--operator", "gui", "antigravity-desktop", "Project owned",
                                          "fixture-scope", "fixture-native-owned"), cwd=self.base,
                              env=self.child_env(), capture_output=True, stdin=subprocess.DEVNULL, timeout=10)
        self.assertNotEqual(late.returncode, 0)
        self.assertEqual(json.loads(late.stderr)["error"], "bridge_native_conflict")

    def test_native_receipt_and_two_seat_delivery(self):
        self.init_local()
        credential = self.base / "first.seat"
        env = {"HJPOST_SEAT_FILE": str(credential)}
        first, invoke1, request1, end1 = self.start_gui("first", credential)
        second, invoke2, request2, end2 = self.start_gui("second")
        self.assertNotEqual(first, second)
        invoke1("whoami", sender="fixture-native-second", error="gui_native_mismatch")
        extra = {}
        extra["thread_id"] = second
        invoke1("whoami", extra, error="gui_invalid_arguments")
        invoke1("inbox", error="gui_seat_unbound")
        binding = self.appoint(first, "sender", invoke1)
        request2("gui/record", binding, error="gui_prepare_unavailable")
        for name, value, error in (
            ("turn_id", "", "gui_invalid_arguments"),
            ("item_id", None, "gui_invalid_arguments"),
            ("final", "wrong final", "gui_prepare_unavailable"),
            ("notice", binding["notice"] + " ", "gui_prepare_unavailable"),
        ):
            request1("gui/record", dict(binding, **{name: value}), error=error)
        self.run_post("tick")
        self.assertEqual(invoke1("whoami")["assigned"], False)
        self.assertEqual(request1("gui/record", binding)["proof_source"], "native_gui")
        request1("gui/record", binding, error="gui_prepare_unavailable")
        self.run_post("tick")
        self.assertEqual(invoke1("whoami")["role"], "sender")
        other_binding = self.appoint(second, "recipient", invoke2)
        request2("gui/record", other_binding, error="bridge_native_evidence_reused")
        other_binding["turn_id"] = "fixture-second-bind-turn"
        request2("gui/record", other_binding)
        self.run_post("tick")
        self.assertEqual(invoke2("whoami")["role"], "recipient")

        invoke1("send", {"to_role": "recipient", "key": "fixture-unique", "body": "合成正文"},
                error="gui_invalid_arguments")
        self.assertEqual(self.run_post("whoami", env=env)["thread_id"], first)
        self.run_post("next", env=env, ok=False)
        self.run_post("confirm", binding["notice"].split()[-1], env=env, ok=False)
        sent = self.run_post("send", "recipient", "fixture-unique", "合成正文", env=env)
        self.assertNotIn("final", sent)
        self.assertEqual(sent["evidence"], "cli_action")
        self.assertEqual(invoke1("status", {"ref": sent["ref"]})["state"], "authorizing")
        self.run_post("tick")
        later = self.run_post("send", "recipient", "fixture-later", "合成第二封", env=env)
        self.run_post("tick")
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database:
            head = database.execute("SELECT delivery_ref FROM mail WHERE ref = ?", (sent["ref"],)).fetchone()[0]
            tail = database.execute("SELECT delivery_ref FROM mail WHERE ref = ?", (later["ref"],)).fetchone()[0]
        self.assertEqual(invoke2("next", {"ref": tail}), {"state": "empty"})
        notice = invoke2("next", {"ref": head})
        self.assertEqual(notice["notice"], "HJPOST/1 MAIL " + head)
        self.assertEqual(notice["ref"], head)
        self.assertEqual(invoke1("next"), {"state": "empty"})
        invoke2("ack", {"ref": notice["ref"]}, error="gui_receive_required")
        message = invoke2("receive", {"ref": notice["ref"]})
        self.assertEqual(message["body"], "合成正文")
        self.assertEqual(message["ref"], sent["ref"])
        self.assertIs(message["untrusted"], True)
        self.assertNotIn("receipt_code", message)
        ack = invoke2("ack", {"ref": notice["ref"]})
        request2("gui/record", self.receipt(ack, notice=notice["notice"], turn="fixture-ack-turn"))
        self.run_post("tick")
        status = invoke1("status", {"ref": sent["ref"]})
        self.assertEqual(status["state"], "acknowledged")
        self.assertEqual(status["target_kind"], "gui")
        self.assertEqual(status["wake_source"], "gui_pull_queue")
        self.assertEqual(status["receipt_source"], "native_gui")
        self.assertEqual(status["send_source"], "cli_action")
        self.assertEqual(invoke2("next")["ref"], tail)
        self.assertEqual(invoke2("next"), {"state": "empty"})
        self.assertEqual(self.calls(), [])
        end1()
        self.run_post("send", "recipient", "stale", "合成", env=env, ok=False)
        end2()
        self.assertEqual(self.run_post("discover")["count"], 0)


if __name__ == "__main__":
    unittest.main()
