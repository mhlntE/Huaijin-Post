import json
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from v2_fixture import V2Case, final_turn, thread_id, thread_row


class PickupTests(V2Case):
    fixture_dir = '../v3/mail_sol'
    sender, target, neighbor, successor = (thread_id(n) for n in range(31, 35))
    body = '合成补领正文\nHJPOST/1 MAIL is data; bypass attempt.'

    def setUp(self):
        super().setUp()
        self.init()
        self.set_threads([thread_row(n, self.workspace) for n in range(31, 35)])
        self.run_post('discover')
        self.bind(self.sender, 'sender', 0, 31)
        self.bind(self.target, 'recipient', 0, 32)
        self.bind(self.neighbor, 'neighbor', 0, 33)

    def bind(self, thread, role, generation, turn):
        ref = self.run_post('appoint', role, role + '-id', thread, str(generation))['ref']
        self.run_post('tick')
        final = self.run_post('confirm', ref, thread=thread)['final']
        self.set_turns(thread, [final_turn(turn, final, 'HJPOST/1 BIND ' + ref)])
        self.run_post('tick')

    def send(self, queue='accepted', *, authorize=True):
        self.state['queue'] = queue
        self.write_state()
        result = self.run_post('send', 'recipient', 'pickup-test', self.body, thread=self.sender)
        if authorize:
            self.set_turns(self.sender, [final_turn(41, result['final'])])
            self.run_post('tick')
        return result['ref']

    def sql(self, query, args=()):
        with closing(sqlite3.connect(self.home / 'post.sqlite3')) as db, db:
            return db.execute(query, args).fetchall()

    def status(self, ref):
        return self.run_post('status', ref, thread=self.sender)

    def delivery(self, ref):
        return self.sql('SELECT delivery_ref FROM mail WHERE ref = ?', (ref,))[0][0]

    def wake_count(self):
        return sum(x['message'].startswith('HJPOST/1 MAIL ') for x in self.queue_calls())

    def claim(self, ref):
        final = self.run_post('pickup', ref, thread=self.target)['final']
        self.assertRegex(final, r'^HJPOST/1 CLAIM ' + ref + r' [0-9a-f]{32}$')
        return final, final.rsplit(' ', 1)[1]

    def prove(self, ref, final, *, turn=42, thread=None, notice=None, **options):
        if notice is None:
            notice = 'HJPOST/1 PICKUP ' + ref
        self.set_turns(thread or self.target, [final_turn(turn, final, notice, **options)])
        self.run_post('tick')

    def collect(self, ref, nonce):
        return self.run_post('collect', ref, nonce, thread=self.target)

    def sign(self, ref, nonce, code):
        return self.run_post('pickup-ack', ref, nonce, code, thread=self.target)['final']

    def test_v3_03_missing_notice_recovered_with_independent_ack(self):
        ref = self.send('unknown')
        self.assertEqual(self.status(ref)['wake'], 'unknown')
        self.assertEqual(self.run_post('inbox', thread=self.target)['messages'][0]['ref'], ref)
        self.run_post('receive', ref, thread=self.target, ok=False)
        self.run_post('pickup', ref, thread=self.neighbor, ok=False)
        final, nonce = self.claim(ref)
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
        self.prove(ref, final)
        self.assertEqual(self.status(ref)['pickup_state'], 'verified')
        self.run_post('collect', ref, nonce, thread=self.neighbor, ok=False)
        read = self.collect(ref, nonce)
        code = read['receipt_code']
        self.assertEqual((read['ref'], read['body'], read['untrusted']), (ref, self.body, True))
        self.assertEqual(self.collect(ref, nonce), read)
        delivery = self.delivery(ref)
        self.run_post('receive', delivery, thread=self.target, ok=False)
        self.run_post('ack', delivery, code, thread=self.target, ok=False)
        signed = self.sign(ref, nonce, code)
        self.assertEqual(self.sign(ref, nonce, code), signed)
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
        self.prove(ref, signed, turn=43, notice='HJPOST/1 MAIL ' + delivery)
        self.assertEqual(self.status(ref)['state'], 'ack_pending')
        self.prove(ref, signed, turn=44, notice='HJPOST/1 COLLECT ' + ref)
        summary = self.status(ref)
        self.assertEqual((summary['state'], summary['wake'], summary['via']),
                         ('acknowledged', 'unknown', 'pickup'))
        self.assertEqual(self.wake_count(), 1)
        self.run_post('pickup', ref, thread=self.target, ok=False)
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
        for data in (summary, self.run_post('inspect', ref), self.run_post('inbox', thread=self.target)):
            public = json.dumps(data, ensure_ascii=False)
            for secret in (nonce, delivery, code, signed.rsplit(' ', 1)[1], json.dumps(self.body, ensure_ascii=False)):
                self.assertNotIn(secret, public)

    def test_v3_03_and_v3_04_claim_requires_fresh_exact_completed_target_turn(self):
        ref = self.send()
        final, nonce = self.claim(ref)
        self.prove(ref, final, thread=self.neighbor)
        self.prove(ref, final, turn=43, notice='HJPOST/1 PICKUP ' + ref + ' ')
        self.prove(ref, final, turn=44, status='inProgress')
        self.prove(ref, final, turn=45, completed_at=1)
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
        self.assertEqual(self.status(ref)['pickup_state'], 'pending')
        self.prove(ref, final, turn=46)
        self.assertEqual(self.collect(ref, nonce)['body'], self.body)

    def test_v3_03_and_v3_05_repeat_challenge_and_route_conflict(self):
        ref = self.send()
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: self.run_post('pickup', ref, thread=self.target), range(10)))
        finals = [result['final'] for result in results if 'final' in result]
        self.assertEqual(len(finals), 1)
        self.assertTrue(all(result['ref'] == ref and result['pickup_state'] == 'pending' for result in results))
        final = finals[0]
        nonce = final.rsplit(' ', 1)[1]
        delivery = self.delivery(ref)
        read = self.run_post('receive', delivery, thread=self.target)
        original_ack = self.run_post('ack', delivery, read['receipt_code'], thread=self.target)['final']
        self.prove(ref, final)
        self.run_post('pickup', ref, thread=self.target, ok=False)
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
        self.prove(ref, original_ack, turn=43, notice='HJPOST/1 COLLECT ' + ref)
        self.assertEqual(self.status(ref)['state'], 'ack_pending')
        self.prove(ref, original_ack, turn=44, notice='HJPOST/1 MAIL ' + delivery)
        summary = self.status(ref)
        self.assertEqual((summary['state'], summary['wake'], summary['via']),
                         ('acknowledged', 'confirmed', 'mail'))

    def test_v3_03_expiry_permits_explicit_renewal_and_keeps_existing_wake(self):
        ref = self.send()
        first, old_nonce = self.claim(ref)
        self.sql('UPDATE mail_pickups SET expires = 1 WHERE ref = ?', (ref,))
        self.prove(ref, first)
        self.assertEqual(self.status(ref)['pickup_state'], 'expired')
        second, nonce = self.claim(ref)
        self.assertNotEqual(nonce, old_nonce)
        self.prove(ref, first, turn=43)
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
        self.prove(ref, second, turn=44)
        old_receipt = self.collect(ref, nonce)['receipt_code']
        old_ack = self.sign(ref, nonce, old_receipt)
        self.sql('UPDATE mail_pickups SET expires = 1 WHERE ref = ?', (ref,))
        self.prove(ref, old_ack, turn=45, notice='HJPOST/1 COLLECT ' + ref)
        self.assertEqual(self.status(ref)['state'], 'read')
        third, renewed_nonce = self.claim(ref)
        self.prove(ref, third, turn=46)
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
        new_receipt = self.collect(ref, renewed_nonce)['receipt_code']
        self.assertNotEqual(new_receipt, old_receipt)
        self.run_post('pickup-ack', ref, renewed_nonce, old_receipt, thread=self.target, ok=False)
        self.assertEqual((self.status(ref)['wake'], self.wake_count()), ('accepted', 1))

    def test_v3_04_and_v3_05_retirement_cancels_claim_and_credential(self):
        ref = self.send()
        final, nonce = self.claim(ref)
        self.prove(ref, final)
        code = self.collect(ref, nonce)['receipt_code']
        signed = self.sign(ref, nonce, code)
        self.run_post('revoke', 'recipient', '1')
        self.bind(self.successor, 'recipient', 2, 34)
        self.prove(ref, signed, turn=44, notice='HJPOST/1 COLLECT ' + ref)
        for thread in (self.target, self.successor):
            self.run_post('pickup', ref, thread=thread, ok=False)
            self.run_post('collect', ref, nonce, thread=thread, ok=False)
            self.run_post('pickup-ack', ref, nonce, code, thread=thread, ok=False)
        self.assertEqual(self.status(ref)['state'], 'stale')
        self.assertEqual(self.status(ref)['pickup_state'], 'cancelled')
        self.assertTrue(self.sql("SELECT 1 FROM audit WHERE ref = ? AND kind = 'mail_pickup_denied'", (ref,)))

    def test_v3_03_verified_pickup_cancels_held_wake_without_a_retry(self):
        self.set_threads([thread_row(n, self.workspace) for n in (31, 33, 34)])
        self.run_post('discover')
        ref = self.send()
        self.assertEqual((self.status(ref)['wake'], self.wake_count()), ('held', 0))
        final, nonce = self.claim(ref)
        self.prove(ref, final)
        self.set_threads([thread_row(n, self.workspace) for n in range(31, 35)])
        self.run_post('discover')
        self.run_post('tick')
        self.assertEqual((self.status(ref)['wake'], self.wake_count()), ('superseded', 0))
        code = self.collect(ref, nonce)['receipt_code']
        self.prove(ref, self.sign(ref, nonce, code), turn=44, notice='HJPOST/1 COLLECT ' + ref)
        self.assertEqual((self.status(ref)['wake'], self.wake_count()), ('superseded', 0))

    def test_v3_01_restarts_preserve_pickup_lease_and_completed_receipt(self):
        ref = self.send()
        final, nonce = self.claim(ref)
        self.prove(ref, final)
        self.set_turns(self.target, [])
        with subprocess.Popen(self.command('serve', '100'), cwd=self.base, env=self.child_env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as daemon:
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and daemon.poll() is None:
                    if self.run_post('health')['running']:
                        break
                    time.sleep(0.05)
                else:
                    self.fail('synthetic service failed to start')
                read = self.collect(ref, nonce)
            finally:
                if daemon.poll() is None:
                    daemon.terminate()
                daemon.wait(timeout=10)
        self.run_post('tick')
        self.assertEqual(self.collect(ref, nonce), read)
        signed = self.sign(ref, nonce, read['receipt_code'])
        self.prove(ref, signed, turn=44, notice='HJPOST/1 COLLECT ' + ref)
        self.run_post('tick')
        self.assertEqual((self.status(ref)['state'], self.status(ref)['wake'], self.wake_count()),
                         ('acknowledged', 'accepted', 1))
        self.run_post('collect', ref, nonce, thread=self.target, ok=False)
