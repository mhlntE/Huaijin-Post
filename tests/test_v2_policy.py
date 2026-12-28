"""SVC-01/PATH-01/PATH-03 regression for the shipped Lua policy entrypoint."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
EXE = Path(os.environ.get("HJPOST_TEST_EXE") or (
    PROJECT / ".local" / "build" / ("hjpost.exe" if os.name == "nt" else "hjpost")
)).resolve()
WORK_DIR = PROJECT / ".local" / "v2" / "policy" / "cases"


class PolicyTests(unittest.TestCase):
    def setUp(self):
        if not EXE.is_file():
            self.skipTest(f"V2 binary missing: {EXE}")
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        sandbox = tempfile.TemporaryDirectory(prefix="策略 检查 ", dir=WORK_DIR)
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.install = self.root / "迁移 安装"
        self.install.mkdir()
        self.cwd = self.root / "另一个 工作目录"
        (self.cwd / "lua").mkdir(parents=True)
        (self.cwd / "lua" / "policy.lua").write_text(
            "return function() return 'hold' end\n", encoding="utf-8"
        )
        self.exe = self.install / EXE.name
        shutil.copy2(EXE, self.exe)
        self.policy = self.install / "lua" / "policy.lua"
        self.policy.parent.mkdir()
        self.child_env = os.environ.copy()
        self.child_env.pop("CODEX_THREAD_ID", None)
        self.child_env.update(HJPOST_HOME=str(self.root / "测试 数据"),
                              TMP=str(self.root), TEMP=str(self.root), TMPDIR=str(self.root))
        if EXE.stem.lower() != "policy_harness":
            self.init_database()

    def init_database(self):
        shutil.copytree(EXE.parent / "lua", self.policy.parent, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("policy.lua"))
        if os.name == "nt":
            host = self.root / "synthetic-codex.cmd"
            host.write_bytes(b"@echo off\r\nexit /b 1\r\n")
        else:
            host = self.root / "synthetic-codex"
            host.write_bytes(b"#!/bin/sh\nexit 1\n")
            host.chmod(0o700)
        self.child_env["HJPOST_CODEX"] = str(host)
        result = self.run_post("init", str(self.cwd), "Synthetic", "isolated", str(host))
        self.assertIs(result.get("ok"), True, result)

    def set_policy(self, text):
        self.policy.write_text(text, encoding="utf-8")

    def run_policy(self, kind="mail", age="0", attempts="0"):
        return self.run_post("policy-test", kind, age, attempts)

    def run_post(self, *args):
        process = subprocess.run(
            [str(self.exe), *args],
            cwd=self.cwd,
            env=self.child_env,
            capture_output=True,
            encoding="utf-8",
            timeout=3,
            check=False,
        )
        try:
            result = json.loads(process.stdout)
        except ValueError as error:
            self.fail(f"Expected one JSON result, got exit {process.returncode}: {error}")
        self.assertIs(result.get("ok"), process.returncode == 0, result)
        self.assertNotIn("PRIVATE_POLICY_MARKER", process.stdout + process.stderr)
        return result

    def assert_decision(self, expected, *args):
        self.assertEqual(self.run_policy(*args), {"ok": True, "decision": expected})

    def assert_policy_error(self, expected, *args):
        self.assertEqual(self.run_policy(*args), {"ok": False, "error": expected})

    def test_packaged_default_from_other_working_directory(self):
        shutil.copy2(EXE.parent / "lua" / "policy.lua", self.policy)
        self.assert_decision("notify", "mail", "0", "0")
        self.assert_decision("notify", "binding", "9223372036854775807", "1")

    def test_policy_uses_only_supplied_scalars_and_pure_functions(self):
        self.set_policy("""
-- 合成策略
return function(kind, age_ms, attempts, ...)
  assert(select("#", ...) == 0)
  assert(type(kind) == "string" and math.type(age_ms) == "integer")
  assert(math.type(attempts) == "integer")
  if kind == "binding" and math.max(age_ms, 0) < 60000 and attempts == 1 then
    return "hold"
  end
  return "notify"
end
""")
        self.assert_decision("hold", "binding", "59999", "1")
        self.assert_decision("notify", "binding", "60000", "1")
        self.assert_decision("notify", "mail", "59999", "1")

    def test_host_and_unbounded_libraries_are_absent(self):
        self.set_policy("""
return function()
  assert(hj == nil and io == nil and os == nil and debug == nil)
  assert(package == nil and require == nil and load == nil)
  assert(loadfile == nil and dofile == nil and print == nil)
  assert(coroutine == nil and pcall == nil and xpcall == nil)
  assert(collectgarbage == nil and math.random == nil and math.randomseed == nil)
  assert(setmetatable == nil and getmetatable == nil)
  return "hold"
end
""")
        self.assert_decision("hold")

    def test_file_access_fails_closed(self):
        self.set_policy("""
return function()
  return io.open("PRIVATE_POLICY_MARKER") and "notify"
end
""")
        self.assert_policy_error("policy_runtime_error")

    def test_missing_policy_does_not_load_cwd_copy(self):
        self.assert_policy_error("policy_unavailable")

    def test_syntax_failure_is_sanitized(self):
        self.set_policy("return function( PRIVATE_POLICY_MARKER\n")
        self.assert_policy_error("policy_load_failed")

    def test_runtime_failure_is_sanitized(self):
        self.set_policy("return function() error('PRIVATE_POLICY_MARKER') end\n")
        self.assert_policy_error("policy_runtime_error")

    def test_chunk_must_return_function(self):
        self.set_policy("return 'notify'\n")
        self.assert_policy_error("policy_invalid_result")

    def test_only_exact_decisions_are_accepted(self):
        for expression in ("nil", "true", "1", "{}", "'HOLD'", "'notify\\0junk'"):
            with self.subTest(expression=expression):
                self.set_policy(f"return function() return {expression} end\n")
                self.assert_policy_error("policy_invalid_result")

    def test_oversized_source_is_rejected(self):
        self.set_policy("-- " + "a" * 65536 + "\nreturn function() return 'notify' end\n")
        self.assert_policy_error("policy_load_failed")

    def test_infinite_chunk_times_out(self):
        self.set_policy("while true do end\nreturn function() return 'notify' end\n")
        self.assert_policy_error("policy_timeout")

    def test_infinite_function_times_out(self):
        self.set_policy("return function() while true do end end\n")
        self.assert_policy_error("policy_timeout")

    def test_memory_quota(self):
        self.set_policy("""
return function()
  local payload = "1234567890abcdef"
  for _ = 1, 20 do payload = payload .. payload end
  return #payload > 1 and "notify" or "hold"
end
""")
        self.assert_policy_error("policy_memory_limit")

    def test_invalid_arguments(self):
        self.set_policy("return function() return 'notify' end\n")
        for args in (("other", "0", "0"), ("mail", "-1", "0"), ("mail", "0", "-1")):
            with self.subTest(args=args):
                self.assert_policy_error("policy_invalid_arguments", *args)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    options, unittest_args = parser.parse_known_args()
    EXE = options.exe.resolve(strict=True)
    WORK_DIR = options.work_dir.resolve()
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    unittest.main(argv=[sys.argv[0], *unittest_args], verbosity=2)
