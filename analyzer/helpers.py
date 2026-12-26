"""
Helper functions for document extraction and JSON parsing.
"""

import json
import logging
import re

try:
    from django.conf import settings
    DEBUG = getattr(settings, 'DEBUG', False)
    PREVIEW_CHARS = getattr(settings, 'EXTRACTION_PREVIEW_CHARS', 8000)
except Exception:
    # allow helpers to be imported outside Django runtime (e.g., in simple scripts)
    DEBUG = False
    PREVIEW_CHARS = 2000

logger = logging.getLogger(__name__)

CV_SECTION_HEADERS = {
    'skills': ['skill', 'technical', 'technology', 'proficiency', 'core skills'],
    'experience': ['experience', 'work', 'employment', 'background'],
    'education': ['education', 'degree', 'certification', 'course'],
}

JD_REQUIREMENT_HEADERS = [
    'require', 'must have', 'qualification', 'essential', 'essential:',
    'essential qualification', 'essential qualifications', 'skills & experience',
    'skills and experience',
]
JD_RESPONSIBILITY_HEADERS = [
    'responsib', 'duties', 'tasks', 'what you', "what you'll", "what you'll work",
]
JD_NICE_TO_HAVE_HEADERS = ['nice', 'preferred', 'ideal', 'bonus', 'desirable']
JD_SECTION_BREAK_HEADERS = [
    'what you\'ll get', 'what you will get', 'key performance indicators',
    'company overview', 'about us', 'benefits',
]

CV_SKIP_PATTERNS = ['please', 'thank', 'apply', 'job posting', 'equal opportunity']
JD_SKIP_PATTERNS = [
    'culture', 'values', 'join our', 'we offer', 'our team', 'company mission',
    'apply now', 'contact us',
]


def _preview_len():
    return PREVIEW_CHARS if DEBUG else min(500, PREVIEW_CHARS)


def _normalize_lines(text):
    return [line.strip() for line in text.split('\n') if line.strip()]


def _matches_word(line_lower, pattern):
    """Match a skip pattern as a whole word, allowing a plural.

    Skip patterns are complete words rather than stems, so 'apply' must catch
    "please apply" without also deleting "Applying machine learning to...".
    """
    return re.search(rf'\b{re.escape(pattern)}s?\b', line_lower) is not None


def _contains_any_word(line_lower, patterns):
    return any(_matches_word(line_lower, pattern) for pattern in patterns)


# A bullet ("- ", "* ", "• ") or numbered item ("1. ", "2) ") is list content.
_LIST_ITEM = re.compile(r'^(?:[-*•·–—]|\d+[.)])\s')

# Real headings lead with their keyword: "Nice to have", "Key responsibilities",
# "Ideally you'll have". A keyword further into the line belongs to an item.
HEADER_KEYWORD_MAX_POSITION = 3


def _is_header_like_line(line_lower):
    # Checked before stripping, since the strip below removes a leading "-".
    # Without it, "- Good SQL skills, ideally PostgreSQL" read as a
    # nice-to-have heading: the line vanished and every requirement after it
    # was filed as a nice-to-have.
    if _LIST_ITEM.match(line_lower):
        return False
    cleaned = line_lower.strip(' :-')
    if not cleaned:
        return False
    word_count = len(cleaned.split())
    return word_count <= 8 and not any(p in cleaned for p in ['.', '!', '?'])


def _keyword_near_start(line_lower, pattern):
    """True if the header stem `pattern` starts a word within the first few words.

    Header patterns are stems: 'require' has to catch "Requirements", 'skill'
    has to catch "Skills". So the match is anchored to a word boundary but left
    free to run on into the rest of the word. Anchoring matters because a plain
    substring test fires on 'work' inside "framework" and "network", which then
    deletes the line as if it were a heading.
    """
    match = re.search(rf'\b{re.escape(pattern)}', line_lower)
    if match is None:
        return False
    return len(line_lower[:match.start()].split()) < HEADER_KEYWORD_MAX_POSITION


def _is_header_match(line_lower, patterns):
    if not _is_header_like_line(line_lower):
        return False
    return any(_keyword_near_start(line_lower, pattern) for pattern in patterns)


def _log_extraction(name, original_text, extracted_text):
    original_len = len(original_text)
    original_words = len(original_text.split())
    extracted_len = len(extracted_text)
    extracted_words = len(extracted_text.split())
    reduction = round(100 * (1 - extracted_len / original_len)) if original_len > 0 else 0
    preview_len = _preview_len()

    logger.info(
        f"\n{'='*70}\n"
        f"{name} EXTRACTION SUMMARY\n"
        f"{'='*70}\n"
        f"Original: {original_len} chars, {original_words} words\n"
        f"Extracted: {extracted_len} chars, {extracted_words} words\n"
        f"Reduction: {reduction}% smaller\n"
        f"{'─'*70}\n"
        f"EXTRACTED DATA (first {preview_len} chars):\n{extracted_text[:preview_len]}\n"
        f"{'='*70}"
    )


