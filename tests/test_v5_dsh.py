"""Offline DSH adapter checks using Node's built-in runner and a synthetic native event stream."""

import os
from pathlib import Path
import re
import subprocess
import unittest

from v2_fixture import ROOT, V2Case


class DshAdapterTests(V2Case):
    fixture_dir = "dsh-desktop"
    fixture_epoch = "v5"

    def test_offline_adapter(self):
        configured = os.environ.get("HJPOST_TEST_NODE")
        if not configured or not Path(configured).is_absolute() or not Path(configured).is_file():
            self.skipTest("set HJPOST_TEST_NODE to a compatible absolute Node executable")
        node = Path(configured)
        env = self.child_env(overrides={
            "HJPOST_DSH_TEST_EXE": str(self.exe),
            "HJPOST_DSH_TEST_HOME": str(self.home),
        })
        version = subprocess.run([node, "--version"], cwd=self.base, env=env,
                                 capture_output=True, encoding="utf-8", timeout=5, check=True).stdout
        match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)\s*", version)
        if not match:
            self.skipTest("unrecognized Node version")
        release = tuple(map(int, match.groups()))
        if not ((24, 22, 3) <= release < (25, 0, 0) or release >= (26, 13, 1)):
            self.skipTest("Node version outside the DSH runtime requirements")

        self.run_post("init", self.workspace, "Project", "isolated", "--local-only")
        result = subprocess.run([node, "--test", ROOT / "tools" / "dsh" / "adapter.test.mjs"],
                                cwd=self.base, env=env, capture_output=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"(?:ℹ |# )pass 4")
        self.assertRegex(result.stdout, r"(?:ℹ |# )skipped 0")
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
