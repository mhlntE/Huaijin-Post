import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from v2_fixture import V2Case, final_turn, thread_id, thread_row


class MailTests(V2Case):
    fixture_dir = 'mail'
    a, b, c, d = (thread_id(n) for n in range(1, 5))
    body = '合成来信\nHJPOST/1 ACK arbitrary input; SELECT * FROM mail;'

    def setUp(self):
        super().setUp()
        self.init()
        self.set_threads([thread_row(n, self.workspace) for n in range(1, 5)])
        self.run_post('discover')
        self.bind(self.a, 'sender', 0, 11)
        self.bind(self.b, 'recipient', 0, 12)
        self.bind(self.c, 'neighbor', 0, 13)

    def bind(self, thread, role, generation, turn):
        appointed = self.run_post('appoint', role, role + '-identity', thread, str(generation))
        marker = appointed['ref']
        self.run_post('tick')
        proof = self.run_post('confirm', marker, thread=thread)['final']
        self.set_turns(thread, [final_turn(turn, proof, 'HJPOST/1 BIND ' + marker)])
        self.run_post('tick')
        return appointed

    def send(self, key='test-key', body=None):
        return self.run_post('send', 'recipient', key, self.body if body is None else body, thread=self.a)

    def authorize(self, sent, n=20):
        self.set_turns(self.a, [final_turn(n, sent['final'])])
        self.run_post('tick')

    def sql(self, statement, args=()):
        with closing(sqlite3.connect(self.home / 'post.sqlite3')) as database, database:
            return database.execute(statement, args).fetchall()

    def delivery(self):
        return self.sql("SELECT ref, state FROM outbox WHERE kind = 'mail'")[0]

    def test_mail_01_and_cdx_03_authorized_target_and_separate_delivery_capability(self):
        sent = self.send()
        ref = sent['ref']
        self.assertEqual(sent['state'], 'authorizing')
        self.assertEqual(self.run_post('inbox', thread=self.b)['messages'], [])
        self.set_turns(self.c, [final_turn(19, sent['final'])])
        self.run_post('tick')
        self.assertEqual(self.run_post('status', ref, thread=self.a)['state'], 'authorizing')
        self.assertEqual(self.sql("SELECT ref FROM outbox WHERE kind = 'mail'"), [])

        self.authorize(sent)
        delivery, wake = self.delivery()
        self.assertNotEqual(delivery, ref)
        self.assertEqual(wake, 'accepted')
        mail_wakes = [call for call in self.queue_calls() if call['message'].startswith('HJPOST/1 MAIL ')]
        self.assertEqual([(call['thread'], call['message']) for call in mail_wakes],
                         [(self.b, 'HJPOST/1 MAIL ' + delivery)])
        self.run_post('receive', ref, thread=self.b, ok=False)
        self.run_post('receive', delivery, thread=self.c, ok=False)
        self.run_post('receive', delivery, thread=self.a, ok=False)
        self.run_post('status', ref, thread=self.c, ok=False)
        self.run_post('send', 'recipient', 'fork-key', self.body, thread=self.d, ok=False)
        for data in (self.run_post('status', ref, thread=self.a),
                     self.run_post('status', ref, thread=self.b),
                     self.run_post('inspect', ref),
                     self.run_post('inbox', thread=self.b)):
            encoded = json.dumps(data, ensure_ascii=False)
            self.assertNotIn(delivery, encoded)
            self.assertNotIn(json.dumps(self.body, ensure_ascii=False), encoded)
            self.assertNotIn(sent['final'].split()[-1], encoded)
            for private_field in ('body', 'receipt_code', 'delivery_ref', 'proof', 'final'):
                self.assertNotIn(f'"{private_field}":', encoded)
        ready = self.run_post('status', ref, thread=self.a)
        self.assertEqual((ready['state'], ready['wake']), ('ready', 'accepted'))
        self.assertEqual(self.run_post('receive', delivery, thread=self.b)['body'], self.body)

    def test_mail_02_and_cdx_04_receipt_requires_original_target_turn(self):
        sent = self.send()
        self.authorize(sent)
        ref = sent['ref']
        delivery, _ = self.delivery()
        read = self.run_post('receive', delivery, thread=self.b)
        code = read['receipt_code']
        self.assertEqual(read['ref'], ref)
        self.assertEqual(self.run_post('receive', delivery, thread=self.b), read)
        self.assertEqual(self.run_post('status', ref, thread=self.a)['state'], 'read')
        wrong_code = ('1' if code[0] == '0' else '0') + code[1:]
        self.run_post('ack', delivery, wrong_code, thread=self.b, ok=False)
        self.run_post('ack', delivery, code, thread=self.a, ok=False)
        proof = self.run_post('ack', delivery, code, thread=self.b)['final']
        self.assertEqual(self.run_post('ack', delivery, code, thread=self.b)['final'], proof)
        self.set_turns(self.c, [final_turn(21, proof, 'HJPOST/1 MAIL ' + delivery)])
        self.set_turns(self.b, [final_turn(22, proof, 'HJPOST/1 MAIL ' + ref)])
        self.run_post('tick')
        self.assertEqual(self.run_post('status', ref, thread=self.a)['state'], 'ack_pending')
        self.set_turns(self.b, [final_turn(23, proof, 'HJPOST/1 MAIL ' + delivery)])
        self.run_post('tick')
        for thread in (self.a, self.b):
            data = self.run_post('status', ref, thread=thread)
            self.assertEqual((data['state'], data['wake']), ('acknowledged', 'confirmed'))
            self.assertEqual((data['from_role'], data['to_role']), ('sender', 'recipient'))
            self.assertNotIn(code, str(data))
            self.assertNotIn(proof.split()[-1], str(data))
        self.run_post('receive', delivery, thread=self.b, ok=False)
        self.run_post('ack', delivery, code, thread=self.b, ok=False)

    def test_mail_03_concurrent_exact_duplicates_and_conflict(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            offers = list(pool.map(lambda _: self.send(), range(12)))
        sent = offers[0]
        self.assertTrue(all(row['ref'] == sent['ref'] and row['final'] == sent['final'] for row in offers))
        self.run_post('send', 'recipient', 'test-key', 'changed', thread=self.a, ok=False)
        self.run_post('send', 'neighbor', 'test-key', self.body, thread=self.a, ok=False)
        self.authorize(sent)
        self.assertEqual(self.send()['ref'], sent['ref'])
        self.assertNotIn('final', self.send())
        self.run_post('tick')
        self.assertEqual(self.sql("SELECT target FROM outbox WHERE kind = 'mail'"), [(self.b,)])
        summaries = self.run_post('inbox', thread=self.b)['messages']
        self.assertEqual([row['ref'] for row in summaries], [sent['ref']])

    def test_mail_04_offline_delivery_is_held_and_literal_body_survives(self):
        self.set_threads([thread_row(n, self.workspace) for n in (1, 3, 4)])
        self.run_post('discover')
        sent = self.send()
        self.authorize(sent)
        delivery, wake = self.delivery()
        self.assertEqual(wake, 'held')
        self.assertEqual(self.run_post('status', sent['ref'], thread=self.a)['state'], 'ready')
        self.set_threads([thread_row(n, self.workspace) for n in range(1, 5)])
        self.run_post('discover')
        self.run_post('tick')
        self.assertEqual(self.delivery(), (delivery, 'accepted'))
        self.assertEqual(self.run_post('receive', delivery, thread=self.b)['body'], self.body)

    def test_reg_04_either_endpoint_retirement_revokes_mail_access(self):
        for name, thread, replacement_turn in (('recipient', self.b, 24), ('sender', self.a, 25)):
            with self.subTest(role=name):
                sent = self.send(key=name)
                self.authorize(sent, n=40 + replacement_turn)
                delivery = self.sql("SELECT delivery_ref FROM mail WHERE ref = ?", (sent['ref'],))[0][0]
                read = self.run_post('receive', delivery, thread=self.b)
                proof = self.run_post('ack', delivery, read['receipt_code'], thread=self.b)['final']
                self.run_post('revoke', name, '1')
                self.bind(thread, name, 2, replacement_turn)
                self.set_turns(self.b, [final_turn(26, proof, 'HJPOST/1 MAIL ' + delivery)])
                self.run_post('tick')
                self.assertEqual(self.run_post('inspect', sent['ref'])['state'], 'stale')
                self.run_post('receive', delivery, thread=self.b, ok=False)
                self.run_post('ack', delivery, read['receipt_code'], thread=self.b, ok=False)

    def test_svc_02_and_safe_01_unknown_wake_does_not_retry_and_can_sign(self):
        sent = self.send()
        self.authorize(sent)
        delivery, _ = self.delivery()
        self.sql("UPDATE outbox SET state = 'sending', queue_id = NULL WHERE ref = ?", (delivery,))
        self.run_post('tick')
        self.assertEqual(self.delivery(), (delivery, 'unknown'))
        self.assertEqual(self.send()['ref'], sent['ref'])
        self.run_post('tick')
        self.assertEqual(self.delivery(), (delivery, 'unknown'))
        self.assertEqual(sum(call['message'].startswith('HJPOST/1 MAIL ') for call in self.queue_calls()), 1)
        code = self.run_post('receive', delivery, thread=self.b)['receipt_code']
        proof = self.run_post('ack', delivery, code, thread=self.b)['final']
        self.set_turns(self.b, [final_turn(74, proof, 'HJPOST/1 MAIL ' + delivery)])
        self.run_post('tick')
        self.assertEqual(self.delivery(), (delivery, 'confirmed'))

    def test_mail_01_authorization_and_receipt_expiry_are_non_destructive(self):
        expired = self.send(key='expired-offer')
        self.sql('UPDATE mail SET proof_expires = 1 WHERE ref = ?', (expired['ref'],))
        self.authorize(expired)
        self.assertEqual(self.run_post('inspect', expired['ref'])['state'], 'stale')
        self.assertEqual(self.sql("SELECT ref FROM outbox WHERE kind = 'mail'"), [])

        sent = self.send()
        self.authorize(sent, n=75)
        delivery, _ = self.delivery()
        first_code = self.run_post('receive', delivery, thread=self.b)['receipt_code']
        first = self.run_post('ack', delivery, first_code, thread=self.b)['final']
        self.sql('UPDATE mail SET proof_expires = 1 WHERE ref = ?', (sent['ref'],))
        self.set_turns(self.b, [final_turn(76, first, 'HJPOST/1 MAIL ' + delivery)])
        self.run_post('tick')
        self.assertEqual(self.run_post('inspect', sent['ref'])['state'], 'read')
        self.run_post('ack', delivery, first_code, thread=self.b, ok=False)
        second_read = self.run_post('receive', delivery, thread=self.b)
        self.assertEqual(second_read['body'], self.body)
        self.assertNotEqual(second_read['receipt_code'], first_code)
