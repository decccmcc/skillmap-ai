"""
Helper functions for document extraction and JSON parsing.
"""

import json
import re


def extract_cv_summary(cv_text):
    """
    Extract key CV information to reduce token usage.
    Removes formatting, section headers, and redundant text.
    Preserves: skills, experience, years, education, achievements.
    
    """
    lines = cv_text.split('\n')
    sections = {'summary': [], 'experience': [], 'skills': []}
    current_section = 'summary'
    
    for line in lines:
        line = line.strip()
        if not line or line.startswith('-'):
            continue
        
        # Detect section headers
        line_lower = line.lower()
        if any(x in line_lower for x in ['skill', 'technical', 'technology', 'proficiency']):
            current_section = 'skills'
            continue
        elif any(x in line_lower for x in ['experience', 'work', 'employment', 'background']):
            current_section = 'experience'
            continue
        elif any(x in line_lower for x in ['education', 'degree', 'certification', 'course']):
            current_section = 'experience'  # Treat education as part of experience
            continue
        
        # Skip obvious any boilerplate or non-informative lines
        if any(x in line_lower for x in ['please', 'thank', 'apply', 'job posting', 'equal opportunity']):
            continue
        
        sections[current_section].append(line)
    
    # Combine sections limiting length
    result = []
    if sections['summary']:
        summary_text = ' '.join(sections['summary'][:3])  # First 3 lines of summary
        result.append(summary_text[:250]) 
    if sections['experience']:
        exp_text = ' '.join(sections['experience'][:5])  # First 5 experience items
        result.append(f"Experience: {exp_text[:300]}") 
    if sections['skills']:
        skills_text = ', '.join(sections['skills'][:20])  # First 20 skills
        result.append(f"Skills: {skills_text[:250]}")
    
    return ' '.join(result)


def extract_jd_summary(jd_text):
    """
    Extract key JD information to reduce token usage.
    Removes marketing language, culture blurb, application instructions.
    Preserves: title, requirements, responsibilities, qualifications, nice-to-have.
    
    
    """
    lines = jd_text.split('\n')
    sections = {'requirements': [], 'responsibilities': [], 'nice_to_have': []}
    current_section = 'requirements'
    
    for line in lines:
        line = line.strip()
        if not line or len(line) < 5:
            continue
        
        # Detect section headers
        line_lower = line.lower()
        if any(x in line_lower for x in ['require', 'must have', 'qualification']):
            current_section = 'requirements'
            continue
        elif any(x in line_lower for x in ['responsib', 'duties', 'tasks', 'will']):
            current_section = 'responsibilities'
            continue
        elif any(x in line_lower for x in ['nice', 'preferred', 'ideal', 'bonus']):
            current_section = 'nice_to_have'
            continue
        
        # Skip obvious marketing/culture text
        if any(x in line_lower for x in ['culture', 'values', 'join our', 'we offer', 'our team', 'company mission',
                                          'apply now', 'contact us', 'benefits:', 'salary', 'location']):
            continue
        
        sections[current_section].append(line)
    
    # Combine sections, preserving requirements and responsibilities fully
    result = []
    if sections['requirements']:
        req_text = ' '.join(sections['requirements'][:10])  # First 10 requirement items
        result.append(f"Requires: {req_text[:300]}") 
    if sections['responsibilities']:
        resp_text = ' '.join(sections['responsibilities'][:8])  # First 8 responsibilities
        result.append(f"Responsibilities: {resp_text[:250]}") 
    if sections['nice_to_have']:
        nice_text = ' '.join(sections['nice_to_have'][:5])  # Nice-to-have items
        result.append(f"Nice-to-have: {nice_text[:150]}") 
    
    return ' '.join(result)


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
