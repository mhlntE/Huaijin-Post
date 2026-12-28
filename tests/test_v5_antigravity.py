import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools" / "antigravity"
MAIL_REF = "a" * 32
BIND_REF = "b" * 32

# The same fixture binary implements both ends when launched under separate names.
# It opens only the synthetic journal passed in its segregated environment.
FIXTURE = r"""
using System;
using System.IO;
using System.Text;

public static class AntigravityFixture
{
    public static int Main(string[] args)
    {
        string mode = Environment.GetEnvironmentVariable("HJPOST_AGY_FIXTURE_MODE");
        string journal = Environment.GetEnvironmentVariable("HJPOST_AGY_FIXTURE_JOURNAL");
        string target = Environment.GetEnvironmentVariable("HJPOST_AGY_FIXTURE_TARGET");
        string second = Environment.GetEnvironmentVariable("HJPOST_AGY_SECOND_NATIVE");
        if (args.Length == 2 && args[0] == "get-conversation-metadata")
        {
            if (args[1] != target && args[1] != second) return 8;
            File.AppendAllText(journal, "metadata " + args[1] + "\n", Encoding.ASCII);
            string project = mode == "wrong_project" && args[1] == second ? "different-project" : "test-native-project";
            Console.WriteLine("{\"response\":{\"conversationMetadata\":{\"metadata\":{\"projectId\":\"" +
                project + "\"}}}}");
            return 0;
        }
        if (args.Length == 7 && args[2] == "--operator" && args[3] == "cli-notice" &&
            args[4] == "antigravity-desktop" && args[5] == "test-native-project")
        {
            string marker = "resolve " + mode + " " + args[6];
            bool repeat = File.Exists(journal) && Array.IndexOf(File.ReadAllLines(journal), marker) >= 0;
            File.AppendAllText(journal, marker + "\n", Encoding.ASCII);
            string reference = mode == "other_mail" ? new String('c', 32) : args[6];
            string nativeId = (mode == "replaced_seat" && repeat) ? target : second;
            if (mode == "stale_generation" || mode == "queue_unknown") return 11;
            string noticeKind = mode == "bad_verb" ? "POSTCARD" : "MAIL";
            string delivery = mode == "bad_ref" ? "untrusted" : new String('d',32);
            Console.WriteLine("{\"ok\":true,\"ref\":\"" + reference + "\",\"kind\":\"" + noticeKind +
                "\",\"notice_ref\":\"" + delivery + "\",\"platform\":\"antigravity-desktop\"," +
                "\"scope\":\"test-native-project\",\"native_id\":\"" + nativeId + "\",\"generation\":2,\"seat_generation\":1}");
            return 0;
        }
        if (args.Length == 3 && args[0] == "send-message")
        {
            File.AppendAllText(journal, "wake " + args[1] + " " + args[2] + "\n", Encoding.ASCII);
            return mode == "helper_nonzero" || mode == "cli_helper_nonzero" ? 7 : 0;
        }
        if (args.Length != 8 || args[0] != "--home" || args[2] != "--operator" ||
            args[3] != "gui" || args[4] != "antigravity-desktop" ||
            args[5] != "Synthetic Antigravity Workspace" || args[6] != "test-scope" ||
            args[7] != target)
            return 9;
        string platform = mode == "wrong_host" ? "unrelated-host" : "antigravity-desktop";
        string kind = mode == "cli_ready" ? "cli" : "gui";
        Console.WriteLine(
            "{\"method\":\"gui/ready\",\"params\":{\"platform\":\"" + platform +
            "\",\"kind\":\"" + kind + "\",\"proof_source\":\"native_gui\",\"native_id\":\"" +
            (mode == "wrong_native" ? Guid.NewGuid().ToString() : target) +
            "\",\"thread_id\":\"synthetic-post-thread\"}}");
        string input = Console.ReadLine();
        if (input == null) return 0;
        File.AppendAllText(journal, input + "\n", Encoding.ASCII);
        if (!input.Contains("\"method\":\"gui/invoke\"") || !input.Contains("\"operation\":\"next\"") ||
            !input.Contains(target))
            return 10;
        if (mode == "empty")
        {
            Console.WriteLine("{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"state\":\"empty\"}}");
        }
        else
        {
            bool bind = mode == "helper_nonzero" || mode == "wrong_offer";
            string reference = new String(bind ? 'b' : 'a', 32);
            string notice = mode == "invalid_notice" ? "caller-controlled text " + reference :
                "HJPOST/1 " + (bind ? "BIND " : "MAIL ") + reference;
            string id = mode == "wrong_response" ? "2" : "1";
            Console.WriteLine("{\"jsonrpc\":\"2.0\",\"id\":" + id +
                ",\"result\":{\"state\":\"available\",\"ref\":\"" + reference +
                "\",\"notice\":\"" + notice + "\"}}");
        }
        while ((input = Console.ReadLine()) != null)
            File.AppendAllText(journal, input + "\n", Encoding.ASCII);
        return 0;
    }
}
"""


