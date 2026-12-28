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
        if (args.Length == 3 && args[0] == "send-message")
        {
            File.AppendAllText(journal, "wake " + args[1] + " " + args[2] + "\n", Encoding.ASCII);
            return mode == "helper_nonzero" ? 7 : 0;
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
            bool bind = mode == "helper_nonzero";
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
        for value in config.values():
            self.assertRegex(value, r"^<[^<>]+>$")
        for flag in ("-File", "-ConfigPath"):
            self.assertRegex(manifest["args"][manifest["args"].index(flag) + 1], r"^<[^<>]+>$")
        self.assertTrue((TOOLS / "antigravity-desktop.integration.md").is_file())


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
        self.config.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")

    def ps_file(self, script, *args):
        return [self.powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, *args]

    def invoke(self, mode):
        result = subprocess.run(
            self.ps_file(TOOLS / "antigravity-desktop-sidecar.ps1", "-ConfigPath", self.config),
            env={**self.env, "HJPOST_AGY_FIXTURE_MODE": mode}, cwd=self.config.parent,
            capture_output=True, encoding="utf-8", timeout=25, check=True,
        )
        return json.loads(result.stdout)["state"]

    def lines(self):
        return self.journal.read_text(encoding="ascii").splitlines() if self.journal.exists() else []

    def wakes(self):
        return [line for line in self.lines() if line.startswith("wake ")]

    def test_fixed_target_scope_and_persistent_unknown_result(self):
        for mode in ["wrong_host", "cli_ready", "wrong_native", "wrong_response", "invalid_notice"]:
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(mode), "protocol_error")
        self.assertEqual(self.invoke("empty"), "empty")
        self.assertEqual(self.wakes(), [])

        self.assertEqual(self.invoke("success"), "submitted_unverified")
        self.assertEqual(self.invoke("success"), "already_attempted")
        self.assertEqual(self.wakes(), [f"wake {self.native_id} HJPOST/1 MAIL {MAIL_REF}"])

        self.assertEqual(self.invoke("helper_nonzero"), "unknown")
        self.assertEqual(self.invoke("helper_nonzero"), "already_attempted")
        self.assertEqual(self.wakes(), [
            f"wake {self.native_id} HJPOST/1 MAIL {MAIL_REF}",
            f"wake {self.native_id} HJPOST/1 BIND {BIND_REF}",
        ])
        self.assertFalse(any("gui/record" in line for line in self.lines()))


if __name__ == "__main__":
    unittest.main()
