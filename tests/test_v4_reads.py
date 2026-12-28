from contextlib import ExitStack, closing, contextmanager
import json
from queue import Empty, Queue
import shutil
import sqlite3
import subprocess
from threading import Thread

from v2_fixture import V2Case, thread_id


READ_FIXTURE = '''
local C, R, M = require("common"), require("registry"), require("mail")
local real_now = hj.now
local sender, recipient, neighbor = %s, %s, %s

local function roster_row(id, title)
    return {thread_id = id, title = title, source = "vscode"}
end

local function bind(thread, role)
    local appointed = R.appoint(role, role, thread)
    hj.sql("UPDATE outbox SET state = 'accepted' WHERE ref = ?", appointed.ref)
    C.with_caller(thread, function() R.confirm(appointed.ref) end)
    for _, proof in ipairs(R.proofs()) do
        if proof.ref == appointed.ref then
            C.need(R.commit(proof, {turn_id = role, item_id = role}), "fixture_bind_failed")
        end
    end
end

local function pause()
    hj.emit(hj.json({event = "ready"}))
    local limit = real_now() + 10000
    while true do
        local loaded, signal = pcall(require, "service")
        if loaded then
            C.need(signal == "fixture_go", "test_start_signal_invalid")
            break
        end
        C.need(signal == "lua_module_missing", signal)
        C.need(real_now() < limit, "test_start_timeout")
        hj.sleep(10)
    end
end

return function(args)
    local command = args[1]
    if command == "init" then
        C.tx(function()
            C.install(); R.install(); M.install(); M.install_v3()
            hj.sql("PRAGMA user_version = " .. hj.schema_version)
            R.replace({roster_row(sender, "fixture sender"), roster_row(recipient, "fixture target"),
                roster_row(neighbor, "fixture neighbor")})
        end)
        bind(sender, "sender"); bind(recipient, "recipient"); bind(neighbor, "neighbor")
        return {}
    end
    if command == "send" then
        local initial = C.with_caller(sender, function() return M.send("recipient", args[2], "synthetic body") end)
        if args[3] == "ready" then
            for _, proof in ipairs(M.proofs()) do
                if proof.ref == initial.ref then
                    C.need(M.commit(proof, {turn_id=args[2], item_id=args[2]}), "fixture_send_failed")
                end
            end
        end
        return {ref=initial.ref}
    end
    if args[2] == "wait" then pause() end
    local first, fallback = tonumber(args[4]), tonumber(args[5])
    if first then
        local consume = false
        hj.now = function()
            if consume and fallback then return fallback end
            consume = true
            return first
        end
    end
    if command == "status" or command == "denied" then
        return C.with_caller(command == "status" and sender or neighbor,
            function() return M.status(args[3], false) end)
    elseif command == "inbox" then
        return C.with_caller(recipient, M.inbox)
    elseif command == "proofs" then
        return {proofs = hj.array(M.proofs())}
    elseif command == "snapshot_write" then
        return C.snapshot(function()
            hj.sql("UPDATE mail SET state = 'stale'")
            return {}
        end)
    end
    error("unknown_test_command", 0)
end
'''


