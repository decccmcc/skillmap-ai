"""Compute the match score from the model's per-skill judgements.

The model is not asked for a score. Picking a number from 0 to 100 is a gut
call that changes from run to run; sorting a skill into a small fixed set of
categories is far more stable. So the model classifies each requirement and
this module turns those classifications into a score with a fixed formula:
the same classifications always give the same score.

Each skill in `matches` or `gaps` counts as one requirement, weighted by how
important the job description makes it, and earns credit for how well the CV
covers it: a strong match earns full credit, a partial match half, a gap none.

    score = 100 * sum(weight * credit) / sum(weight)
"""

# How much each requirement counts towards the score.
IMPORTANCE_WEIGHTS = {'required': 3, 'preferred': 1}
# Used when the model leaves importance out or returns an unknown value.
DEFAULT_WEIGHT = 2

# Credit a matched skill earns, by the model's confidence in the match.
MATCH_CREDIT = {'strong': 1.0, 'partial': 0.5}
# Used when a match has no recognised confidence: it was listed as a match,
# so it earns something, but not full credit.
DEFAULT_MATCH_CREDIT = 0.5


def _items(result, key):
    """Return result[key] as a list of dicts, skipping anything malformed."""
    value = result.get(key) if isinstance(result, dict) else None
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _label(item, key):
    value = item.get(key)
    return value.strip().lower() if isinstance(value, str) else ''


def compute_match_score(result):
    """Return a 0-100 score for an analysis result, or None if nothing can be scored.

    `result` is the parsed model output with `matches` and `gaps` lists.
    Model output is never trusted, so missing lists, non-dict items and
    unexpected labels are all tolerated rather than raising.
    """
    # Keyed by skill name so a skill listed twice (or as both a match and a
    # gap) counts once, at the best coverage it was given.
    requirements = {}

    def add(item, credit):
        skill = _label(item, 'skill')
        if not skill:
            return
        weight = IMPORTANCE_WEIGHTS.get(_label(item, 'importance'), DEFAULT_WEIGHT)
        best_weight, best_credit = requirements.get(skill, (weight, 0.0))
        requirements[skill] = (max(weight, best_weight), max(credit, best_credit))

    for match in _items(result, 'matches'):
        add(match, MATCH_CREDIT.get(_label(match, 'confidence'), DEFAULT_MATCH_CREDIT))
    for gap in _items(result, 'gaps'):
        add(gap, 0.0)

    total = sum(weight for weight, _ in requirements.values())
    if not total:
        return None
    earned = sum(weight * credit for weight, credit in requirements.values())
    return round(100 * earned / total)
