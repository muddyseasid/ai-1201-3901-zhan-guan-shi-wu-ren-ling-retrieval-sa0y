from collections import defaultdict
from dataclasses import dataclass
from math import fsum

from ..model import number, integer
from .contracts import render


@dataclass(frozen=True)
class Acceptance:
    minimum: float
    gap: float
    identity_field: str
    pool_cap: int
    score_tolerance: float
    confirmations: int


def configure(rule):
    source = rule.settings
    field = source.get('identity_field', 'entity')
    if not isinstance(field, str) or not field:
        raise ValueError('INVALID_IDENTITY_FIELD')
    return Acceptance(number(source.get('minimum', .13), 'acceptance minimum', 0, 20),
                      number(source.get('gap', .04), 'acceptance gap', 0, 20), field,
                      integer(source.get('pool_cap', 20), 'confidence pool', 2, 100),
                      number(source.get('secondary_tolerance', .12), 'secondary gap', 0, 5),
                      integer(source.get('manual_confirmation', 0), 'manual confirmation', 0, 6))


def appearance_state(entry):
    """Summarise recorded-appearance comparisons for one candidate.

    Missing facets are deliberately not penalised: a diffident owner and a
    sparse card are both normal. What matters is whether the card supplied
    affirmative marks, nothing comparable, or marks that flatly disagree.
    """
    agreeing, conflicting = set(), set()
    for piece in entry.evidence:
        if piece['type'] != 'operator_check':
            continue
        agreeing.update(piece.get('agreeing_fields') or ())
        conflicting.update(piece.get('conflicting_fields') or ())
    compared = bool(agreeing or conflicting)
    return agreeing, conflicting, compared


def appearance_tier(entry):
    """Ranking tier that keeps contradictory cards behind truthful ones.

    0: at least one mark agrees and nothing but a single stray mismatch.
    1: no comparable mark was recorded (a sparse or empty card).
    2: several marks disagree, or the identifying engraving disagrees.
    """
    agreeing, conflicting, compared = appearance_state(entry)
    if 'engraving' in conflicting or len(conflicting) >= 2:
        return 2
    if compared and agreeing:
        return 0
    return 1


def ranked_order(pool):
    return sorted(pool, key=lambda hit: (appearance_tier(hit), -hit.score,
                                         -hit.row['revision'], hit.key))


def leader_order(item):
    score, candidate, _ = item
    return (appearance_tier(candidate), -score, candidate.key)


def distinct(pool, field, maximum):
    grouped = defaultdict(list)
    for hit in ranked_order(pool)[:maximum]:
        identity = hit.row['attributes'].get(field)
        identity = identity if isinstance(identity, str) and identity else hit.key
        grouped[identity].append(hit)
    leaders = []
    for members in grouped.values():
        prime = members[0]
        tier = appearance_tier(prime)
        # Only copies that share the prime's appearance standing count as support;
        # a contradicted sibling must not inflate a truthful report.
        aligned = [hit for hit in members if appearance_tier(hit) == tier]
        agreement = fsum(hit.score for hit in aligned[1:3])
        # Multiple copies can raise support slightly without letting duplicates dominate.
        score = prime.score + min(.05*prime.score, .025*agreement)
        leaders.append((score, prime, len(members)))
    return sorted(leaders, key=leader_order)


def confirmations(entry):
    signals = [piece for piece in entry.evidence if piece['type']=='operator_check']
    count = 0
    for confirmation in signals:
        if confirmation.get('agreeing_fields'):
            count += len(confirmation['agreeing_fields'])
        if 'point_watts' in confirmation and confirmation.get('dwell_minutes',0)>0:
            count += 1
    return count


def confidence_review(leaders, margin, rule):
    lead_tier = appearance_tier(leaders[0][1])
    peers = [(score, candidate) for score, candidate, _ in leaders if appearance_tier(candidate) == lead_tier]
    return {
        'tested_entities': len(leaders),
        'gap_spread': round(margin,7) if margin is not None else None,
        'nearby_matches': sum(peers[0][0]-score <= rule.score_tolerance for score, _ in peers[1:]),
        'required_confirmations': rule.confirmations,
        'observed_confirmations': confirmations(leaders[0][1]),
    }


def operator_decisions(rows, policy):
    display = []
    for score, candidate, copies in rows:
        result = render(candidate)
        checks = confirmations(candidate)
        tier = appearance_tier(candidate)
        if score < policy.minimum:
            decision = 'LOW_CONFIDENCE'
        elif tier >= 2:
            # Affirmatively contradicted appearance must never be auto-suggested.
            decision = 'CONFLICTING_APPEARANCE'
        elif checks < policy.confirmations:
            decision = 'MANUAL_VERIFICATION'
        elif copies>1:
            decision = 'MULTIPLE_REPORTS'
        else:
            decision = 'READY_FOR_REVIEW'
        result['acceptance_strength'] = round(score,7)
        result['supporting_entries'] = copies
        result['appearance_tier'] = tier
        result['position'] = len(display)+1
        result['verification_code'] = decision
        display.append(result)
    return display


def decide(snapshot, request, cohort, entries, limit, rule):
    leaders = distinct(entries, rule.identity_field, rule.pool_cap)
    if not leaders:
        return {'items': [], 'decision': 'EMPTY_CANDIDATES'}
    if leaders[0][0] < rule.minimum:
        return {'items': [], 'decision': 'INSUFFICIENT_CONFIDENCE', 'observed': round(leaders[0][0], 7)}
    lead_tier = appearance_tier(leaders[0][1])
    peers = [(score, candidate) for score, candidate, _ in leaders if appearance_tier(candidate) == lead_tier]
    gap = peers[0][0] - peers[1][0] if len(peers) > 1 else None
    review = confidence_review(leaders,gap,rule)
    shown = leaders[:limit]
    # Contradicted cards stay recallable for a manual look, but one that would
    # otherwise be offered as a suggestion forces the whole response to review.
    review['conflicting_appearance'] = sum(
        1 for score, candidate, _ in shown
        if score >= rule.minimum and appearance_tier(candidate) >= 2)
    manual = (gap is not None and gap < rule.gap
              or review['observed_confirmations'] < rule.confirmations
              or review['conflicting_appearance'] > 0)
    decision = 'NEEDS_REVIEW' if manual else 'SUGGESTED'
    items = operator_decisions(shown,rule)
    groups = sorted({entry['group'] for entry in items})
    review['available_groups'] = groups
    review['sample_size'] = sum(leaders[i][2] for i in range(min(limit,len(leaders))))
    return {'items':items,'decision':decision,'margin':review['gap_spread'],'verification':review}
