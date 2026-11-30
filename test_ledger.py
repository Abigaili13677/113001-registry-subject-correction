"""登记、更正、出示与接收方核对的行为测试。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from training_ledger import (
    Conflict,
    Disputed,
    Ledger,
    NotFound,
    ValidationError,
)


RECORDS = Path(__file__).parent / 'records'


def seed_ledger():
    return Ledger.from_directory(RECORDS)


def write_directory(root, subjects, registrations, statements):
    root = Path(root)
    (root / 'subjects.json').write_text(json.dumps(subjects, ensure_ascii=False), encoding='utf-8')
    (root / 'registrations.json').write_text(
        json.dumps(registrations, ensure_ascii=False), encoding='utf-8'
    )
    (root / 'statements.json').write_text(
        json.dumps(statements, ensure_ascii=False), encoding='utf-8'
    )
    return root


class SeedTests(unittest.TestCase):
    def test_reads_all_sources(self):
        ledger = seed_ledger()
        self.assertEqual(ledger.now, 23)
        inventory = ledger.verifier().sources()
        self.assertEqual(
            [item['id'] for item in inventory['registrations']],
            ['enrol-a', 'enrol-u', 'enrol-v'],
        )
        self.assertEqual(
            [item['id'] for item in inventory['statements']],
            ['proof-old', 'request-pending', 'prior-independent'],
        )

    def test_dispute_marks_only_disputed_registration(self):
        verifier = seed_ledger().verifier()
        self.assertTrue(verifier.registration('enrol-u')['disputed'])
        self.assertEqual(verifier.registration('enrol-u')['suggested'], ['p9'])
        self.assertFalse(verifier.registration('enrol-v')['disputed'])
        self.assertEqual(verifier.registration('enrol-v')['owner'], 'p7')

    def test_provenance_links_binding(self):
        provenance = seed_ledger().verifier().provenance('enrol-u')
        self.assertEqual(provenance['binding']['id'], 'bind-b')
        self.assertEqual([item['id'] for item in provenance['disputes']], ['dispute-b'])

    def test_station_only_uses_own_numbers(self):
        station = seed_ledger().station('station-a')
        self.assertEqual([item['id'] for item in station.registrations()], ['enrol-a'])
        with self.assertRaises(NotFound):
            station.registration('enrol-u')
        with self.assertRaises(NotFound):
            station.statement('proof-old')
        with self.assertRaises(NotFound):
            station.file_correction('enrol-u', 'p9')

    def test_station_view_hides_people(self):
        station = seed_ledger().station('station-b')
        for item in station.bindings():
            self.assertNotIn('person', item)
        for item in station.registrations():
            self.assertNotIn('owner', item)
        for item in station.statements():
            self.assertNotIn('release_by', item)
        self.assertFalse(hasattr(station, 'confirm_correction'))

    def test_station_can_file_but_verifier_confirms(self):
        ledger = seed_ledger()
        station = ledger.station('station-b')
        filed = station.file_correction('enrol-v', 'p8', note='来件核对', at=24)
        self.assertEqual(filed['status'], 'filed')
        self.assertNotIn('from_person', filed)
        self.assertEqual(station.registration('enrol-v')['correction_pending'], True)
        self.assertEqual(
            [item['id'] for item in ledger.verifier().pending()['corrections']], [filed['id']]
        )
        confirmed = ledger.verifier().confirm_correction(filed['id'], at=25)
        self.assertEqual(confirmed['status'], 'confirmed')
        self.assertEqual(ledger.verifier().registration('enrol-v')['owner'], 'p8')

    def test_station_relations_not_readable_by_other_station(self):
        station = seed_ledger().station('station-a')
        with self.assertRaises(NotFound):
            station.registration('enrol-u')
        self.assertEqual([item['alias'] for item in station.bindings()], ['A22'])


class CorrectionTests(unittest.TestCase):
    def test_confirming_dispute_moves_one_registration_only(self):
        ledger = seed_ledger()
        verifier = ledger.verifier()
        correction = verifier.confirm_dispute('dispute-b', at=24)
        self.assertEqual(correction['status'], 'confirmed')
        self.assertEqual(correction['registration'], 'enrol-u')
        self.assertEqual(correction['from_person'], 'p7')
        self.assertEqual(correction['to_person'], 'p9')
        self.assertEqual(verifier.registration('enrol-u')['owner'], 'p9')
        self.assertFalse(verifier.registration('enrol-u')['disputed'])
        # 同一本地号下的另一门课仍归原人。
        self.assertEqual(verifier.registration('enrol-v')['owner'], 'p7')
        self.assertFalse(verifier.registration('enrol-v')['disputed'])

    def test_other_registration_still_processed(self):
        ledger = seed_ledger()
        p7 = ledger.person('p7')
        statement = p7.present('enrol-a', 'co-op-2', at=24)
        self.assertTrue(statement['current'])
        self.assertEqual(p7.claim('enrol-a', at=24)['status'], 'active')

    def test_pending_presentation_blocked_then_voided(self):
        ledger = seed_ledger()
        p7 = ledger.person('p7')
        self.assertEqual(p7.statement('request-pending')['status'], 'requested')
        with self.assertRaises(Disputed):
            p7.complete('request-pending', at=24)
        with self.assertRaises(Disputed):
            p7.present('enrol-u', 'co-op-3', at=24)
        ledger.verifier().confirm_dispute('dispute-b', at=25)
        self.assertEqual(ledger.verifier().statement('request-pending')['status'], 'void')

    def test_confirmed_owner_cannot_reuse_request(self):
        ledger = seed_ledger()
        ledger.verifier().confirm_dispute('dispute-b', at=24)
        with self.assertRaises(NotFound):
            ledger.person('p9').complete('request-pending', at=25)
        # 新的申请可以正常办结。
        fresh = ledger.person('p9').present('enrol-u', 'co-op-3', at=25)
        self.assertEqual(fresh['course'], 'equipment')
        self.assertTrue(fresh['current'])

    def test_original_owner_loses_access_but_keeps_other_course(self):
        ledger = seed_ledger()
        ledger.verifier().confirm_dispute('dispute-b', at=24)
        p7 = ledger.person('p7')
        with self.assertRaises(NotFound):
            p7.registration('enrol-u')
        self.assertIn('enrol-v', [item['id'] for item in p7.registrations()])
        with self.assertRaises(NotFound):
            p7.claim('enrol-u', at=25)

    def test_cannot_file_duplicate_open_correction(self):
        ledger = seed_ledger()
        verifier = ledger.verifier()
        filed = verifier.file_correction('enrol-v', 'p8', at=24)
        with self.assertRaises(Conflict):
            verifier.file_correction('enrol-v', 'p8', at=24)
        verifier.confirm_correction(filed['id'], at=25)
        # 已经确认到同一人，不能重复更正。
        with self.assertRaises(Conflict):
            verifier.file_correction('enrol-v', 'p8', at=26)

    def test_rejected_correction_leaves_owner(self):
        ledger = seed_ledger()
        verifier = ledger.verifier()
        filed = verifier.file_correction('enrol-v', 'p8', at=24)
        rejected = verifier.reject_correction(filed['id'], reason='来源不一致', at=25)
        self.assertEqual(rejected['status'], 'rejected')
        self.assertEqual(verifier.registration('enrol-v')['owner'], 'p7')
        self.assertFalse(verifier.registration('enrol-v')['disputed'])

    def test_rejected_dispute_keeps_owner_and_pending_request(self):
        ledger = seed_ledger()
        verifier = ledger.verifier()
        result = verifier.reject_dispute('dispute-b', reason='来源不符', at=24)
        self.assertEqual(result['status'], 'rejected')
        self.assertFalse(verifier.registration('enrol-u')['disputed'])
        self.assertEqual(verifier.registration('enrol-u')['owner'], 'p7')
        # 申请仍属原人，可以继续办结。
        p7 = ledger.person('p7')
        self.assertEqual(p7.complete('request-pending', at=25)['status'], 'issued')
        self.assertEqual(p7.claim('enrol-u', at=25)['status'], 'active')

    def test_claim_revoked_on_correction(self):
        ledger = seed_ledger()
        p7 = ledger.person('p7')
        claim = p7.claim('enrol-v', at=24)
        self.assertEqual(claim['status'], 'active')
        correction = ledger.verifier().file_correction('enrol-v', 'p8', at=25)
        ledger.verifier().confirm_correction(correction['id'], at=26)
        self.assertEqual(
            ledger.verifier().claims(registration='enrol-v')[0]['status'], 'revoked'
        )
        self.assertEqual(ledger.person('p8').claim('enrol-v', at=26)['status'], 'active')


class StatementTests(unittest.TestCase):
    def test_existing_proofs_keep_released_scope(self):
        ledger = seed_ledger()
        verifier = ledger.verifier()
        before = verifier.statement('proof-old')
        ledger.verifier().confirm_dispute('dispute-b', at=24)
        after = verifier.statement('proof-old')
        self.assertEqual(after['course'], before['course'])
        self.assertEqual(after['result'], before['result'])
        self.assertEqual(after['issued_at'], before['issued_at'])
        self.assertEqual(after['release_by'], 'p7')
        self.assertTrue(after['needs_correction'])
        self.assertFalse(after['current'])
        self.assertEqual(after['invalid_reason'], 'needs-correction')

    def test_independent_proof_untouched(self):
        ledger = seed_ledger()
        ledger.verifier().confirm_dispute('dispute-b', at=24)
        proof = ledger.verifier().statement('prior-independent')
        self.assertTrue(proof['current'])
        self.assertFalse(proof['needs_correction'])

    def test_replacement_links_original_and_clears_on_receipt(self):
        ledger = seed_ledger()
        ledger.verifier().confirm_dispute('dispute-b', at=24)
        p9 = ledger.person('p9')
        replacement = p9.present('enrol-u', 'co-op-2', at=25)
        self.assertEqual(replacement['corrects'], ['proof-old'])
        original = ledger.verifier().statement('proof-old')
        self.assertEqual(original['superseded_by'], replacement['id'])
        self.assertEqual(original['remediation'], 'replaced')
        # 尚未签收，原证明仍待补正，接收方看到的历史范围不变。
        self.assertTrue(original['needs_correction'])
        recipient = ledger.recipient('co-op-2')
        held = recipient.verify('proof-old', at=25)
        self.assertTrue(held['needs_correction'])
        self.assertEqual(held['course'], 'equipment')

        recipient.receive(replacement['id'], at=26)
        original = ledger.verifier().statement('proof-old')
        self.assertFalse(original['needs_correction'])
        self.assertFalse(original['current'])

    def test_recipient_only_sees_held_items(self):
        ledger = seed_ledger()
        recipient = ledger.recipient('co-op-2')
        self.assertEqual(
            [item['statement'] for item in recipient.held(at=23)],
            ['proof-old', 'prior-independent'],
        )
        with self.assertRaises(NotFound):
            ledger.recipient('co-op-3').verify('proof-old', at=23)
        with self.assertRaises(NotFound):
            ledger.recipient('co-op-2').verify('request-pending', at=23)

    def test_recipient_verification_has_no_relations(self):
        ledger = seed_ledger()
        verified = ledger.recipient('co-op-2').verify('proof-old', at=23)
        self.assertEqual(
            set(verified),
            {
                'statement',
                'audience',
                'course',
                'result',
                'issued_at',
                'received_at',
                'valid_until',
                'status',
                'current',
                'needs_correction',
                'replacement',
                'invalid_reason',
            },
        )
        text = json.dumps(verified, ensure_ascii=False)
        for hidden in ('p7', 'p9', 'station-a', 'station-b', 'B81', 'A22', 'enrol-u'):
            self.assertNotIn(hidden, text)

    def test_awaiting_replacement_listed_to_recipient(self):
        ledger = seed_ledger()
        ledger.verifier().confirm_dispute('dispute-b', at=24)
        pending = ledger.recipient('co-op-2').remediation(at=24)
        self.assertEqual([item['statement'] for item in pending['pending']], ['proof-old'])
        replacement = ledger.person('p9').present('enrol-u', 'co-op-2', at=25)
        pending = ledger.recipient('co-op-2').remediation(at=25)
        self.assertEqual([item['statement'] for item in pending['supplied']], [replacement['id']])

    def test_trace_original_and_replacement(self):
        ledger = seed_ledger()
        ledger.verifier().confirm_dispute('dispute-b', at=24)
        replacement = ledger.person('p9').present('enrol-u', 'co-op-2', at=25)
        trace = ledger.verifier().trace('proof-old')
        self.assertEqual(trace['root']['id'], 'proof-old')
        self.assertEqual(
            [item['id'] for item in trace['chain']], ['proof-old', replacement['id']]
        )
        self.assertEqual(
            [item['id'] for item in trace['corrections']], ['corr-1']
        )
        reverse = ledger.verifier().trace(replacement['id'])
        self.assertEqual(reverse['root']['id'], 'proof-old')

    def test_person_cannot_present_other_person_registration(self):
        ledger = seed_ledger()
        with self.assertRaises(NotFound):
            ledger.person('p8').present('enrol-a', 'co-op-2', at=24)

    def test_cancel_pending_request(self):
        ledger = seed_ledger()
        p7 = ledger.person('p7')
        cancelled = p7.cancel('request-pending', at=24)
        self.assertEqual(cancelled['status'], 'cancelled')
        with self.assertRaises(Conflict):
            p7.complete('request-pending', at=24)


class ValidationTests(unittest.TestCase):
    def test_missing_directory(self):
        with self.assertRaises(ValidationError):
            Ledger.from_directory(RECORDS / 'missing')

    def test_duplicate_ids(self):
        with TemporaryDirectory() as root:
            write_directory(
                root,
                [{'id': 'x', 'site': 's', 'alias': 'a', 'verified': 'p', 'at': 1}] * 2,
                [],
                [],
            )
            with self.assertRaises(ValidationError):
                Ledger.from_directory(root)

    def test_statement_unknown_registration(self):
        with TemporaryDirectory() as root:
            write_directory(
                root,
                [],
                [{'id': 'r', 'site': 's', 'alias': 'a', 'course': 'c', 'result': 'complete'}],
                [{'id': 's1', 'audience': 'x', 'release_by': 'p', 'registration': 'nope',
                  'issued_at': 1}],
            )
            with self.assertRaises(ValidationError):
                Ledger.from_directory(root)

    def test_received_before_issued(self):
        with TemporaryDirectory() as root:
            write_directory(
                root,
                [],
                [{'id': 'r', 'site': 's', 'alias': 'a', 'course': 'c', 'result': 'complete'}],
                [{'id': 's1', 'audience': 'x', 'release_by': 'p', 'registration': 'r',
                  'issued_at': 5, 'received_at': 4}],
            )
            with self.assertRaises(ValidationError):
                Ledger.from_directory(root)

    def test_negative_time(self):
        with TemporaryDirectory() as root:
            write_directory(
                root,
                [{'id': 'b', 'site': 's', 'alias': 'a', 'verified': 'p', 'at': -1}],
                [],
                [],
            )
            with self.assertRaises(ValidationError):
                Ledger.from_directory(root)


class PersistenceTests(unittest.TestCase):
    def test_save_and_load_keeps_progress(self):
        with TemporaryDirectory() as root:
            ledger = seed_ledger()
            ledger.verifier().confirm_dispute('dispute-b', at=24)
            replacement = ledger.person('p9').present('enrol-u', 'co-op-2', at=25)
            ledger.person('p7').claim('enrol-a', at=25)
            state = Path(root) / 'state.json'
            ledger.save(state)

            restored = Ledger.load(state, RECORDS)
            verifier = restored.verifier()
            self.assertEqual(restored.now, 25)
            self.assertEqual(verifier.registration('enrol-u')['owner'], 'p9')
            self.assertTrue(verifier.statement('proof-old')['needs_correction'])
            self.assertEqual(
                verifier.statement('proof-old')['superseded_by'], replacement['id']
            )
            self.assertEqual(
                [item['registration'] for item in verifier.claims(status='active')],
                ['enrol-a'],
            )
            # 恢复后新编号不会与已有编号冲突。
            fresh = restored.person('p9').present('enrol-u', 'co-op-3', at=26)
            self.assertNotEqual(fresh['id'], replacement['id'])

    def test_load_rejects_mismatched_sources(self):
        with TemporaryDirectory() as root:
            ledger = seed_ledger()
            state = Path(root) / 'state.json'
            ledger.save(state)
            payload = json.loads(state.read_text(encoding='utf-8'))
            payload['registrations'][0]['id'] = 'not-in-records'
            state.write_text(json.dumps(payload), encoding='utf-8')
            with self.assertRaises(ValidationError):
                Ledger.load(state, RECORDS)


class TimeBoundaryTests(unittest.TestCase):
    def build(self):
        subjects = [
            {'id': 'b', 'site': 's', 'alias': 'a', 'verified': 'p1', 'at': 0, 'until': 10},
        ]
        registrations = [
            {'id': 'r', 'site': 's', 'alias': 'a', 'course': 'c', 'result': 'complete'},
        ]
        statements = [
            {'id': 's1', 'audience': 'x', 'release_by': 'p1', 'registration': 'r',
             'requested_at': 1, 'issued_at': 2, 'valid_until': 8},
        ]
        return subjects, registrations, statements

    def test_binding_end_is_exclusive(self):
        subjects, registrations, statements = self.build()
        ledger = Ledger.from_records(subjects, registrations, statements)
        verifier = ledger.verifier()
        self.assertEqual(verifier.bindings(at=9)[0]['active'], True)
        self.assertEqual(verifier.bindings(at=10)[0]['active'], False)
        self.assertEqual(verifier.bindings(at=0)[0]['active'], True)

    def test_statement_validity_end_exclusive(self):
        subjects, registrations, statements = self.build()
        ledger = Ledger.from_records(subjects, registrations, statements)
        recipient = ledger.recipient('x')
        self.assertTrue(recipient.verify('s1', at=7)['current'])
        exactly = recipient.verify('s1', at=8)
        self.assertFalse(exactly['current'])
        self.assertEqual(exactly['invalid_reason'], 'expired')


if __name__ == '__main__':
    unittest.main()