class AntigravityPublicFiles(unittest.TestCase):
    def test_one_shot_template_and_placeholder_config(self):
        manifest = json.loads((TOOLS / "antigravity-desktop.sidecar.example.json").read_text(encoding="utf-8"))
        config = json.loads((TOOLS / "antigravity-desktop.config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["restart_policy"], "never")
        self.assertNotIn("builtin", manifest)
        self.assertIn("-NoProfile", manifest["args"])
        self.assertEqual(config["native_id"], "<目标会话ID>")
        self.assertRegex(config["notice_ref"], r"^<[^<>]+>$")
        for value in config.values():
            self.assertRegex(value, r"^<[^<>]+>$")
        for flag in ("-File", "-ConfigPath"):
            self.assertRegex(manifest["args"][manifest["args"].index(flag) + 1], r"^<[^<>]+>$")
        self.assertTrue((TOOLS / "antigravity-desktop.integration.md").is_file())
        cli = json.loads((TOOLS / "antigravity-cli.config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(cli), {"post_exe", "post_home", "state_dir", "project_id"})
        for value in cli.values():
            self.assertRegex(value, r"^<[^<>]+>$")


@unittest.skipUnless(os.name == "nt", "Antigravity App Sidecar launcher requires Windows")
class AntigravitySidecar(unittest.TestCase):
    def setUp(self):
        isolated = ROOT / ".local" / "v5" / "antigravity-desktop" / "tmp"
        isolated.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="public-test-", dir=isolated)
        self.addCleanup(temporary.cleanup)
        lab = Path(temporary.name)
        fake_bin = lab / "fixture binaries"
        home = lab / "合成 邮局"
        for directory in [fake_bin, home, lab / "profile", lab / "state"]:
            directory.mkdir()
        self.powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        system32 = self.powershell.parents[2]
        self.native_id = str(uuid.uuid4())
        self.second_native = str(uuid.uuid4())
        self.journal = lab / "fixture-journal.txt"
        self.env = {
            "SystemRoot": os.environ["SystemRoot"],
            "WINDIR": os.environ["SystemRoot"],
            "SystemDrive": Path(os.environ["SystemRoot"]).drive,
            "ComSpec": str(system32 / "cmd.exe"),
            "PATH": os.pathsep.join(map(str, [fake_bin, system32])),
            "PATHEXT": ".EXE",
            "TMP": str(lab),
            "TEMP": str(lab),
            "HOME": str(lab / "profile"),
            "USERPROFILE": str(lab / "profile"),
            "APPDATA": str(lab / "profile"),
            "LOCALAPPDATA": str(lab / "profile"),
            "HJPOST_AGY_FIXTURE_JOURNAL": str(self.journal),
            "HJPOST_AGY_FIXTURE_TARGET": self.native_id,
            "HJPOST_AGY_SECOND_NATIVE": self.second_native,
            "HJPOST_AGY_FIXTURE_EXECUTABLE": str(fake_bin / "hjpost-fixture.exe"),
        }
        (lab / "fixture.cs").write_text(FIXTURE, encoding="ascii")
        framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET"
        compiler = next(
            path for arch in ("Framework64", "Framework")
            if (path := framework / arch / "v4.0.30319" / "csc.exe").is_file()
        )
        # Relative compiler paths avoid the legacy CodeDOM output-path conversion on Windows.
        compiled = subprocess.run(
            [compiler, "/nologo", "/target:exe", "/out:fixture.exe", "fixture.cs"],
            cwd=lab, env=self.env, capture_output=True, timeout=30,
        )
        diagnostics = compiled.stdout + compiled.stderr
        self.assertEqual(compiled.returncode, 0, diagnostics.decode("utf-8", errors="replace"))
        shutil.copyfile(lab / "fixture.exe", fake_bin / "hjpost-fixture.exe")
        shutil.copyfile(lab / "fixture.exe", fake_bin / "agentapi.exe")

        self.config = lab / "fixture-config.json"
        settings = {
            "post_exe": self.env["HJPOST_AGY_FIXTURE_EXECUTABLE"], "post_home": str(home),
            "project": "Synthetic Antigravity Workspace", "scope": "test-scope",
            "state_dir": str(lab / "state"),
        }
        settings["native_id"] = self.native_id
        self.settings = settings
        self.configure(MAIL_REF)

    def configure(self, ref=None):
        settings = dict(self.settings)
        if ref is not None:
            settings["notice_ref"] = ref
        self.config.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")

    def ps_file(self, script, *args):
        return [self.powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, *args]

    def invoke_json(self, mode, *arguments):
        result = subprocess.run(
            self.ps_file(TOOLS / "antigravity-desktop-sidecar.ps1", "-ConfigPath", self.config, *arguments),
            env={**self.env, "HJPOST_AGY_FIXTURE_MODE": mode}, cwd=self.config.parent,
            capture_output=True, encoding="utf-8", timeout=25, check=True,
        )
        return json.loads(result.stdout)

    def invoke(self, mode):
        return self.invoke_json(mode)["state"]

    def lines(self):
        return self.journal.read_text(encoding="ascii").splitlines() if self.journal.exists() else []

    def wakes(self):
        return [line for line in self.lines() if line.startswith("wake ")]

    def test_fixed_target_scope_and_persistent_unknown_result(self):
        self.configure()
        self.assertEqual(self.invoke("success"), "configuration_invalid")
        self.assertEqual(self.lines(), [])
        self.configure(MAIL_REF)
        initial = self.invoke_json("success", "-InspectAttempt")
        self.assertEqual(initial["state"], "no_local_attempt")
        self.assertEqual(self.lines(), [])

        for mode in ["wrong_host", "cli_ready", "wrong_native", "wrong_response", "invalid_notice", "wrong_offer"]:
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(mode), "protocol_error")
        self.assertEqual(self.invoke("empty"), "empty")
        self.assertEqual(self.wakes(), [])

        self.assertEqual(self.invoke("success"), "submitted_unverified")
        after_submit = self.lines()
        self.assertEqual(self.invoke("success"), "already_attempted")
        self.assertEqual(self.lines(), after_submit)
        submitted = self.invoke_json("success", "-InspectAttempt")
        self.assertEqual(submitted["state"], "submitted_unverified")
        self.assertEqual(submitted["evidence"], "local_adapter_only")
        approved_target = self.settings["native_id"]
        self.settings["native_id"] = str(uuid.uuid4())
        self.configure(MAIL_REF)
        self.assertEqual(self.invoke_json("success", "-InspectAttempt")["state"], "unknown")
        self.settings["native_id"] = approved_target
        self.configure(MAIL_REF)
        (self.config.parent / "state" / f"{MAIL_REF}.result.json").unlink()
        self.assertEqual(self.invoke_json("success", "-InspectAttempt")["state"], "unknown")
        self.assertEqual(self.invoke("success"), "already_attempted")
        self.assertEqual(self.lines(), after_submit)
        self.assertEqual(self.wakes(), [f"wake {self.native_id} HJPOST/1 MAIL {MAIL_REF}"])

        for line in self.lines():
            if line.startswith("{"):
                self.assertEqual(json.loads(line)["params"]["args"], {"ref": MAIL_REF})
        self.configure(BIND_REF)
        self.assertEqual(self.invoke("helper_nonzero"), "unknown")
        after_unknown = self.lines()
        self.assertEqual(self.invoke("helper_nonzero"), "already_attempted")
        unknown = self.invoke_json("success", "-InspectAttempt")
        self.assertEqual(unknown["state"], "unknown")
        self.assertEqual(unknown["evidence"], "local_adapter_only")
        self.assertEqual(self.lines(), after_unknown)
        for line in self.lines()[len(after_submit):]:
            if line.startswith("{"):
                self.assertEqual(json.loads(line)["params"]["args"], {"ref": BIND_REF})
        self.assertEqual(self.wakes(), [
            f"wake {self.native_id} HJPOST/1 MAIL {MAIL_REF}",
            f"wake {self.native_id} HJPOST/1 BIND {BIND_REF}",
        ])
        self.assertFalse(any("gui/record" in line for line in self.lines()))

    def test_cli_conversation_resolved_from_post_office_without_seat_list(self):
        settings = {key: self.settings[key] for key in ("post_exe", "post_home", "state_dir")}
        settings.update(project_id="test-native-project")

        def run(mode, reference=MAIL_REF, *options):
            return self.invoke_json(mode, "-MailRef", reference, *options)

        self.config.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(run("success", "invalid")["state"], "configuration_invalid")
        self.assertEqual(self.lines(), [])
        for mode in ["wrong_project", "replaced_seat", "stale_generation", "queue_unknown", "other_mail",
                     "bad_verb", "bad_ref"]:
            with self.subTest(mode=mode):
                self.assertNotEqual(run(mode)["state"], "submitted_unverified")
        self.assertEqual(self.wakes(), [])

        self.assertEqual(run("success")["state"], "submitted_unverified")
        submitted = self.lines()
        self.assertEqual(run("success")["state"], "already_attempted")
        local = run("success", MAIL_REF, "-InspectAttempt")
        self.assertEqual((local["state"], local["evidence"]), ("submitted_unverified", "local_adapter_only"))
        self.assertEqual(self.lines(), submitted)
        self.assertEqual(self.wakes(), [f"wake {self.second_native} HJPOST/1 MAIL {'d' * 32}"])

        self.assertEqual(run("cli_helper_nonzero", BIND_REF)["state"], "unknown")
        uncertain = self.lines()
        self.assertEqual(run("success", BIND_REF)["state"], "already_attempted")
        self.assertEqual(run("success", BIND_REF, "-InspectAttempt")["state"], "unknown")
        self.assertEqual(self.lines(), uncertain)
        self.assertFalse(any("gui/record" in line for line in self.lines()))


if __name__ == "__main__":
    unittest.main()