def extract_cv_summary(cv_text):
    """
    Extract key CV information to reduce token usage.
    Removes formatting, section headers, and redundant text.
    Preserves: skills, experience, years, education, achievements.
    
    """
    lines = _normalize_lines(cv_text)
    sections = {'summary': [], 'experience': [], 'skills': [], 'education': []}
    current_section = 'summary'
    saw_header = False

    for line in lines:
        line_lower = line.lower()

        # Headers are matched the same guarded way the JD side matches them: a
        # line only counts as a heading if it also reads like one. Without that
        # check a sentence such as "5 years of experience building dashboards"
        # is read as an "Experience" heading and dropped.
        if _is_header_match(line_lower, CV_SECTION_HEADERS['skills']):
            current_section = 'skills'
            saw_header = True
            continue
        if _is_header_match(line_lower, CV_SECTION_HEADERS['experience']):
            current_section = 'experience'
            saw_header = True
            continue
        if _is_header_match(line_lower, CV_SECTION_HEADERS['education']):
            current_section = 'education'
            saw_header = True
            continue

        if _contains_any_word(line_lower, CV_SKIP_PATTERNS):
            continue

        sections[current_section].append(line)

    result = []
    if sections['summary']:
        # With headings present this bucket holds a profile blurb, so a short
        # budget is right. With none, it holds the whole CV and a blurb-sized
        # cap would silently discard everything past the sixth line.
        if saw_header:
            result.append(' '.join(sections['summary'][:6])[:700])
        else:
            result.append(' '.join(sections['summary'][:40])[:2400])
    if sections['experience']:
        result.append(f"Experience: {' '.join(sections['experience'][:16])[:1400]}")
    if sections['skills']:
        result.append(f"Skills: {', '.join(sections['skills'][:60])[:700]}")
    if sections['education']:
        result.append(f"Education: {' '.join(sections['education'][:8])[:500]}")

    extracted = ' '.join(result).strip()
    _log_extraction('CV', cv_text, extracted)

    return extracted


def extract_jd_summary(jd_text):
    """
    Extract key JD information to reduce token usage.
    Removes marketing language, culture blurb, application instructions.
    Preserves: title, requirements, responsibilities, qualifications, nice-to-have.
    
    
    """
    lines = _normalize_lines(jd_text)
    sections = {'requirements': [], 'responsibilities': [], 'nice_to_have': []}
    essential_lines = []
    current_section = 'requirements'
    in_essential_section = False

    for line in lines:
        if len(line) < 3:
            continue

        line_lower = line.lower()

        if _is_header_match(line_lower, JD_REQUIREMENT_HEADERS):
            current_section = 'requirements'
            in_essential_section = 'essential' in line_lower or 'skills & experience' in line_lower or 'skills and experience' in line_lower
            continue
        if _is_header_match(line_lower, JD_RESPONSIBILITY_HEADERS):
            current_section = 'responsibilities'
            in_essential_section = False
            continue
        if _is_header_match(line_lower, JD_NICE_TO_HAVE_HEADERS):
            current_section = 'nice_to_have'
            in_essential_section = False
            continue

        if _is_header_match(line_lower, JD_SECTION_BREAK_HEADERS):
            in_essential_section = False
            current_section = 'responsibilities'
            continue

        if _contains_any_word(line_lower, JD_SKIP_PATTERNS):
            continue

        if in_essential_section:
            essential_lines.append(line)
        else:
            sections[current_section].append(line)

    result = []
    if sections['requirements'] or essential_lines:
        req_text = ' '.join(essential_lines + sections['requirements'])
        result.append(f"Requires: {req_text[:1600]}")
    if sections['responsibilities']:
        resp_text = ' '.join(sections['responsibilities'][:14])
        result.append(f"Responsibilities: {resp_text[:900]}")
    if sections['nice_to_have']:
        nice_text = ' '.join(sections['nice_to_have'][:10])
        result.append(f"Nice-to-have: {nice_text[:500]}")

    extracted = ' '.join(result).strip()
    _log_extraction('JD', jd_text, extracted)

    return extracted



def parse_json_response(text):
    """Robustly extract JSON from model responses.

    Accepts either a raw string or a response-like object and returns parsed JSON.
    """
    raw = None
    if isinstance(text, str):
        raw = text
    else:
        raw = getattr(text, 'text', None)
        if not raw:
            try:
                raw = text.choices[0].message.content
            except Exception:
                raw = getattr(text, 'content', None) or getattr(text, 'data', None)

    if raw is None:
        raise ValueError('Empty response from model')

    logger.info(f"Raw model response (first 3000 chars): {raw[:3000]}")
    cleaned = raw.strip()
    if cleaned.startswith('```json'):
        cleaned = cleaned[len('```json'):].strip()
    if cleaned.startswith('```'):
        cleaned = cleaned[len('```'):].strip()
    if cleaned.endswith('```'):
        cleaned = cleaned[:-3].strip()

    if not cleaned:
        raise ValueError('Model returned an empty string after stripping')

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r'(\{[\s\S]*\}|\[[\s\S]*\])', cleaned)
        if m:
            candidate = m.group(1)
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass
        raise json.JSONDecodeError('Failed to parse JSON from model response', cleaned, 0)

