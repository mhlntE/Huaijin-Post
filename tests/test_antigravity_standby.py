import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
import uuid

import test_v5_antigravity as base

SCRIPT = base.TOOLS / "antigravity-desktop-sidecar.ps1"
STANDBY_FIXTURE = base.FIXTURE.replace(
    '            return mode == "helper_nonzero" || mode == "cli_helper_nonzero" ? 7 : 0;',
    '            if (mode == "helper_hang") System.Threading.Thread.Sleep(30000);\n'
    '            return mode == "helper_nonzero" || mode == "cli_helper_nonzero" ? 7 : 0;',
    1,
)


@unittest.skipUnless(os.name == "nt", "Antigravity App Sidecar launcher requires Windows")
class StandbyTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="hjpost-standby-")
        self.addCleanup(scratch.cleanup)
        self.fixture = base.AntigravitySidecar()
        self.addCleanup(self.fixture.doCleanups)
        with patch.object(base, "ROOT", Path(scratch.name)), patch.object(base, "FIXTURE", STANDBY_FIXTURE):
            self.fixture.setUp()
        self.fixture.env["ANTIGRAVITY_EXECUTABLE_DATA_DIR"] = str(self.fixture.config.parent)
        config = {key: self.fixture.settings[key] for key in ("post_exe", "post_home", "state_dir")}
        config["project_id"] = "test-native-project"
        self.fixture.config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.first, self.second = uuid.uuid4().hex, uuid.uuid4().hex

    def args(self, *args):
        return self.fixture.ps_file(SCRIPT, "-ConfigPath", self.fixture.config, *args)

    def invoke(self, *args):
        return self.fixture.invoke_json("success", *args)

    def start(self, mode="success", seconds=30):
        process = subprocess.Popen(
            self.args("-Standby", "-StandbySeconds", str(seconds)), cwd=self.fixture.config.parent,
            env={**self.fixture.env, "HJPOST_AGY_FIXTURE_MODE": mode},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
        )
        self.addCleanup(self.stop, process)
        readiness = Queue()
        Thread(target=lambda: readiness.put(process.stdout.readline()), daemon=True).start()
        try:
            line = readiness.get(timeout=10)
        except Empty:
            self.fail("standby timed out before publishing readiness")
        self.assertTrue(line, "standby failed to publish readiness")
        self.assertEqual(json.loads(line), {"state": "standby_ready"})
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=8)

    def test_only_approved_references_and_one_listener(self):
        self.start()
        self.assertEqual(self.fixture.lines(), [])
        self.assertEqual(self.invoke("-Standby"), {"state": "already_running"})
        self.assertEqual(self.invoke("-RequestRef", "arbitrary payload"), {"state": "configuration_invalid"})
        self.assertEqual(self.fixture.lines(), [])
        for reference in (self.first, self.second):
            self.assertEqual(self.invoke("-RequestRef", reference), {"state": "submitted_unverified"})
        calls = self.fixture.lines()
        self.assertEqual(self.invoke("-RequestRef", self.first), {"state": "already_attempted"})
        self.assertEqual(self.fixture.lines(), calls)
        self.assertEqual(len(self.fixture.wakes()), 2)
        self.assertEqual(sum(line.endswith(self.first) for line in calls), 2)
        self.assertEqual(sum(line.endswith(self.second) for line in calls), 2)

    def test_unknown_and_restart_never_resend_the_reference(self):
        process = self.start("cli_helper_nonzero")
        self.assertEqual(self.invoke("-RequestRef", self.first), {"state": "unknown"})
        stdout, stderr = process.communicate(timeout=12)
        self.assertEqual(json.loads(stdout), {"state": "closed_unknown"}, stderr)
        self.assertEqual(self.invoke("-RequestRef", self.second), {"state": "unavailable"})
        evidence = self.invoke("-MailRef", self.first, "-InspectAttempt")
        self.assertEqual((evidence["state"], evidence["evidence"]), ("unknown", "local_adapter_only"))
        calls = self.fixture.lines()
        self.start()
        self.assertEqual(self.invoke("-RequestRef", self.first), {"state": "already_attempted"})
        self.assertEqual(self.fixture.lines(), calls)
        self.assertEqual(self.invoke("-RequestRef", self.second), {"state": "submitted_unverified"})

    def test_abandoned_reply_is_not_replayed(self):
        process = self.start()
        modified = self.fixture.config.parent / "unacknowledging-client.ps1"
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("$pipe.WriteByte(65)", source)
        modified.write_text(source.replace("$pipe.WriteByte(65)", "return @{ state = $response.state }", 1),
                            encoding="utf-8")
        result = subprocess.run(
            self.fixture.ps_file(modified, "-ConfigPath", self.fixture.config, "-RequestRef", self.first),
            cwd=self.fixture.config.parent, env=self.fixture.env,
            capture_output=True, encoding="utf-8", timeout=15, check=True,
        )
        self.assertEqual(json.loads(result.stdout), {"state": "submitted_unverified"})
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(json.loads(stdout), {"state": "closed_unknown"}, stderr)
        self.assertEqual(self.invoke("-RequestRef", self.second), {"state": "unavailable"})
        self.start()
        self.assertEqual(self.invoke("-RequestRef", self.first), {"state": "already_attempted"})
        self.assertEqual(len(self.fixture.wakes()), 1)

    def test_idle_deadline_without_post_or_host_activity(self):
        process = self.start(seconds=2)
        stdout, stderr = process.communicate(timeout=7)
        self.assertEqual(json.loads(stdout), {"state": "expired"}, stderr)
        self.assertEqual(self.fixture.lines(), [])

    def test_helper_timeout_is_unknown_and_durable(self):
        process = self.start("helper_hang")
        self.assertEqual(self.invoke("-RequestRef", self.first), {"state": "unknown"})
        stdout, stderr = process.communicate(timeout=7)
        self.assertEqual(json.loads(stdout), {"state": "closed_unknown"}, stderr)
        self.assertEqual(self.invoke("-MailRef", self.first, "-InspectAttempt")["state"], "unknown")
        self.assertEqual(len(self.fixture.wakes()), 1)

    def test_pipe_rejects_excess_request_bytes(self):
        self.start()
        modified = self.fixture.config.parent / "oversized-request-client.ps1"
        source = SCRIPT.read_text(encoding="utf-8")
        known_packet = "[Text.Encoding]::ASCII.GetBytes($Ref)"
        self.assertIn(known_packet, source)
        modified.write_text(source.replace(known_packet,
                                           "[Text.Encoding]::ASCII.GetBytes($Ref + 'extra')", 1),
                            encoding="utf-8")
        result = subprocess.run(
            self.fixture.ps_file(modified, "-ConfigPath", self.fixture.config, "-RequestRef", self.first),
            cwd=self.fixture.config.parent, env=self.fixture.env,
            capture_output=True, encoding="utf-8", timeout=15, check=True,
        )
        self.assertIn(json.loads(result.stdout), ({"state": "configuration_invalid"}, {"state": "unknown"}))
        self.assertEqual(self.fixture.lines(), [])

    def test_other_project_client_cannot_connect(self):
        self.start()
        config = json.loads(self.fixture.config.read_text(encoding="utf-8"))
        config["project_id"] = "unrelated-project"
        self.fixture.config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.invoke("-RequestRef", self.first), {"state": "unavailable"})
        self.assertEqual(self.fixture.lines(), [])

    def test_wrong_project_cannot_send(self):
        self.start("wrong_project")
        self.assertEqual(self.invoke("-RequestRef", self.first), {"state": "route_unverified"})
        self.assertEqual(self.fixture.wakes(), [])


if __name__ == "__main__":
    unittest.main()
