"""Local POSIX checks for the explicit Cage guest launch boundary."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "tools" / "cage" / "guest-launcher.sh"
WORK = ROOT / ".local" / "v5" / "cage-launcher-tests"


@unittest.skipUnless(os.name == "posix", "requires a POSIX guest shell")
class GuestLauncherTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        area = tempfile.TemporaryDirectory(dir=WORK, prefix="fixture-")
        self.addCleanup(area.cleanup)
        self.base = Path(area.name)
        self.project = self.base / "隔离测试 空格"
        self.project.mkdir()
        self.binary = self.project / "hjpost-cage-guest"
        self.binary.write_text('#!/bin/sh\nprintf "%s\\n" "$1"\ncat\n', encoding="utf-8")
        self.binary.chmod(0o755)

    def channel(self, name):
        channel = self.project / name
        channel.mkdir()
        (channel / "hjpost-cage-v1.host").touch()
        return channel

    def invoke(self, *args):
        return subprocess.run(
            ["/bin/sh", LAUNCHER, *args], input="synthetic stdio\n",
            capture_output=True, encoding="utf-8", timeout=5,
        )

    def test_explicit_slot_alone_receives_stdio(self):
        self.channel("seat-second")
        selected = self.channel("seat-first")
        result = self.invoke(self.project, "seat-first")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{selected}\nsynthetic stdio\n")

    def test_no_unspecified_missing_or_implicit_fallback(self):
        self.channel("ready")
        other = self.project / "unready"
        other.mkdir()
        for args in ((), (self.project,), (self.project, "unready"),
                     (self.project, "missing"), (self.project, "../ready")):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_explicit_closed_or_consumed_transport_is_refused(self):
        for marker in ("hjpost-cage-v1.guest", "hjpost-cage-v1.host-closed",
                       "hjpost-cage-v1.guest-closed"):
            with self.subTest(marker=marker):
                slot = self.channel(marker.split(".")[-1])
                (slot / marker).touch()
                result = self.invoke(self.project, slot.name)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_linked_project_channel_or_guest_is_denied(self):
        target = self.channel("actual")
        (self.project / "linked").symlink_to(target)
        project_alias = self.base / "alias"
        project_alias.symlink_to(self.project)
        for project, label in ((self.project, "linked"), (project_alias, "actual")):
            self.assertNotEqual(self.invoke(project, label).returncode, 0)
        replacement = self.project / "elsewhere"
        self.binary.rename(replacement)
        self.binary.symlink_to(replacement)
        self.assertNotEqual(self.invoke(self.project, "actual").returncode, 0)

    def test_marker_must_be_empty_regular_file(self):
        target = self.channel("claimed")
        marker = target / "hjpost-cage-v1.host"
        marker.write_text("unexpected contents", encoding="ascii")
        self.assertNotEqual(self.invoke(self.project, "claimed").returncode, 0)
        marker.unlink()
        marker.symlink_to(self.binary)
        self.assertNotEqual(self.invoke(self.project, "claimed").returncode, 0)


if __name__ == "__main__":
    unittest.main()
