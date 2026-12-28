import sqlite3
from contextlib import closing

from v2_fixture import V2Case, final_turn, thread_id, thread_row


class RegistryTests(V2Case):
    fixture_dir = "identity"

    def setUp(self):
        super().setUp()
        self.init()
        self.discover_threads(1, 2, 3)

    def discover_threads(self, *numbers):
        self.set_threads([thread_row(n, self.workspace) for n in numbers])
        self.run_post("discover")

    def appointment(self, role, identity, number, generation=None):
        arguments = ["appoint", role, identity, thread_id(number)]
        if generation is not None:
            arguments.append(str(generation))
        return self.run_post(*arguments)

    def outbox_state(self, ref):
        with closing(sqlite3.connect(self.home / "post.sqlite3")) as database:
            return database.execute("SELECT state FROM outbox WHERE ref = ?", (ref,)).fetchone()[0]

    def challenge(self, appointment):
        self.run_post("tick")
        ref, target = appointment["ref"], appointment["thread_id"]
        return self.run_post("confirm", ref, thread=target)["final"]

    def put_final(self, appointment, number, final, notice=None):
        if notice is None:
            notice = f'HJPOST/1 BIND {appointment["ref"]}'
        self.set_turns(thread_id(number), [final_turn(number, final, notice)])

    def activate(self, role, identity, number, generation=None):
        appointment = self.appointment(role, identity, number, generation)
        final = self.challenge(appointment)
        self.put_final(appointment, number, final)
        self.run_post("tick")
        self.assertEqual(self.outbox_state(appointment["ref"]), "confirmed")
        return appointment

    def test_reg01_roster_keeps_known_threads_and_tracks_complete_snapshot(self):
        self.discover_threads(*range(1, 13))
        roster = self.run_post("roster")["threads"]
        self.assertEqual({row["thread_id"] for row in roster}, {thread_id(n) for n in range(1, 13)})
        self.assertTrue(all(row["present"] for row in roster))
        self.discover_threads(1, 2)
        roster = self.run_post("roster")["threads"]
        present = {row["thread_id"] for row in roster if row["present"]}
        self.assertEqual(present, {thread_id(1), thread_id(2)})
        self.assertEqual(len(roster), 12)
        self.run_post("appoint", "dispatch", "candidate", thread_id(12), ok=False)
        self.assertEqual(self.run_post("bindings")["bindings"], [])

    def test_reg02_reg03_requires_operator_target_notice_and_exact_final(self):
        target, fork = thread_id(1), thread_id(2)
        self.run_post("appoint", "dispatch", "candidate", target, thread=target, ok=False)
        self.run_post("whoami", thread=target, ok=False)
        self.run_post("whoami", thread=fork, ok=False)
        pending = self.appointment("dispatch", "candidate", 1)
        ref = pending["ref"]
        self.assertEqual((pending["state"], pending["generation"]), ("pending", 1))
        self.run_post("confirm", ref, thread=target, ok=False)
        challenge = self.challenge(pending)
        self.assertRegex(challenge, rf"^HJPOST/1 BOUND {ref} [0-9a-f]{{32}}$")
        self.assertEqual(self.run_post("confirm", ref, thread=target)["final"], challenge)
        self.run_post("confirm", ref, thread=fork, ok=False)
        self.put_final(pending, 1, f"{challenge} added text")
        self.put_final(pending, 2, challenge)
        self.run_post("tick")
        self.run_post("whoami", thread=target, ok=False)

        self.put_final(pending, 1, challenge, f"HJPOST/1 BIND {'f' * 32}")
        self.run_post("tick")
        self.run_post("whoami", thread=target, ok=False)

        self.put_final(pending, 1, challenge)
        self.run_post("tick")
        active = self.run_post("whoami", thread=target)
        self.assertEqual(
            (active["role"], active["identity"], active["thread_id"], active["generation"]),
            ("dispatch", "candidate", target, 1),
        )
        self.assertEqual(active["authorization_source"], "local_operator")
        self.assertEqual(self.outbox_state(ref), "confirmed")
        self.run_post("whoami", thread=fork, ok=False)
        self.run_post("confirm", ref, thread=target, ok=False)
        self.assertNotIn(challenge.rsplit(" ", 1)[1], str(self.run_post("bindings")))

    def test_reg04_switch_rejects_stale_generation_and_preserves_history(self):
        incumbent = self.activate("dispatch", "first", 1)
        first_generation = incumbent["generation"]
        intermediate = self.appointment("dispatch", "second", 2, first_generation)
        obsolete_final = self.challenge(intermediate)
        self.assertEqual(self.run_post("whoami", thread=thread_id(1))["generation"], first_generation)
        self.run_post("whoami", thread=thread_id(2), ok=False)
        self.run_post("appoint", "dispatch", "third", thread_id(3), str(first_generation), ok=False)

        replacement = self.appointment("dispatch", "third", 3, intermediate["generation"])
        self.assertEqual(replacement["generation"], first_generation + 2)
        self.put_final(intermediate, 2, obsolete_final)
        replacement_final = self.challenge(replacement)
        self.assertEqual(self.outbox_state(intermediate["ref"]), "superseded")
        self.run_post("whoami", thread=thread_id(2), ok=False)
        self.assertEqual(self.run_post("whoami", thread=thread_id(1))["generation"], first_generation)

        self.put_final(replacement, 3, replacement_final)
        self.run_post("tick")
        self.assertEqual(
            self.run_post("whoami", thread=thread_id(3))["generation"], replacement["generation"]
        )
        self.run_post("whoami", thread=thread_id(1), ok=False)
        self.run_post("revoke", "dispatch", str(first_generation), ok=False)
        withdrawn = self.run_post("revoke", "dispatch", str(replacement["generation"]))
        self.assertEqual(withdrawn["generation"], replacement["generation"] + 1)
        self.run_post("whoami", thread=thread_id(3), ok=False)
        old = self.run_post("bindings")["history"]
        self.assertEqual({row["ref"] for row in old}, {incumbent["ref"], intermediate["ref"], replacement["ref"]})
        next_appointment = self.appointment("dispatch", "first", 1, withdrawn["generation"])
        self.assertEqual(next_appointment["generation"], withdrawn["generation"] + 1)

    def test_reg04_pending_and_active_reserve_thread_and_identity_across_roles(self):
        pending = self.appointment("lighthouse", "singleton", 1)
        for identity, number in (("different", 1), ("singleton", 2)):
            self.run_post("appoint", "dispatch", identity, thread_id(number), ok=False)
        final = self.challenge(pending)
        self.put_final(pending, 1, final)
        self.run_post("tick")
        for identity, number in (("different", 1), ("singleton", 2)):
            self.run_post("appoint", "dispatch", identity, thread_id(number), ok=False)
        unrelated = self.activate("dispatch", "separate", 2)
        self.assertEqual(self.run_post("whoami", thread=thread_id(2))["ref"], unrelated["ref"])

    def test_reg04_revoke_cancels_unattempted_binding(self):
        pending = self.appointment("dispatch", "candidate", 1)
        self.assertEqual(self.outbox_state(pending["ref"]), "queued_local")
        self.run_post("revoke", "dispatch", str(pending["generation"]))
        self.run_post("tick")
        self.assertEqual(self.outbox_state(pending["ref"]), "superseded")
        self.run_post("confirm", pending["ref"], thread=thread_id(1), ok=False)
        self.run_post("whoami", thread=thread_id(1), ok=False)

    def test_reg04_absence_pauses_new_wake_without_revoking_active_binding(self):
        incumbent = self.activate("dispatch", "first", 1)
        pending = self.appointment("dispatch", "second", 2, incumbent["generation"])
        self.discover_threads(3)
        self.run_post("tick")
        self.assertEqual(self.outbox_state(pending["ref"]), "held")
        self.assertEqual(self.run_post("whoami", thread=thread_id(1))["generation"], 1)
        self.run_post("confirm", pending["ref"], thread=thread_id(2), ok=False)
        self.discover_threads(2, 3)
        final = self.challenge(pending)
        self.put_final(pending, 2, final)
        self.run_post("tick")
        self.assertEqual(self.run_post("whoami", thread=thread_id(2))["generation"], 2)
