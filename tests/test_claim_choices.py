from dataclasses import replace

from hallclaim.proof_strength.contracts import Cohort
from hallclaim.claim_choices.service import choose_with_metrics
from hallclaim.model import Candidate, Request, record
from tests.fixture import Base, QUERY, SAMPLE


class TestSelection(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        row = record(SAMPLE)
        self.hit = Candidate(row['key'], row, 1.0, ({'type':'passage','begin':0,'end':len(row['body']),'match':1.0},))

    def select(self, hits, request=None, state=None):
        return choose_with_metrics(state or self.snapshot, request or self.request, Cohort(), hits)

    def test_empty_pool_has_zero_coverage_without_division(self):
        result = self.select([])
        self.assertEqual(result['status'], 'no_match')
        self.assertIsNone(result['selection_metrics']['mean_score'])
        self.assertEqual(result['selection_metrics']['eligible'], 0)

    def test_zero_feature_never_escapes_selection(self):
        response = self.select([replace(self.hit, signal=0.0)])
        self.assertEqual(response['items'], [])
        self.assertEqual(response['below_floor'], 1)

    def test_selection_reports_actual_rows(self):
        out = self.select([self.hit])
        self.assertEqual([item['key'] for item in out['items']], ['first'])
        self.assertEqual(out['selection_metrics']['shown'], 1)
        self.assertEqual(out['selection_metrics']['mean_score'], 1.0)

    def test_selected_rows_do_not_expose_private_attributes(self):
        row = self.hit.row | {'attributes': {'internal_reference':'HIDDEN_TOKEN', 'entity':'xyz'}}
        clean = self.select([replace(self.hit, row=row)])
        self.assertNotIn('HIDDEN_TOKEN', repr(clean))
        self.assertNotIn('attributes', clean['items'][0])

    def test_noisy_duplicates_do_not_dominate(self):
        row = self.hit.row | {'attributes':{'entity':'unit-x'}}
        overlaps = [replace(self.hit, key='copy-'+str(i), row=row, relevance=.66) for i in range(5)]
        clear = self.hit
        result = self.select([*overlaps, clear])
        self.assertEqual(result['items'][0]['key'], 'first')
        self.assertEqual(result['items'][1]['supporting_entries'], 5)

    def test_insufficient_confidence_abstains(self):
        result = self.select([replace(self.hit,relevance=.09)])
        self.assertEqual(result['decision'],'INSUFFICIENT_CONFIDENCE')
        self.assertFalse(result['items'])


def appearance_check(agreeing=(), conflicting=()):
    return {'type':'operator_check','verification':'marks_compared',
            'agreeing_fields':list(agreeing),'conflicting_fields':list(conflicting)}


class TestAppearanceRanking(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        self.row = record(SAMPLE)

    def hit(self, key, signal=1.0, evidence=()):
        row = self.row | {'key':key, 'attributes': {**self.row['attributes'], 'entity':'entity-'+key}}
        return Candidate(key, row, 1.0, tuple(evidence), signal=signal)

    def select(self, hits):
        return choose_with_metrics(self.snapshot, self.request, Cohort(), hits)

    def test_missing_appearance_never_outranks_matching_marks(self):
        # A high-proof shell card has no comparable appearance; a fully matching
        # card with weaker proof must still lead.
        shell = self.hit('shell', signal=1.0)
        real = self.hit('real', signal=.55,
                        evidence=(appearance_check(['engraving','colour','material']),))
        result = self.select([shell, real])
        self.assertEqual([item['key'] for item in result['items']], ['real', 'shell'])
        self.assertEqual(result['decision'], 'SUGGESTED')
        self.assertEqual(result['items'][0]['appearance_tier'], 0)
        self.assertEqual(result['items'][1]['appearance_tier'], 1)

    def test_multiple_contradictions_rank_behind_full_match_and_skip_suggestion(self):
        liar = self.hit('liar', signal=1.0,
                        evidence=(appearance_check(['engraving'], ['colour','material']),))
        decoy = self.hit('decoy', signal=.99,
                         evidence=(appearance_check(['engraving','colour','material']),))
        result = self.select([liar, decoy])
        keys = [item['key'] for item in result['items']]
        self.assertEqual(keys, ['decoy', 'liar'])
        self.assertEqual(result['items'][1]['verification_code'], 'CONFLICTING_APPEARANCE')
        self.assertNotEqual(result['decision'], 'SUGGESTED')
        self.assertGreaterEqual(result['verification']['conflicting_appearance'], 1)

    def test_owner_confusing_one_colour_is_not_treated_as_contradiction(self):
        # Owners routinely mix up colour or fabric; a single non-identifying
        # mismatch must not demote the card.
        matched = self.hit('matched', signal=.6,
                           evidence=(appearance_check(['engraving','material'], ['colour']),))
        result = self.select([matched])
        self.assertEqual(result['items'][0]['appearance_tier'], 0)
        self.assertEqual(result['decision'], 'SUGGESTED')

    def test_engraving_contradiction_is_never_suggested(self):
        wrong = self.hit('wrong', signal=1.0,
                         evidence=(appearance_check(['colour','material'], ['engraving']),))
        result = self.select([wrong])
        self.assertEqual(result['items'][0]['verification_code'], 'CONFLICTING_APPEARANCE')
        self.assertEqual(result['decision'], 'NEEDS_REVIEW')
