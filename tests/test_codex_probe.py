"""Behavior coverage for BDD PATH-01/02/03 and GUI-04/05 using a synthetic CLI."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid


PROJECT = Path(__file__).resolve().parents[1]
PROBE = PROJECT / "tools" / "codex_probe.py"
TEST_AREA = PROJECT / ".local" / "probe"
THREAD = str(uuid.uuid5(uuid.NAMESPACE_OID, "huaijin-post synthetic target"))
NONCE = "HJTEST123"
MESSAGE = "怀瑾邮局授权隔离测试，请只回复 HJACK-HJTEST123，不调用工具、不派人。"
SEND = ("--send-test", "--thread", THREAD, "--nonce", NONCE)

FAKE_CODEX = '''
import json
import os
from pathlib import Path
import sys
import time
import uuid

sys.stdout.reconfigure(encoding="utf-8")
args = sys.argv[1:]
with Path(os.environ["PROBE_TEST_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps([str(Path(sys.argv[0]).parent), args]) + "\\n")

mode = os.environ.get("PROBE_TEST_MODE", "")
if args == ["--version"]:
    print("other-cli 1.2.3" if mode == "other_cli" else "codex-cli 1.2.3")
elif args == ["queue", "--help"]:
    if mode == "unknown_help":
        print("transport unavailable", file=sys.stderr)
        sys.exit(1)
    if mode == "no_queue":
        print("error: unrecognized subcommand 'queue'", file=sys.stderr)
        sys.exit(2)
    print("Usage: codex queue [OPTIONS]")
    print("  --thread <THREAD>")
    if mode != "no_message":
        print("  --message <TEXT>")
elif len(args) == 5 and args[0:2] == ["queue", "--thread"] and args[3] == "--message":
    if mode == "timeout":
        time.sleep(30)
    if mode == "nonzero":
        print("synthetic private output", file=sys.stderr)
        sys.exit(1)
    if mode == "ambiguous":
        print("synthetic private output")
    else:
        wrong_thread = uuid.uuid5(uuid.NAMESPACE_OID, "huaijin-post synthetic mismatch")
        message_id = uuid.uuid5(uuid.NAMESPACE_OID, "huaijin-post synthetic message")
        thread = wrong_thread if mode == "wrong_thread" else args[2]
        print(f"Queued message {message_id} for thread {thread}.")
else:
    sys.exit(3)
'''


class CodexProbeTest(unittest.TestCase):
    def setUp(self):
        if not TEST_AREA.resolve().is_relative_to(PROJECT):
            raise RuntimeError("Probe test directory points outside the project")
        TEST_AREA.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=TEST_AREA)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.cwd = self.root / "unrelated working directory"
        self.cwd.mkdir()
        self.log = self.root / "invocations.jsonl"
        self.path_cli = self.make_cli("PATH 安装")
        self.env = os.environ.copy()
        self.env.pop("HJPOST_CODEX", None)
        self.env.pop("PROBE_TEST_MODE", None)
        self.env.update(
            PATH=str(self.path_cli.parent),
            PROBE_TEST_LOG=str(self.log),
            TEMP=str(self.root),
            TMP=str(self.root),
            TMPDIR=str(self.root),
        )

    def make_cli(self, directory):
        folder = self.root / directory
        folder.mkdir()
        script = folder / "fake_codex.py"
        script.write_text(FAKE_CODEX, encoding="utf-8")
        if os.name == "nt":
            wrapper = folder / "codex.cmd"
            wrapper.write_text(
                f'@echo off\n@"{sys.executable}" -B "%~dp0fake_codex.py" %*\n',
                encoding="utf-8",
            )
        else:
            wrapper = folder / "codex"
            wrapper.write_text(
                f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -B "${{0%/*}}/fake_codex.py" "$@"\n',
                encoding="utf-8",
            )
            wrapper.chmod(0o700)
        return wrapper

    def probe(self, *args, exit_code=0):
        result = subprocess.run(
            [sys.executable, "-B", str(PROBE), *args],
            cwd=self.cwd,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            timeout=25,
        )
        self.assertEqual(result.returncode, exit_code, (result.stdout, result.stderr))
        self.assertFalse(result.stderr, result.stderr)
        return json.loads(result.stdout)

    def in_process_probe(self, appx_invoke, *args, exit_code=0):
        spec = importlib.util.spec_from_file_location("codex_probe", PROBE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        output = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), redirect_stdout(output):
            with mock.patch.object(module, "invoke", side_effect=appx_invoke):
                actual = module.main(args)
        self.assertEqual(actual, exit_code, output.getvalue())
        return json.loads(output.getvalue())

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_path_01_foreign_cwd_and_unicode_install(self):
        (self.path_cli.parent / "codex.ps1").write_text("throw 'must never run'", encoding="utf-8")
        result = self.probe()
        self.assertEqual(result["codex_source"], "PATH")
        self.assertEqual(result["codex_path"], str(self.path_cli))
        self.assertEqual(result["version"], "codex-cli 1.2.3")
        self.assertEqual(result["queue_capability"], "supported")
        self.assertEqual(result["queue_submission"], "not_requested")
        self.assertEqual([args for _, args in self.calls()], [["--version"], ["queue", "--help"]])

    def test_path_01_relative_path_entry_does_not_choose_cwd(self):
        self.env["PATH"] = os.pathsep.join(["", "relative"])
        self.in_process_probe(lambda *_: (0, "[]", ""), exit_code=2)
        self.assertEqual(self.calls(), [])

    def test_path_02_option_environment_and_path_precedence(self):
        env_cli = self.make_cli("configured from environment")
        cli = self.make_cli("configured from option")
        self.env["HJPOST_CODEX"] = str(env_cli)
        selected = self.probe("--codex", str(cli))
        self.assertEqual((selected["codex_source"], selected["codex_path"]), ("--codex", str(cli)))
        selected = self.probe()
        self.assertEqual((selected["codex_source"], selected["codex_path"]), ("HJPOST_CODEX", str(env_cli)))
        self.assertEqual([folder for folder, _ in self.calls()], [str(cli.parent)] * 2 + [str(env_cli.parent)] * 2)

    def test_path_02_invalid_explicit_selection_does_not_fall_back(self):
        env_cli = self.make_cli("valid environment fallback")
        self.env["HJPOST_CODEX"] = str(env_cli)
        selections = [("", "codex_path_not_absolute"), (str(self.path_cli.name), "codex_path_not_absolute"),
                      (str(self.root / "missing"), "codex_not_executable")]
        for path, expected in selections:
            with self.subTest(path=path):
                self.assertEqual(self.probe("--codex", path, exit_code=2)["error"], expected)
        for path, expected in selections:
            with self.subTest(env_path=path):
                self.env["HJPOST_CODEX"] = path
                self.assertEqual(self.probe(exit_code=2)["error"], expected)
        self.assertEqual(self.calls(), [])

    def test_path_02_selected_program_must_identify_as_codex(self):
        self.env["PROBE_TEST_MODE"] = "other_cli"
        result = self.probe(exit_code=1)
        self.assertEqual(result["error"], "codex_version_unrecognized")
        self.assertEqual(result["queue_capability"], "unknown")
        self.assertEqual([args for _, args in self.calls()], [["--version"]])

    def test_path_03_relocated_install_and_missing_old_install(self):
        old_folder = self.path_cli.parent
        new_folder = self.root / "新盘布局 relocated"
        shutil.move(str(old_folder), str(new_folder))
        result = self.in_process_probe(lambda *_: (0, "[]", ""), exit_code=2)
        self.assertEqual(result["error"], "codex_not_found")
        self.env["PATH"] = str(new_folder)
        result = self.probe()
        self.assertEqual(result["codex_path"], str(new_folder / self.path_cli.name))
        self.assertEqual({folder for folder, _ in self.calls()}, {str(new_folder)})

    @unittest.skipUnless(os.name == "nt", "Windows command wrapper rules")
    def test_path_02_windows_ignores_ps1_and_refuses_unsafe_cmd_path(self):
        ps1 = self.path_cli.parent / "codex.ps1"
        ps1.write_text("throw 'must never run'", encoding="utf-8")
        self.assertEqual(self.probe("--codex", str(ps1), exit_code=2)["error"], "codex_not_executable")
        unsafe_cli = self.make_cli("percent %PROBE_TEST_LOG% path")
        self.assertEqual(
            self.probe("--codex", str(unsafe_cli), exit_code=2)["error"],
            "codex_cmd_path_unsafe",
        )
        self.assertEqual(self.calls(), [])

    def appx_package(self):
        package = self.root / "OpenAI Codex package"
        binary = package / "app" / "resources" / "codex.exe"
        binary.parent.mkdir(parents=True)
        binary.touch()
        return binary, {
            "name": "OpenAI.Codex",
            "family": "OpenAI.Codex_2p2nqsd0c76g0",
            "signature": "Store",
            "status": "Ok",
            "development": False,
            "partial": False,
            "location": str(package),
        }

    @unittest.skipUnless(os.name == "nt", "Windows Appx resolution")
    def test_path_01_windows_appx_uses_only_current_user_package_then_read_only_cli(self):
        binary, metadata = self.appx_package()
        self.env["PATH"] = ""
        invocations = []

        def invoke(program, args, _):
            invocations.append((program, args))
            if len(invocations) == 1:
                return 0, json.dumps([metadata]), ""
            if args == ["--version"]:
                return 0, "codex-cli 1.2.3", ""
            return 0, "Usage: codex queue [OPTIONS]\n --thread <THREAD>\n --message <TEXT>\n", ""

        result = self.in_process_probe(invoke)
        self.assertEqual(result["codex_source"], "Appx")
        self.assertEqual(result["codex_path"], str(binary))
        self.assertEqual(result["queue_capability"], "supported")
        self.assertEqual(result["queue_submission"], "not_requested")
        shell, command = invocations[0]
        self.assertEqual(shell, Path(self.env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        self.assertEqual(command[:-1], ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"])
        self.assertIn("Appx\\Get-AppxPackage -Name 'OpenAI.Codex' -PackageTypeFilter Main", command[-1])
        self.assertNotIn("-AllUsers", command[-1])
        self.assertNotIn(str(self.root), command[-1])
        self.assertEqual(invocations[1:], [(binary, ["--version"]), (binary, ["queue", "--help"])])

    @unittest.skipUnless(os.name == "nt", "Windows Appx resolution")
    def test_path_02_windows_appx_fails_closed_on_ambiguous_or_untrusted_package(self):
        _, metadata = self.appx_package()
        self.env["PATH"] = ""
        cases = [
            ([metadata, metadata], "appx_package_ambiguous"),
            ([dict(metadata, family="Unrelated_family")], "appx_package_untrusted"),
            ([dict(metadata, signature="Developer")], "appx_package_untrusted"),
            ([dict(metadata, status="Modified")], "appx_package_untrusted"),
            ([dict(metadata, development=True)], "appx_package_untrusted"),
            ([dict(metadata, partial=True)], "appx_package_untrusted"),
            ([dict(metadata, location="relative")], "appx_package_untrusted"),
            ([dict(metadata, location=str(self.root / "missing"))], "appx_codex_not_executable"),
        ]
        for manifest, expected in cases:
            with self.subTest(expected=expected, manifest=manifest):
                fake = mock.Mock(return_value=(0, json.dumps(manifest), ""))
                result = self.in_process_probe(fake, exit_code=2)
                self.assertEqual((result["error"], result["codex_source"]), (expected, "Appx"))
                self.assertEqual(result["queue_submission"], "not_requested")
                fake.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows Appx resolution")
    def test_path_02_windows_appx_uncertain_query_has_explicit_failure(self):
        self.env["PATH"] = ""
        for response in [(1, "", "synthetic package diagnostic"), (0, "{}", ""), (0, "", "")]:
            with self.subTest(response=response):
                fake = mock.Mock(return_value=response)
                result = self.in_process_probe(fake, exit_code=2)
                self.assertEqual(result["error"], "appx_lookup_unavailable")
                self.assertNotIn("synthetic package diagnostic", json.dumps(result))
                fake.assert_called_once()

    def test_path_01_probe_with_disk_output_disabled(self):
        hooks = self.root / "test_hooks"
        hooks.mkdir()
        (hooks / "sitecustomize.py").write_text(
            "import tempfile\n"
            "def reject_temp_file(*args, **kwargs):\n"
            "    raise OSError('temporary files are disabled by the test')\n"
            "tempfile.TemporaryFile = reject_temp_file\n"
            "tempfile.NamedTemporaryFile = reject_temp_file\n",
            encoding="utf-8",
        )
        self.env["PYTHONPATH"] = str(hooks)
        result = self.probe()
        self.assertEqual(result["queue_capability"], "supported")

    def test_gui_04_target_and_nonce_require_explicit_send(self):
        invalid = [
            ("--thread", THREAD, "--nonce", NONCE), ("--send-test",),
            ("--send-test", "--thread", THREAD, "--nonce", "INVALID&"),
            ("--send-test", "--thread", THREAD.upper(), "--nonce", NONCE),
            ("--send-test", "--thread", THREAD, "--thread", THREAD, "--nonce", NONCE),
            ("--send", "--thread", THREAD, "--nonce", NONCE),
            (*SEND, "--message", "arbitrary text"),
        ]
        for args in invalid:
            with self.subTest(args=args):
                result = self.probe(*args, exit_code=2)
                self.assertEqual(result["queue_submission"], "not_requested")
        self.assertEqual(self.calls(), [])

    def test_gui_04_missing_queue_or_target_option_prevents_send(self):
        for mode in ("no_queue", "no_message"):
            with self.subTest(mode=mode):
                self.env["PROBE_TEST_MODE"] = mode
                result = self.probe(*SEND, exit_code=3)
                self.assertEqual(result["queue_capability"], "unsupported")
                self.assertEqual(result["queue_submission"], "not_requested")
        self.assertEqual([args for _, args in self.calls()], [["--version"], ["queue", "--help"]] * 2)

    def test_gui_04_unexpected_help_failure_is_unknown_and_prevents_send(self):
        self.env["PROBE_TEST_MODE"] = "unknown_help"
        result = self.probe(*SEND, exit_code=1)
        self.assertEqual(result["queue_capability"], "unknown")
        self.assertEqual(result["queue_submission"], "not_requested")
        self.assertEqual([args for _, args in self.calls()], [["--version"], ["queue", "--help"]])

    def test_gui_05_acceptance_is_single_target_and_wake_unverified(self):
        result = self.probe(*SEND)
        self.assertEqual(result["queue_submission"], "accepted")
        self.assertEqual(result["expected_reply"], "HJACK-HJTEST123")
        self.assertRegex(result["queue_receipt_fingerprint"], r"^[a-f0-9]{12}$")
        self.assertEqual(result["wake_status"], "unverified")
        self.assertEqual(result["receipt_status"], "unverified")
        self.assertEqual(result["completion_status"], "unverified")
        self.assertEqual([args for _, args in self.calls()], [
            ["--version"], ["queue", "--help"], ["queue", "--thread", THREAD, "--message", MESSAGE],
        ])

    def test_gui_05_uncertain_send_does_not_retry_or_disclose_output(self):
        for mode in ("nonzero", "ambiguous", "wrong_thread"):
            with self.subTest(mode=mode):
                self.env["PROBE_TEST_MODE"] = mode
                result = self.probe(*SEND, exit_code=1)
                self.assertEqual(result["queue_submission"], "unknown")
                self.assertEqual(result["wake_status"], "unverified")
                self.assertNotIn("synthetic private output", json.dumps(result))
        self.assertEqual([args for _, args in self.calls()], [
            ["--version"], ["queue", "--help"], ["queue", "--thread", THREAD, "--message", MESSAGE],
        ] * 3)

    def test_gui_05_timeout_is_unknown_and_not_retried(self):
        self.env["PROBE_TEST_MODE"] = "timeout"
        result = self.probe(*SEND, exit_code=1)
        self.assertEqual(result["error"], "queue_timeout")
        self.assertEqual(result["queue_submission"], "unknown")
        self.assertEqual(result["wake_status"], "unverified")
        self.assertEqual([args for _, args in self.calls()], [
            ["--version"], ["queue", "--help"], ["queue", "--thread", THREAD, "--message", MESSAGE],
        ])


if __name__ == "__main__":
    unittest.main()