"""Synthetic V5 bridge tests against the installed hjpost runtime and SQLite."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import sqlite3
import subprocess

import test_v4_bridge as legacy
from v2_fixture import V2Case


HARNESS = legacy.HARNESS.replace('    elseif cmd == "attach" then', '''    elseif cmd == "attach_gui" then
        if not B.attach_gui then error("gui_bridge_unsupported", 0) end
        return B.attach_gui(args[2], args[3], args[4], args[5], args[6])
    elseif cmd == "record_gui" then
        if not B.record_gui then error("gui_bridge_unsupported", 0) end
        return {recorded = B.record_gui(config(args), args[3], args[4] ~= "-" and args[4] or nil,
            args[5], args[6], args[7])}
    elseif cmd == "attach" then''').replace(
    'return {notice = B.next(config(args))}', 'return {notice = B.next(config(args), false, args[3])}')


class AgentCliTests(V2Case):
    """Separate hjpost processes. This is not evidence of a native GUI wake."""
    fixture_epoch = "g6"
    fixture_dir = "cli-main/agents"

    def setUp(self):
        super().setUp()
        self.admin("init", self.workspace, "Project", "local", "--local-only")
        self.handles = {}
        self.anonymous = False
        if os.name == "posix":
            probe = self.base / "permission-probe"
            probe.touch(mode=0o600)
            self.anonymous = bool(probe.stat().st_mode & 0o077)
            if self.anonymous:
                self.assertTrue(hasattr(os, "memfd_create"), "a private filesystem or anonymous fd is required")

    def run_post(self, *args, **options):
        env = options.get("env") or {}
        target = str(args[-1]) if args[:2] == ("--operator", "pair-cli") else env.get("HJPOST_SEAT_FILE", "")
        if target.startswith("fd:") and int(target[3:]) > 2:
            options["pass_fds"] = (int(target[3:]),)
        return super().run_post(*args, **options)

    def descriptor(self, label):
        if label not in self.handles:
            fd = os.memfd_create("hjpost-seat")
            self.addCleanup(os.close, fd)
            os.fchmod(fd, 0o600)
            self.handles[label] = fd
        return "fd:" + str(self.handles[label])

    def admin(self, *args, **options):
        return self.run_post("--operator", *args, **options)

    def pair(self, name, *, platform="workbuddy", label=None, **options):
        file = (self.descriptor(label or name) if self.anonymous
                else self.base / ("角色 " + (label or name) + ".seat"))
        seat = self.admin("pair-cli", platform, "Project Same", "space", name, file, **options)
        if seat["ok"]:
            self.assertEqual(seat["kind"], "agent_cli")
            self.assertNotIn("epoch", seat)
            self.assertNotIn(str(file), json.dumps(seat, ensure_ascii=False))
            if self.anonymous:
                self.assertGreater(os.fstat(self.handles[label or name]).st_size, 0)
            else:
                self.assertTrue(file.is_file())
                if os.name == "posix":
                    self.assertEqual(file.stat().st_mode & 0o077, 0)
        return seat, {"HJPOST_SEAT_FILE": str(file)}

    def activate(self, name, platform="workbuddy"):
        seat, env = self.pair(name, platform=platform)
        self.admin("discover")
        binding = self.admin("appoint", name, "agent-" + name, seat["thread_id"], 0)
        self.admin("tick")
        self.run_post("confirm", binding["ref"], env=env, ok=False)
        notice = self.run_post("next", env=env)
        self.assertEqual(notice["notice"], "HJPOST/1 BIND " + binding["ref"])
        done = self.run_post("confirm", binding["ref"], env=env)
        self.assertNotIn("final", done)
        self.assertEqual(done["evidence"], "cli_action")
        self.admin("tick")
        self.assertEqual(self.run_post("whoami", env=env)["role"], name)
        return seat, env

    def test_unrepresentable_permissions_and_private_descriptors(self):
        if self.anonymous:
            target = self.base / "unsupported.seat"
            bad = self.admin("pair-cli", "workbuddy", "Project Same", "space", "once", target, ok=False)
            self.assertEqual(bad["error"], "cli_seat_permissions")
            self.assertTrue(not target.exists() or target.stat().st_size == 0)
            self.assertEqual(self.admin("discover")["count"], 0)
        self.admin("pair-cli", "workbuddy", "Project Same", "space", "test", "fd:1", ok=False)
        if hasattr(os, "memfd_create"):
            self.anonymous = True
            seat, env = self.activate("once")
            self.assertEqual(self.run_post("whoami", env=env)["thread_id"], seat["thread_id"])
            os.fchmod(self.handles["once"], 0o644)
            self.run_post("whoami", env=env, ok=False)

    def test_local_only_cli_missing_file_must_fail_closed(self):
        failure = self.run_post("send", "target", "k1", "test", ok=False,
                                env={"HJPOST_SEAT_FILE": str(self.base / "missing.seat")})
        self.assertEqual(failure["error"], "cli_seat_unavailable")

    def test_same_title_two_cli_conversations_round_trip(self):
        left, a = self.activate("leader")
        right, b = self.activate("worker")
        self.assertNotEqual(left["thread_id"], right["thread_id"])
        for sender, receiver, target, origin in [(a, b, "worker", "leader"), (b, a, "leader", "worker")]:
            args = ("send", target, "same-key", "合成信件 " + origin)
            sent = self.run_post(*args, env=sender)
            self.assertEqual(sent["evidence"], "cli_action")
            self.assertNotIn("final", sent)
            self.assertEqual(self.run_post(*args, env=sender)["ref"], sent["ref"])
            self.run_post(*args[:3], "different", env=sender, ok=False)
            self.admin("tick")
            self.assertEqual(self.run_post("next", env=sender)["state"], "empty")
            self.assertEqual(self.run_post("next", "0" * 32, env=receiver)["state"], "empty")
            notice = self.run_post("next", env=receiver)
            self.assertEqual(notice["notice"], "HJPOST/1 MAIL " + notice["ref"])
            self.assertNotEqual(notice["ref"], sent["ref"])
            self.run_post("receive", notice["ref"], env=sender, ok=False)
            opened = self.run_post("receive", notice["ref"], env=receiver)
            self.assertTrue(opened["untrusted"])
            self.assertEqual((opened["body"], opened["from_role"]), (args[-1], origin))
            self.run_post("ack", notice["ref"], "0" * 32, env=receiver, ok=False)
            ack = self.run_post("ack", notice["ref"], opened["receipt_code"], env=receiver)
            self.assertEqual(ack["evidence"], "cli_action")
            self.assertNotIn("final", ack)
            self.admin("tick")
            result = self.run_post("status", sent["ref"], env=sender)
            self.assertEqual((result["state"], result["wake_source"], result["receipt_source"]),
                             ("acknowledged", "cli_queue", "cli_action"))
            self.assertEqual(self.run_post("next", env=receiver)["state"], "empty")
        self.assertFalse(self.calls())

    def test_rotation_invalidates_previous_seat_and_inherited_operators(self):
        seat, first = self.activate("lead")
        self.pair("lead", label="duplicate", ok=False)
        self.pair("other", label="lead", ok=False)
        self.assertEqual(self.admin("discover")["count"], 1)
        self.assertEqual(self.run_post("whoami", env=first)["role"], "lead")
        self.admin("discover", env=first, ok=False)
        self.run_post("whoami", thread=seat["thread_id"], env=first, ok=False)
        self.run_post("whoami", thread=seat["thread_id"], ok=False)
        self.admin("unpair-cli", seat["thread_id"], seat["generation"] + 1, ok=False)
        self.admin("unpair-cli", seat["thread_id"], seat["generation"])
        self.assertEqual(self.admin("discover")["count"], 0)
        new, second = self.pair("lead", label="next")
        self.assertEqual(new["thread_id"], seat["thread_id"])
        self.assertGreater(new["generation"], seat["generation"])
        self.admin("unpair-cli", new["thread_id"], seat["generation"], ok=False)
        self.run_post("whoami", env=first, ok=False)
        self.assertEqual(self.run_post("whoami", env=second)["role"], "lead")

    def test_operator_cli_notice_resolves_exact_queue_without_claim_or_body(self):
        sender, a = self.activate("first")
        receiver, b = self.pair("second", platform="antigravity-desktop")
        self.admin("discover")
        bind = self.admin("appoint", "second", "agent-second", receiver["thread_id"], 0)
        self.admin("tick")
        route = ("cli-notice", "antigravity-desktop", "space")
        cue = self.admin(*route, bind["ref"])
        self.assertEqual((cue["kind"], cue["native_id"], cue["notice_ref"]), ("BIND", "second", bind["ref"]))
        self.run_post("next", cue["notice_ref"], env=b)
        self.run_post("confirm", bind["ref"], env=b)
        self.admin("tick")
        self.admin(*route, bind["ref"], ok=False)
        ref = self.run_post("send", "second", "one", "private synthetic body", env=a)["ref"]
        self.admin("tick")
        other = self.run_post("send", "second", "two", "payload", env=a)["ref"]
        self.admin("tick")
        self.admin(*route, other, ok=False)
        self.run_post(*route, ref, ok=False)
        self.admin("cli-notice", "zcode", "space", ref, ok=False)
        self.admin("cli-notice", "antigravity-desktop", "other", ref, ok=False)
        self.run_post(*route, ref, env=a, ok=False)
        result = self.admin(*route, ref)
        self.assertEqual(result, self.admin(*route, ref))
        self.assertNotIn("body", result)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual((result["kind"], result["ref"], result["native_id"]), ("MAIL", ref, "second"))
        self.assertNotEqual(result["notice_ref"], ref)
        self.assertEqual(self.run_post("next", result["notice_ref"], env=b)["ref"], result["notice_ref"])
        self.admin(*route, ref, ok=False)
        self.admin(*route, other)
        self.admin("revoke", "first", 1)
        self.admin(*route, other, ok=False)

    def test_uncertain_read_and_rotation_recover_only_unfinished_claims(self):
        _, author = self.activate("author")
        paired, original = self.activate("target")
        ref = self.run_post("send", "target", "recovery", "retry-safe", env=author)["ref"]
        self.admin("tick")
        notice = self.run_post("next", env=original)
        self.assertEqual(self.run_post("next", notice["ref"], env=original), notice)
        opened = self.run_post("receive", notice["ref"], env=original)
        self.admin("unpair-cli", paired["thread_id"], paired["generation"])
        replacement, second = self.pair("target", label="second")
        self.assertEqual(self.run_post("next", env=second), notice)
        self.run_post("ack", notice["ref"], opened["receipt_code"], env=original, ok=False)
        again = self.run_post("receive", notice["ref"], env=second)
        self.run_post("ack", notice["ref"], again["receipt_code"], env=second)
        self.admin("unpair-cli", replacement["thread_id"], replacement["generation"])
        _, third = self.pair("target", label="third")
        self.assertEqual(self.run_post("next", env=third)["state"], "empty")
        self.admin("tick")
        self.assertEqual(self.run_post("status", ref, env=author)["state"], "acknowledged")
        self.assertEqual(self.run_post("next", notice["ref"], env=third)["state"], "empty")

    def test_replacement_can_recover_pending_appointment_without_another_appointment(self):
        seat, original = self.pair("target")
        self.admin("discover")
        ref = self.admin("appoint", "target", "assigned", seat["thread_id"])["ref"]
        self.admin("tick")
        self.assertEqual(self.run_post("next", env=original)["ref"], ref)
        self.admin("unpair-cli", seat["thread_id"], seat["generation"])
        _, renewed = self.pair("target", label="new")
        self.assertEqual(self.run_post("next", env=renewed)["ref"], ref)
        self.run_post("confirm", ref, env=renewed)
        self.admin("tick")
        self.assertEqual(self.run_post("whoami", env=renewed)["identity"], "assigned")

    def test_paired_roster_distinguishes_connection_from_native_liveness(self):
        platforms = ("antigravity", "dsh", "claude-code", "claude-cage-code", "workbuddy-code", "grok-build",
                     "zcode-cli", "workbuddy", "claude-desktop", "zcode", "claude-cage", "antigravity-desktop",
                     "dsh-desktop", "grok-desktop")
        seats = {p: self.pair("same-name", platform=p, label=p)[0] for p in platforms}
        self.assertEqual(self.admin("discover")["count"], len(platforms))
        registered = self.run_post("roster")["threads"]
        self.assertEqual(len({row["thread_id"] for row in registered}), len(platforms))
        for row in registered:
            self.assertEqual(row["thread_id"], seats[row["platform"]]["thread_id"])
            self.assertEqual((row["seat_generation"], row["connection"], row["native_liveness"]),
                             (1, "paired", "unknown"))
            self.assertNotIn("epoch", row)
            self.assertNotIn("native_id", row)
            self.assertNotIn("seat_file", row)

    def test_cli_evidence_failure_rolls_back_mail_and_no_duplicate_retry(self):
        from contextlib import closing
        _, env = self.activate("author")
        self.activate("reader")
        args = ("send", "reader", "durable", "transaction")
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as db:
            db.execute("CREATE TRIGGER reject_evidence BEFORE INSERT ON bridge_receipts "
                       "BEGIN SELECT RAISE(FAIL, 'fixture'); END")
            db.commit()
            self.run_post(*args, env=env, ok=False)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM mail").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit WHERE kind='mail_authorizing'").fetchone()[0], 0)
            db.execute("DROP TRIGGER reject_evidence")
            db.commit()
            first = self.run_post(*args, env=env)
            self.assertEqual(self.run_post(*args, env=env)["ref"], first["ref"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM mail").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bridge_receipts r JOIN audit a ON a.id=r.issued_event "
                                        "WHERE a.kind='mail_authorizing'").fetchone()[0], 1)

    def test_cli_guide_has_no_connection_tool_or_operator_alias(self):
        commands = self.run_post("help")["commands"]
        self.assertIn("agent-guide", commands)
        self.assertIn("agent-guide cli", commands)
        guide = self.admin("agent-guide", "cli")["guide"]
        for command in ("send", "next", "confirm", "receive", "ack", "pickup", "collect", "pickup-ack", "status"):
            self.assertIn("hjpost " + command, guide)
        for token in ("--operator", "hjpost_send", "hjpost_gui_send", "hjpost_commit", "--from"):
            self.assertNotIn(token, guide)
        self.assertIn("HJPOST_SEAT_FILE", guide)

    def test_cli_missed_notification_with_pickup(self):
        _, source = self.activate("sender", "claude-code")
        _, target = self.activate("dest", "antigravity-desktop")
        ref = self.run_post("send", "dest", "key", "合成补领", env=source)["ref"]
        self.admin("tick")
        self.assertEqual(self.run_post("inbox", env=target)["messages"][0]["ref"], ref)
        claim = self.run_post("pickup", ref, env=target)
        self.assertEqual(claim["evidence"], "cli_action")
        self.assertEqual(self.run_post("pickup", ref, env=target)["nonce"], claim["nonce"])
        self.admin("tick")
        self.assertEqual(self.run_post("pickup", ref, env=target)["nonce"], claim["nonce"])
        read = self.run_post("collect", ref, claim["nonce"], env=target)
        self.assertEqual(read["body"], "合成补领")
        self.run_post("pickup-ack", ref, claim["nonce"], read["receipt_code"], env=target)
        self.admin("tick")
        self.assertEqual(self.run_post("status", ref, env=source)["state"], "acknowledged")
        self.assert_next_route(source, target)

    def assert_next_route(self, source, target):
        # No intervening "next" call to discard a dead queue head.
        ref = self.run_post("send", "dest", "following", "下一封", env=source)["ref"]
        self.admin("tick")
        args = ("cli-notice", "antigravity-desktop", "space", ref)
        from contextlib import closing
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as db:
            db.execute("BEGIN IMMEDIATE")
            notice = self.admin(*args)
            self.assertEqual(self.admin(*args), notice)
            db.rollback()
        self.assertEqual(notice["native_id"], "dest")
        self.assertEqual(self.run_post("next", notice["notice_ref"], env=target)["ref"], notice["notice_ref"])
        self.assertEqual(self.run_post("next", env=target)["state"], "empty")

    def test_cli_route_skips_revoked_author_even_before_worker_polls(self):
        _, first = self.activate("retiring")
        _, source = self.activate("sender", "claude-code")
        _, target = self.activate("dest", "antigravity-desktop")
        # Cross a full cleanup batch. The live item must be claimable on the first call.
        for i in range(33):
            ref = self.run_post("send", "dest", f"prev-{i}", "obsolete", env=first)["ref"]
            self.admin("tick")
        self.admin("revoke", "retiring", 1)
        self.admin("cli-notice", "antigravity-desktop", "space", ref, ok=False)
        self.assert_next_route(source, target)


class GuiBridgeTests(V2Case):
    fixture_epoch = 'v5'
    fixture_dir = 'shared-bridge'

    db = legacy.BridgeTests.db
    worker = legacy.BridgeTests.worker
    dispatch = legacy.BridgeTests.dispatch

    def setUp(self):
        super().setUp()
        installation = self.base / 'installation'
        modules = installation / 'lua'
        modules.mkdir(parents=True)
        for name in ('common.lua', 'registry.lua', 'mail.lua', 'hosts.lua', 'bridge.lua'):
            shutil.copy2(self.exe.parent / 'lua' / name, modules)
        (modules / 'main.lua').write_text(HARNESS, encoding='utf-8')
        program = installation / self.exe.name
        shutil.copy2(self.exe, program)
        self.exe = program
        self.run_post('init')

    def attach(self, platform='antigravity-desktop', kind='gui', title='Project Same',
               scope='tenant-a', native='native.seat-a', **options):
        return self.run_post('attach_gui', platform, kind, title, scope, native, **options)

    def prepare(self, endpoint, role, claim=True):
        assigned = self.run_post('appoint', role, role, endpoint['thread_id'])
        notice = self.dispatch(endpoint, 'BIND', assigned['ref'])
        if claim:
            self.assertEqual(self.worker('next', endpoint).get('notice'), notice)
        final = self.worker('confirm', endpoint, assigned['ref'])['final']
        return final, notice

    def record_gui(self, endpoint, final, notice, turn, item, native=None, **options):
        return self.worker('record_gui', endpoint, final, notice, native or endpoint['native_id'],
                           turn, item, **options)

    def attempt(self, *args):
        process = subprocess.run(self.command(*args), cwd=self.base, env=self.child_env(),
                                 capture_output=True, encoding='utf-8', timeout=15)
        result = json.loads(process.stdout)
        self.assertEqual(result['ok'], process.returncode == 0)
        return result

    def test_v5_01_scoped_binding_and_offline_gui_reconnect(self):
        platforms = ('antigravity-desktop', 'dsh-desktop', 'workbuddy', 'claude-desktop',
                     'zcode', 'grok-desktop', 'claude-cage')
        endpoints = [self.attach(platform=platform) for platform in platforms]
        self.assertEqual(len({seat['thread_id'] for seat in endpoints}), len(platforms))
        target = endpoints[0]
        self.assertEqual((target['kind'], target['scope'], target['native_id']),
                         ('gui', 'tenant-a', 'native.seat-a'))
        info = {'online': True, 'kind': 'gui', 'platform': 'antigravity-desktop'}
        self.assertEqual(self.run_post('info', target['thread_id'])['value'], info)
        self.attach(ok=False)
        self.assertTrue(self.worker('close', target)['closed'])
        self.attach(title='Project Different', ok=False)
        a = self.attach(scope='scope:x', native='same')
        b = self.attach(scope='scope', native='x:same')
        self.assertNotEqual(a['thread_id'], b['thread_id'])

        args = ('attach_gui', 'antigravity-desktop', 'gui', 'Project Same', 'tenant-a', 'native.seat-a')
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(self.attempt, *args) for _ in range(2)]
            results = [request.result() for request in requests]
        self.assertEqual(sum(bool(result['ok']) for result in results), 1)
        winner = next(result for result in results if result['ok'])
        self.assertEqual(winner['thread_id'], target['thread_id'])
        self.assertNotEqual(winner['epoch'], target['epoch'])
        self.worker('check', winner)
        self.worker('check', target, ok=False)
        self.assertFalse(self.worker('close', target)['closed'])
        self.worker('check', dict(winner, scope='other-tenant'), ok=False)
        self.run_post('lookup', target['thread_id'], ok=False)

    def test_v5_03_gui_receipt_binds_exact_native_endpoint_and_unique_event(self):
        target = self.attach()
        other = self.attach(native='native.seat-b')
        final, notice = self.prepare(target, 'receiver', claim=False)
        turn, item = 'turn:segment', 'item-签收'
        self.record_gui(target, final, notice, turn, item, ok=False)
        self.assertNotIn('notice', self.worker('next', other))
        self.assertEqual(self.worker('next', target).get('notice'), notice)
        self.worker('record', target, final, notice, ok=False)
        self.record_gui(target, final, notice, turn, item, native='native.seat-b', ok=False)
        self.record_gui(dict(target, scope='other-tenant'), final, notice, turn, item, ok=False)
        self.record_gui(target, final, notice + ' ', turn, item, ok=False)
        for bad in ('', 'x' * 257, '有控制\n符'):
            self.record_gui(target, final, notice, bad, item, ok=False)
            self.record_gui(target, final, notice, turn, bad, ok=False)

        self.assertTrue(self.record_gui(target, final, notice, turn, item)['recorded'])
        self.assertTrue(self.record_gui(target, final, notice, turn, item)['recorded'])
        self.record_gui(target, final, notice, turn, item + '-different', ok=False)
        evidence = self.run_post('prove', target['thread_id'], final, notice)
        self.assertEqual(evidence['evidence'], {'source': 'gui', 'turn_id': turn, 'item_id': item})
        self.assertNotIn('evidence', self.run_post('prove', other['thread_id'], final, notice))
        other_final, other_notice = self.prepare(other, 'other-seat')
        self.record_gui(other, other_final, other_notice, turn, item, ok=False)
        self.assertTrue(self.record_gui(other, other_final, other_notice, turn, item + '-other')['recorded'])
        self.assertTrue(self.run_post('commit', target['thread_id'], final, notice)['committed'])

    def test_v5_04_widget_is_new_instance_and_keeps_local_proof(self):
        gui = self.attach()
        widget = self.attach(kind='widget')
        self.assertNotEqual(gui['thread_id'], widget['thread_id'])
        self.assertEqual(self.run_post('info', widget['thread_id'])['value']['kind'], 'widget')
        rows = self.run_post('list')['rows']
        self.assertEqual({row['source'] for row in rows}, {'gui', 'widget'})
        final, notice = self.prepare(widget, 'widget-seat', claim=False)
        self.assertNotIn('notice', self.worker('next', gui))
        self.assertEqual(self.worker('next', widget).get('notice'), notice)
        self.assertNotIn('notice', self.worker('next', widget))
        self.record_gui(widget, final, notice, 'turn', 'item', ok=False)
        self.assertTrue(self.worker('record', widget, final, notice)['recorded'])
        evidence = self.run_post('prove', widget['thread_id'], final, notice)['evidence']
        self.assertEqual(evidence['source'], 'widget')
        self.assertTrue(evidence['turn_id'].startswith('local-widget-'))
        self.assertTrue(self.worker('close', widget)['closed'])
        self.attach(kind='widget', ok=False)

    def test_v5_03_gui_mail_proofs_commit_both_directions_without_broadcast(self):
        left = self.attach()
        right = self.attach(native='native.seat-b')
        bystander = self.attach(native='native.seat-c')
        for endpoint, role in ((left, 'left'), (right, 'right')):
            final, notice = self.prepare(endpoint, role)
            self.record_gui(endpoint, final, notice, 'bind-' + role, 'bind-response')
            self.assertTrue(self.run_post('commit', endpoint['thread_id'], final, notice)['committed'])
        for sender, target, role in ((left, right, 'right'), (right, left, 'left')):
            outgoing = self.worker('send', sender, role, 'synthetic-mail', 'synthetic body')
            self.record_gui(sender, outgoing['final'], '-', 'send-' + role, 'send-response')
            answer = self.run_post('commit', sender['thread_id'], outgoing['final'])
            self.assertTrue(answer['committed'])
            delivery = self.db('SELECT delivery_ref FROM mail WHERE ref = ?', outgoing['ref'])[0][0]
            notice = self.dispatch(target, 'MAIL', delivery)
            self.assertNotIn('notice', self.worker('next', sender))
            self.assertNotIn('notice', self.worker('next', bystander))
            self.assertEqual(self.worker('next', target).get('notice'), notice)
            ack = self.worker('receive_ack', target, delivery)
            self.record_gui(sender, ack['final'], notice, 'ack-' + role, 'ack-response', ok=False)
            self.record_gui(target, ack['final'], notice, 'ack-' + role, 'ack-response')
            self.assertTrue(self.run_post('commit', target['thread_id'], ack['final'], notice)['committed'])
            self.assertEqual(self.run_post('status', outgoing['ref'])['state'], 'acknowledged')

    def test_v5_05_expired_gui_worker_cannot_replay_claimed_notice(self):
        gui = self.attach(native='x' * 160)
        for invalid in ('', 'x' * 161, '中文', 'space here', 'path/segment'):
            self.attach(native=invalid, ok=False)
        self.attach(scope='invalid scope', ok=False)
        self.attach(platform='cli-only', ok=False)
        self.run_post('attach', 'antigravity-desktop', 'gui', 'Project Same', 'not-gui', ok=False)
        final, notice = self.prepare(gui, 'expired-seat')
        self.db('UPDATE bridge_endpoints SET leased_from = 0, lease_until = 1 WHERE thread_id = ?', gui['thread_id'])
        self.record_gui(gui, final, notice, 'turn', 'item', ok=False)
        resumed = self.attach(native='x' * 160)
        self.assertEqual(resumed['thread_id'], gui['thread_id'])
        self.assertNotIn('notice', self.worker('next', resumed))
        self.record_gui(resumed, final, notice, 'turn', 'item', ok=False)
        self.assertNotIn('evidence', self.run_post('prove', resumed['thread_id'], final, notice))

    def test_v5_04_selective_next_only_claims_the_matching_valid_fifo_head(self):
        left = self.attach()
        right = self.attach(native='native.seat-b')
        for seat, role in ((left, 'left'), (right, 'right')):
            final, notice = self.prepare(seat, role)
            self.record_gui(seat, final, notice, 'bind-' + role, 'bind-response')
            self.assertTrue(self.run_post('commit', seat['thread_id'], final, notice)['committed'])

        def send_notice(key):
            outgoing = self.worker('send', left, 'right', key, 'synthetic body')
            self.record_gui(left, outgoing['final'], '-', 'send-' + key, 'send-response')
            self.assertTrue(self.run_post('commit', left['thread_id'], outgoing['final'])['committed'])
            delivery = self.db('SELECT delivery_ref FROM mail WHERE ref = ?', outgoing['ref'])[0][0]
            return outgoing['ref'], delivery, self.dispatch(right, 'MAIL', delivery)

        first_ref, first, first_notice = send_notice('first')
        _, second, second_notice = send_notice('second')
        self.assertNotIn('notice', self.worker('next', right, second))
        self.assertNotIn('notice', self.worker('next', right, first_ref))
        self.worker('next', right, 'malformed', ok=False)
        self.assertEqual(self.db('SELECT claimed_lease FROM bridge_work WHERE ref IN (?, ?) ORDER BY serial',
                                 first, second), [(None,), (None,)])
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(self.worker, 'next', right, first) for _ in range(2)]
            self.assertCountEqual([call.result().get('notice') for call in calls], [first_notice, None])
        self.assertEqual(self.worker('next', right).get('notice'), second_notice)

        stale_ref, stale, _ = send_notice('stale')
        _, live, live_notice = send_notice('live')
        self.db("UPDATE mail SET state = 'stale' WHERE ref = ?", stale_ref)
        self.assertEqual(self.worker('next', right, live).get('notice'), live_notice)
        self.assertEqual(self.db('SELECT claimed_lease, discarded FROM bridge_work WHERE ref = ?', stale),
                         [(None, 1)])