class ReadTests(V2Case):
    fixture_epoch = 'v4'
    fixture_dir = 'mail'

    def setUp(self):
        super().setUp()
        installation = self.base / 'installation'
        modules = installation / 'lua'
        modules.mkdir(parents=True)
        for name in ('common.lua', 'registry.lua', 'mail.lua'):
            shutil.copy2(self.exe.parent / 'lua' / name, modules)
        actor_ids = tuple(json.dumps(thread_id(n)) for n in (51, 52, 53))
        (modules / 'main.lua').write_text(READ_FIXTURE % actor_ids, encoding='utf-8')
        binary = installation / self.exe.name
        shutil.copy2(self.exe, binary)
        self.exe = binary
        self.run_post('init')

    def db(self, statement, *args):
        with closing(sqlite3.connect(self.home / 'post.sqlite3')) as db, db:
            return db.execute(statement, args).fetchall()

    @contextmanager
    def paused_reader(self, *args):
        with subprocess.Popen(self.command(*args), cwd=self.base, env=self.child_env(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8') as process:
            lines = Queue()
            reader = Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True)
            reader.start()
            try:
                try:
                    ready = lines.get(timeout=10)
                except Empty:
                    raise self.failureException('reader could not open the synthetic database') from None
                self.assertEqual(json.loads(ready), {'event': 'ready'})
                yield process
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                reader.join(timeout=5)

    def release_readers(self):
        # This isolated installation publishes the unused module as a barrier for all ready readers.
        signal = self.exe.parent / 'lua' / 'service.lua'
        staged = signal.with_suffix('.pending')
        staged.write_text("return 'fixture_go'\n", encoding='utf-8')
        staged.replace(signal)

    def read_result(self, process, timeout=2):
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise self.failureException('valid mail read waited for a held writer') from None
        self.assertEqual(stderr, '')
        result = json.loads(stdout)
        self.assertEqual(result['ok'], process.returncode == 0)
        return result

    def test_v4_06_status_inbox_and_empty_proof_scan_do_not_wait_for_a_writer(self):
        ref = self.run_post('send', 'ready-one', 'ready')['ref']
        acknowledged = self.run_post('send', 'ready-two', 'ready')['ref']
        self.db("UPDATE mail SET state = 'acknowledged' WHERE ref = ?", acknowledged)
        with ExitStack() as stack:
            status = stack.enter_context(self.paused_reader('status', 'wait', ref))
            inbox = stack.enter_context(self.paused_reader('inbox', 'wait'))
            proofs = stack.enter_context(self.paused_reader('proofs', 'wait'))
            writer = stack.enter_context(closing(sqlite3.connect(self.home / 'post.sqlite3')))
            writer.execute('BEGIN IMMEDIATE')
            writer.execute("UPDATE mail SET state = 'stale' WHERE ref = ?", (ref,))
            self.release_readers()
            self.assertEqual(self.read_result(status)['state'], 'ready')
            rows = self.read_result(inbox)['messages']
            self.assertEqual({row['ref']: row['state'] for row in rows}, {ref: 'ready', acknowledged: 'acknowledged'})
            self.assertTrue(all('body' not in row and 'receipt_code' not in row for row in rows))
            self.assertEqual(self.read_result(proofs), {'ok': True, 'proofs': []})

    def test_v4_06_live_proof_scan_uses_the_committed_snapshot_under_contention(self):
        ref = self.run_post('send', 'pending-one')['ref']
        with self.paused_reader('proofs', 'wait') as process, closing(sqlite3.connect(self.home / 'post.sqlite3')) as writer:
            writer.execute('BEGIN IMMEDIATE')
            writer.execute('UPDATE mail SET proof_expires = 1 WHERE ref = ?', (ref,))
            self.release_readers()
            found = self.read_result(process)['proofs']
            self.assertEqual([(proof['ref'], proof['kind']) for proof in found], [(ref, 'send')])

    def test_v4_10_observed_expiry_survives_rollback_and_audits_once(self):
        ref = self.run_post('send', 'boundary')['ref']
        deadline = self.db('SELECT proof_expires FROM mail WHERE ref = ?', ref)[0][0]
        self.assertEqual(self.run_post('status', 'read', ref, deadline - 1)['state'], 'authorizing')
        self.assertEqual(self.run_post('status', 'read', ref, deadline, deadline - 1)['state'], 'stale')
        self.assertEqual(self.run_post('status', 'read', ref, deadline - 1)['state'], 'stale')
        self.assertEqual(self.run_post('proofs', 'read', '', deadline - 1)['proofs'], [])
        self.assertEqual(self.db("SELECT detail FROM audit WHERE ref = ? AND kind = 'mail_stale'", ref),
                         [('send_proof_expired',)])

    def test_v4_10_observed_rollback_is_fenced_even_if_clock_recovers_before_write(self):
        ref = self.run_post('send', 'rollback')['ref']
        issued = self.db('SELECT updated FROM mail WHERE ref = ?', ref)[0][0]
        self.assertEqual(self.run_post('status', 'read', ref, issued - 1, issued + 1)['state'], 'stale')
        self.assertEqual(self.run_post('status', 'read', ref, issued + 1)['state'], 'stale')

    def test_v4_10_expiry_is_not_reported_before_the_boundary_can_be_audited(self):
        ref = self.run_post('send', 'blocked-expiry')['ref']
        deadline = self.db('SELECT proof_expires FROM mail WHERE ref = ?', ref)[0][0]
        with self.paused_reader('status', 'wait', ref, deadline) as process, closing(
            sqlite3.connect(self.home / 'post.sqlite3')
        ) as writer:
            writer.execute('BEGIN IMMEDIATE')
            self.release_readers()
            self.assertEqual(self.read_result(process, timeout=10), {'ok': False, 'error': 'database_busy'})
            self.assertEqual(self.db('SELECT state FROM mail WHERE ref = ?', ref), [('authorizing',)])
        self.assertEqual(self.run_post('status', 'read', ref, deadline)['state'], 'stale')
        self.assertEqual(self.db("SELECT detail FROM audit WHERE ref = ? AND kind = 'mail_stale'", ref),
                         [('send_proof_expired',)])

    def test_v4_10_denied_status_remains_audited_without_exposing_mail(self):
        ref = self.run_post('send', 'private', 'ready')['ref']
        self.assertEqual(self.run_post('denied', 'read', ref, ok=False), {'ok': False, 'error': 'mail_unavailable'})
        self.assertEqual(self.db("SELECT detail FROM audit WHERE ref = ? AND kind = 'mail_status_denied'", ref),
                         [('participant_binding',)])

    def test_v4_06_snapshot_rejects_writes_without_mutating_mail(self):
        ref = self.run_post('send', 'snapshot', 'ready')['ref']
        self.assertEqual(self.run_post('snapshot_write', ok=False), {'ok': False, 'error': 'sql_read_transaction'})
        self.assertEqual(self.db('SELECT state FROM mail WHERE ref = ?', ref), [('ready',)])
