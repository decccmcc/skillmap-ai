"""Presentation helpers for match scores, so templates do not branch on numbers."""
from django import template

register = template.Library()

# Upper-exclusive bands, highest first: (floor, css modifier, label).
BANDS = [
    (80, 'is-strong', 'Strong match'),
    (60, 'is-good', 'Good match'),
    (40, 'is-limited', 'Partial match'),
    (0, 'is-low', 'Weak match'),
]


def _band(score):
    try:
        value = int(score)
    except (TypeError, ValueError):
        return None
    for floor, modifier, label in BANDS:
        if value >= floor:
            return modifier, label
    return None


@register.filter
def score_band(score):
    """CSS modifier for a 0-100 score, or an empty string when there is none."""
    band = _band(score)
    return band[0] if band else ''


@register.filter
def score_band_label(score):
    """Human label for a 0-100 score, or an empty string when there is none."""
    band = _band(score)
    return band[1] if band else ''
