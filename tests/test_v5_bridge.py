"""Synthetic V5 bridge tests against the installed hjpost runtime and SQLite."""

from concurrent.futures import ThreadPoolExecutor
import json
import shutil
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
