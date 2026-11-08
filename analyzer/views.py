import json
import os
import secrets
from types import SimpleNamespace

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect, render
from dotenv import load_dotenv
from groq import Groq

from .helpers import extract_cv_summary, extract_jd_summary, parse_json_response
from .models import GapAnalysis
from .uploads import UploadError, extract_text_from_upload

load_dotenv()

GROQ_API_KEY = os.getenv('GROQ_API_KEY')
groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

# Unsaved analyses are held in the cache (not the session) so the CV/JD text and
# result don't sit indefinitely in a session row; each entry expires on its own.
ANALYSIS_CACHE_TIMEOUT = 60 * 60  # 1 hour
MAX_INPUT_CHARS = 20000

PROMPT = """Return valid JSON matching this CV to the JD:
{{
  "match_score": 0-100,
  "summary": "2 sentences",
  "gaps": [{{"skill": "name", "severity": "critical|moderate|minor", "jd_says": "requirement", "cv_says": "null|value", "overlap_note": "reasoning", "learning_pathway": "Pathway to learn this skill, with a rough time to learn and named quality resources"}}],
  "matches": [{{"skill": "name", "confidence": "strong|partial", "how": "evidence"}}]
}}

CV: {cv}

JD: {jd}
If information is missing, use null values but maintain the JSON structure. Focus on the most relevant skills and gaps. If the supplied information is insufficient to determine a match score, return 0 with an appropriate summary and no matches or gaps.
For each gap's learning_pathway, name specific, well-known resources (for example the official documentation or a reputable course, by name and provider) but do not include URLs."""

# The model is called without tools. Groq's browser_search was tried for real
# resource links, but it ran a search per gap and each search adds page content
# to the context: about 15 searches and 200k prompt tokens per analysis, which
# took ~30s and overflowed the context window on longer CVs.


def _run_analysis(cv, jd, title):
    """Call the model and return the analysis as a dict ready for the cache."""
    base = {'job_title': title, 'cv_text': cv, 'jd_text': jd, 'match_score': None}

    try:
        if groq_client is None:
            raise ValueError('GROQ_API_KEY is not set')

        cv_summary = extract_cv_summary(cv)
        jd_summary = extract_jd_summary(jd)

        response = groq_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": PROMPT.format(cv=cv_summary, jd=jd_summary)}],
        )

        try:
            data = parse_json_response(response)
        except json.JSONDecodeError as jde:
            raw = getattr(response, 'text', None) or getattr(response, 'content', None)
            try:
                raw = raw or response.choices[0].message.content
            except Exception:
                raw = raw or ''
            return {**base, 'status': 'failed',
                    'result': {'error': 'json_decode_error', 'message': str(jde), 'raw': raw}}
        except ValueError as ve:
            raw = getattr(response, 'text', None) or getattr(response, 'content', None) or ''
            return {**base, 'status': 'failed',
                    'result': {'error': 'empty_response', 'message': str(ve), 'raw': raw}}

        try:
            score = int(data.get("match_score"))
            score = score if 0 <= score <= 100 else None
        except (TypeError, ValueError):
            score = None
        return {**base, 'status': 'complete', 'result': data, 'match_score': score}

    except Exception as e:
        return {**base, 'status': 'failed', 'result': {'error': str(e)}}


def _form_error(request, message, values, status=400):
    return render(request, 'analyzer/analyze.html',
                  {'error': message, 'values': values}, status=status)


def analyze(request):
    if request.method != 'POST':
        return render(request, 'analyzer/analyze.html')

    cv = request.POST.get('cv_text', '')
    jd = request.POST.get('jd_text', '')
    title = request.POST.get('job_title', '')
    values = {'cv_text': cv, 'jd_text': jd, 'job_title': title}

    upload = request.FILES.get('cv_file')
    if upload:
        try:
            # An uploaded file takes priority over any pasted text.
            cv = extract_text_from_upload(upload)
        except UploadError as e:
            return _form_error(request, str(e), values)

    if not cv.strip() or not jd.strip():
        return _form_error(request, 'Add your CV (paste it or upload a file) and the job description.', values)

    if len(cv) > MAX_INPUT_CHARS or len(jd) > MAX_INPUT_CHARS:
        analysis = {
            'job_title': title, 'status': 'failed', 'match_score': None,
            'result': {
                'error': 'input_too_long',
                'message': f'CV and job description text must each be under {MAX_INPUT_CHARS:,} characters.',
            },
            'cv_text': cv[:MAX_INPUT_CHARS], 'jd_text': jd[:MAX_INPUT_CHARS],
        }
    else:
        analysis = _run_analysis(cv, jd, title)

    if not request.session.session_key:
        request.session.save()

    token = secrets.token_urlsafe(6)
    cache.set(f'analysis:{token}', {**analysis, 'owner_session_key': request.session.session_key},
              timeout=ANALYSIS_CACHE_TIMEOUT)
    return redirect('analyze_results', token=token)


def analyze_results(request, token):
    '''
    Display the results of the analysis cached under this token, only if this
    browser's session is the one that created it.'''
    analysis_data = cache.get(f'analysis:{token}')
    if not analysis_data or analysis_data.get('owner_session_key') != request.session.session_key:
        return redirect('analyze')

    analysis = SimpleNamespace(
        pk=None,
        job_title=analysis_data.get('job_title'),
        status=analysis_data.get('status'),
        result=analysis_data.get('result'),
        match_score=analysis_data.get('match_score'),
        result_json=json.dumps(analysis_data.get('result', {})),
        cv_text=analysis_data.get('cv_text', ''),
        jd_text=analysis_data.get('jd_text', ''),
    )

    return render(request, 'analyzer/results.html', {'analysis': analysis})

    
@login_required
def save_analysis(request):
    if request.method == 'POST':
        cv = request.POST.get('cv_text', '')
        jd = request.POST.get('jd_text', '')
        title = request.POST.get('job_title', '')
        result_json = request.POST.get('result_json', '')
        match_score_raw = request.POST.get('match_score', '')

        try:
            result = json.loads(result_json)
        except (json.JSONDecodeError, ValueError):
            result = {}

        try:
            score = int(match_score_raw)
            score = score if 0 <= score <= 100 else None
        except (TypeError, ValueError):
            score = None

        obj = GapAnalysis.objects.create(
            user=request.user,
            cv_text=cv,
            jd_text=jd,
            job_title=title,
            status='complete',
            result=result,
            match_score=score,
        )
        return redirect('results', pk=obj.pk)
    return redirect('analyze')


@login_required
def results(request, pk):
    obj = get_object_or_404(GapAnalysis, pk=pk, user=request.user)
    return render(request, 'analyzer/results.html', {'analysis': obj})


@login_required
def history(request):
    analyses = GapAnalysis.objects.filter(user=request.user).order_by('-created_at')
    return render(request, 'analyzer/history.html', {'analyses': analyses})
