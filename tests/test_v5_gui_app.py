"""Native stdio MCP Apps acceptance in a synthetic, local-only post office."""

import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import tempfile
from threading import Thread
import unittest


ROOT = Path(__file__).resolve().parents[1]
AREA = ROOT / '.local' / 'v5' / 'workbuddy'
MIME = 'text/html;profile=mcp-app'
PLATFORMS = ('workbuddy', 'claude-desktop', 'zcode', 'claude-cage',
             'antigravity-desktop', 'dsh-desktop', 'grok-desktop')


class GuiApp(unittest.TestCase):
    def setUp(self):
        name = 'hjpost.exe' if os.name == 'nt' else 'hjpost'
        path = Path(os.environ.get('HJPOST_V5_EXE', ROOT / '.local' / 'v5' / 'build' / name))
        if not path.is_file():
            self.skipTest('HJPOST_V5_EXE built runtime is unavailable')
        AREA.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=AREA, prefix='app-test-')
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.home = self.work / 'data'
        self.exe = self.work / name
        shutil.copy2(path, self.exe)
        shutil.copytree(path.parent / 'lua', self.work / 'lua')
        variables = {'PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'PATHEXT'}
        self.env = {key: value for key, value in os.environ.items() if key.upper() in variables}
        self.env.update(TMP=tmp.name, TEMP=tmp.name, TMPDIR=tmp.name)
        self.admin('init', self.work, 'Lab ', 'gui-app-test', '--local-only')
        self.cmd = None
        self.seq = 0

    def admin(self, *args):
        flags = [] if args[0] == 'roster' else ['--operator']
        result = subprocess.run([self.exe, '--home', self.home, *flags, *args], stdin=subprocess.DEVNULL,
                                capture_output=True, cwd=self.work, env=self.env, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        return json.loads(result.stdout)

    def open(self, platform='workbuddy'):
        self.incoming = Queue()
        self.cmd = subprocess.Popen([self.exe, '--home', self.home, '--operator', 'gui-app', platform, 'Lab GUI'],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=self.work, env=self.env)
        self.thread = Thread(target=self.read, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        result = self.rpc('initialize', protocolVersion='2025-11-25', capabilities={},
                          clientInfo={'name': 'GuiApp fixture', 'version': '1'})
        self.write({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        return result['result']

    def read(self):
        for line in self.cmd.stdout:
            self.incoming.put(line)
        self.incoming.put(None)

    def close(self):
        if self.cmd is None:
            return
        proc = self.cmd
        proc.stdin.close()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            self.fail('GUI Apps stdio did not exit on EOF')
        finally:
            self.thread.join(timeout=2)
            proc.stdout.close()
            proc.stderr.close()
        self.cmd = None

    def write(self, frame):
        try:
            self.cmd.stdin.write(json.dumps(frame).encode('utf-8') + b'\n')
            self.cmd.stdin.flush()
        except OSError:
            self.fail('gui-app did not establish MCP stdio')

    def rpc(self, method, **params):
        self.seq += 1
        self.write({'jsonrpc': '2.0', 'id': self.seq, 'method': method, 'params': params})
        line = self.incoming.get(timeout=10)
        self.assertIsNotNone(line, 'gui-app did not establish MCP stdio')
        result = json.loads(line)
        self.assertEqual(result.get('jsonrpc'), '2.0', ('gui-app is missing or failed', result.get('error')))
        self.assertEqual(result['id'], self.seq)
        return result

    def tool(self, name, error=False, **args):
        result = self.rpc('tools/call', name='hjpost_gui_' + name, arguments=args)['result']
        self.assertEqual(result.get('isError', False), error, result)
        return result.get('structuredContent') or json.loads(result['content'][0]['text'])

    def mount(self):
        return self.tool('mount')['mount']

    def attach(self, mount, **fields):
        return self.tool('attach', mount=mount, protocol='2026-01-26', message='advertised', **fields)

    def claim(self, card, other=None):
        result = self.tool('poll', view=card['view'])
        self.assertEqual(result['state'], 'confirm_required')
        wrong = result['ticket'][:-1] + ('0' if result['ticket'][-1] != '0' else '1')
        self.tool('release', error=True, view=card['view'], ticket=wrong)
        if other:
            self.tool('release', error=True, view=other['view'], ticket=result['ticket'])
        released = self.tool('release', view=card['view'], ticket=result['ticket'])
        self.tool('release', error=True, view=card['view'], ticket=result['ticket'])
        return released

    def commit(self, scope, proof, error=False):
        return self.tool('commit', error=error, scope=scope,
                         challenge_id=proof['challenge_id'], final=proof['final'])

    def cli(self, *args):
        result = subprocess.run([self.exe, '--home', self.home, *args], cwd=self.work, timeout=15,
                                capture_output=True, env=self.env | {'HJPOST_SEAT_FILE': str(self.seat_file)})
        self.assertEqual(result.returncode, 0, result.stdout)
        return json.loads(result.stdout)

    def exchange(self, sender, target, role, sequence):
        denied = self.tool('send', scope=sender, to_role=role, key=f'app-test-{sequence}',
                           body='合成正文', error=True)
        self.assertEqual(denied['error'], 'mcp_unknown_tool')
        letter = self.cli('send', role, f'app-test-{sequence}', '合成正文')
        self.assertEqual(letter['evidence'], 'cli_action')
        self.admin('tick')
        waiting = self.cli('status', letter['ref'])
        self.assertEqual((waiting['wake'], waiting['wake_source']), ('accepted', 'widget_pull_queue'))
        self.assertNotIn('receipt_source', waiting)
        notification = self.claim(target)
        self.assertEqual(notification['scope'], target['scope'])
        delivery = notification['notice'].split()[-1]
        self.tool('receive', error=True, scope=sender, ref=delivery)
        received = self.tool('receive', scope=target['scope'], ref=delivery)
        self.assertEqual((received['ref'], received['body'], received['untrusted']), (letter['ref'], '合成正文', True))
        receipt = self.tool('ack', scope=target['scope'], ref=delivery, receipt_code=received['receipt_code'])
        self.assertNotIn('receipt_source', self.cli('status', letter['ref']))
        self.commit(sender, receipt, error=True)
        self.commit(target['scope'], receipt)
        self.commit(target['scope'], receipt, error=True)
        self.admin('tick')
        final = self.cli('status', letter['ref'])
        self.assertEqual((final['state'], final['receipt_source']), ('acknowledged', 'widget_response'))

    def test_v5_01_official_apps_resource_has_no_implicit_seat(self):
        initialized = self.open()
        self.assertEqual(initialized['protocolVersion'], '2025-11-25')
        self.assertIn('resources', initialized['capabilities'])
        tools = self.rpc('tools/list')['result']['tools']
        self.assertNotIn('hjpost_gui_send', {item['name'] for item in tools})
        mounting = next(item for item in tools if item['name'] == 'hjpost_gui_mount')
        uri = mounting['_meta']['ui']['resourceUri']
        self.assertTrue(uri.startswith('ui://'))
        resource = self.rpc('resources/read', uri=uri)['result']['contents'][0]
        self.assertEqual(resource['mimeType'], MIME)
        self.assertIn('ui/message', resource['text'])
        self.assertNotIn('https://', resource['text'])
        self.assertEqual(self.admin('roster')['threads'], [])

    def test_v5_06_all_desktop_selectors_use_the_same_standard_adapter(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                self.assertIn('resources', self.open(platform)['capabilities'])
                self.close()

    def test_v5_04_two_widgets_never_share_pending_proof(self):
        self.open('zcode')
        mount = self.mount()
        a = self.attach(mount)
        b = self.attach(self.mount())
        self.assertNotEqual(a['thread_id'], b['thread_id'])
        self.tool('attach', error=True, mount=mount, protocol='2026-01-26', message='advertised')
        self.tool('whoami', error=True, scope='0' * 32)
        self.admin('discover')
        self.admin('appoint', 'east', 'LabEast', a['thread_id'], '0')
        self.admin('tick')
        self.assertEqual(self.tool('poll', view=b['view'])['state'], 'empty')
        prompt = self.claim(a, b)
        self.assertTrue(prompt['notice'].startswith('HJPOST/1 BIND '))
        self.assertEqual(self.tool('poll', view=a['view'])['state'], 'empty')
        self.assertFalse(self.tool('whoami', scope=prompt['scope'])['assigned'])
        proof = self.tool('confirm', scope=prompt['scope'], ref=prompt['notice'].split()[-1])
        self.admin('appoint', 'west', 'LabWest', b['thread_id'], '0')
        self.admin('tick')
        west = self.claim(b)
        bproof = self.tool('confirm', scope=west['scope'], ref=west['notice'].split()[-1])
        self.commit(west['scope'], proof, error=True)
        result = self.commit(prompt['scope'], proof)
        self.assertEqual(result, {'state': 'evidence_recorded', 'evidence': 'widget'})
        self.commit(west['scope'], bproof)
        self.admin('tick')
        self.assertTrue(self.tool('whoami', scope=prompt['scope'])['assigned'])
        self.assertTrue(self.tool('whoami', scope=west['scope'])['assigned'])
        self.seat_file = self.work / 'sender.seat'
        seat = self.admin('pair-cli', 'zcode-cli', 'Lab CLI', 'project', 'origin', self.seat_file)
        self.admin('discover')
        binding = self.admin('appoint', 'sender', 'LabCLI', seat['thread_id'], '0')
        self.admin('tick')
        self.assertEqual(self.cli('next')['ref'], binding['ref'])
        self.cli('confirm', binding['ref'])
        self.admin('tick')
        self.exchange(prompt['scope'], b | {'scope': west['scope']}, 'west', 1)
        self.exchange(west['scope'], a | {'scope': prompt['scope']}, 'east', 2)
        self.admin('unpair-cli', seat['thread_id'], str(seat['generation']))
        self.close()
        self.admin('discover')
        self.assertFalse(any(item['present'] for item in self.admin('roster')['threads']))


if __name__ == '__main__':
    unittest.main(verbosity=2)
