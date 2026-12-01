from dataclasses import replace
import json

from hallclaim.claim_protocol.service import assess, validate
from hallclaim.proof_strength.contracts import Cohort
from hallclaim.model import Candidate, Request
from tests.fixture import Base, DATA, QUERY


CONDITIONS = json.loads((DATA/'operator_checks.json').read_text())


class TestOperations(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        row = self.snapshot.rows['first']
        self.first = Candidate('first', row, 1)

    def operation(self, options='accept', entries=None):
        query = Request.parse(QUERY)
        query = replace(query, facets=query.facets | CONDITIONS[options])
        return assess(self.snapshot, query, [self.first] if entries is None else entries, Cohort())

    def test_published_reference_check_yields_witness(self):
        accepted, filtered = self.operation()
        self.assertEqual(filtered,{})
        self.assertEqual(len(accepted),1)
        evidence = [line for line in accepted[0].evidence if line['type']=='operator_check']
        self.assertEqual(len(evidence),1)
        self.assertIn(CONDITIONS['evidence'], evidence[0])

    def test_structured_conflict_excludes_candidate(self):
        accepted, filtered = self.operation('deny')
        self.assertEqual(accepted,[])
        self.assertEqual(filtered,{CONDITIONS['reason']:1})

    def test_repeat_after_process_restart_keeps_business_result(self):
        direct = self.operation()
        self.snapshot = self.restart().catalog.read()
        self.assertEqual(self.operation(), direct)

    def test_empty_operator_batch_is_neutral(self):
        self.assertEqual(self.operation(entries=[]),([],{}))

    def test_operator_check_does_not_mutate_original(self):
        evaluation, _ = self.operation()
        self.assertEqual(self.first.evidence, ())
        self.assertTrue(evaluation[0].evidence)
        self.assertEqual(evaluation[0].row,self.first.row)

    def test_declared_operation_coexists_with_empty_policy(self):
        self.assertIsNotNone(validate({}))
        self.assertIsNotNone(validate(self.snapshot.policy))


class TestHandoverGuard(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.base = self.snapshot.rows['first']

    def check(self, attributes, facets):
        row = self.base | {'attributes': attributes}
        query = replace(Request.parse(QUERY), facets=facets)
        return assess(self.snapshot, query, [Candidate('first', row, 1)], Cohort())

    def test_unresolved_warning_blocks_regardless_of_facets(self):
        notice = [{'at': 11800, 'type': 'custody_warning'}]
        accepted, filtered = self.check(self.base['attributes'] | {'notifications': notice}, {})
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'HANDOVER_WARNING_UNRESOLVED': 1})

    def test_cleared_warning_releases_item(self):
        notices = [{'at': 11800, 'type': 'custody_warning'},
                   {'at': 11950, 'type': 'warning_cleared'}]
        accepted, filtered = self.check(self.base['attributes'] | {'notifications': notices}, {})
        self.assertEqual(len(accepted), 1)
        self.assertEqual(filtered, {})

    def test_warning_after_request_time_is_invisible(self):
        notice = [{'at': 12001, 'type': 'custody_warning'}]
        accepted, filtered = self.check(self.base['attributes'] | {'notifications': notice}, {})
        self.assertEqual(len(accepted), 1)
        self.assertEqual(filtered, {})

    def test_loss_outside_handover_window_is_blocked(self):
        custody = {'found': 11400, 'counter_opens': 11700}
        attributes = self.base['attributes'] | {'custody': custody}
        _, late = self.check(attributes, {'lost_at': str(11400 + 1800 + 1)})
        self.assertEqual(late, {'CUSTODY_INTERVAL_CONFLICT': 1})
        accepted, _ = self.check(attributes, {'lost_at': '11280'})
        self.assertEqual(len(accepted), 1)

    def test_loss_reported_long_after_counter_intake_is_blocked(self):
        # The desk cannot have received the item before it ever surfaced.
        custody = {'found': 200000, 'counter_opens': 200100}
        attributes = self.base['attributes'] | {'custody': custody}
        _, delayed = self.check(attributes, {'lost_at': '11280'})
        self.assertEqual(delayed, {'CUSTODY_INTERVAL_CONFLICT': 1})
