import logging
import os
import secrets
from types import SimpleNamespace

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from dotenv import load_dotenv
import groq
from groq import Groq

from .helpers import extract_cv_summary, extract_jd_summary, parse_json_response
from .models import GapAnalysis
from .ratelimit import check_and_consume
from .scoring import compute_match_score
from .uploads import UploadError, extract_text_from_upload

load_dotenv()

logger = logging.getLogger(__name__)

# A typical analysis takes 2-15 seconds. The timeout stops a stalled call from
# hanging the request until the platform kills it; one retry covers a brief blip
# without doubling the wait on a real outage.
GROQ_TIMEOUT_SECONDS = 30
GROQ_MAX_RETRIES = 1

# Output budget for one analysis, including the model's hidden reasoning.
# Without it the reply stopped at 3,072 tokens, which cut the JSON off for job
# descriptions with many requirements. A large analysis uses about 4-5k.
MAX_COMPLETION_TOKENS = 8192

GROQ_API_KEY = os.getenv('GROQ_API_KEY')
groq_client = (
    Groq(api_key=GROQ_API_KEY, timeout=GROQ_TIMEOUT_SECONDS, max_retries=GROQ_MAX_RETRIES)
    if GROQ_API_KEY else None
)

# What users see when an analysis fails, keyed by the error code stored in the
# result. Raw exception text can contain API details or parser internals, so it
# goes to the log and never to the page.
ERROR_MESSAGES = {
    'not_configured': 'Analysis is not available right now. Please try again later.',
    'timeout': 'The analysis took too long. Please try again.',
    'busy': 'The analysis service is busy right now. Please try again in a few minutes.',
    'too_long': 'The CV and job description are too long to analyse together. Try shortening them.',
    'unavailable': "We couldn't reach the analysis service. Please try again in a moment.",
    'bad_response': 'The analysis came back in an unexpected format. Please try again.',
    'unexpected': 'Something went wrong during the analysis. Please try again.',
}

# Unsaved analyses are held in the cache (not the session) so the CV/JD text and
# result don't sit indefinitely in a session row; each entry expires on its own.
ANALYSIS_CACHE_TIMEOUT = 60 * 60  # 1 hour
MAX_INPUT_CHARS = 20000

# Session key listing the cache tokens this browser created, newest last.
OWNED_TOKENS_SESSION_KEY = 'analysis_tokens'
MAX_OWNED_TOKENS = 20

PROMPT = """Return valid JSON matching this CV to the JD:
{{
  "summary": "2 sentences",
  "gaps": [{{"skill": "name", "importance": "required|preferred", "severity": "critical|moderate|minor", "jd_says": "short requirement", "cv_says": "null|short value", "overlap_note": "one sentence", "learning_pathway": "1-2 sentences: rough time to learn and one or two named resources"}}],
  "matches": [{{"skill": "name", "importance": "required|preferred", "confidence": "strong|partial", "how": "one sentence of evidence"}}]
}}

CV: {cv}

JD: {jd}
Assess only what the JD expects the candidate to bring: its stated requirements (importance "required") and nice-to-haves (importance "preferred"). Do not list the role's duties or responsibilities as separate items, since those are what the job involves, not what the candidate must already have. Only if the JD has no requirements section, infer the skills its duties need and mark them "required".
List each of those skills exactly once: in matches if the CV shows evidence of it, otherwise in gaps. Use confidence "strong" when the CV states the skill directly, and "partial" when the CV only implies it (for example, supporting hundreds of staff implies communication) or shows a weaker version of it. A requirement that combines several skills (for example "Git and code review") is a partial match when the CV shows some of them.
Keep every text field brief, as described above.
If information is missing, use null values but maintain the JSON structure. If the supplied information is insufficient to compare them, return an appropriate summary and empty gaps and matches.
For each gap's learning_pathway, prefer the official documentation or long-established resources, and only name a specific course or book if you are confident it exists. Do not include URLs."""

# The model is called without tools. Groq's browser_search was tried for real
# resource links, but it ran a search per gap and each search adds page content
# to the context: about 15 searches and 200k prompt tokens per analysis, which
# took ~30s and overflowed the context window on longer CVs.
#
# The model is not asked for a score: it classifies each skill and
# compute_match_score turns that into a number, so reruns agree. Temperature 0
# makes the classifications themselves as repeatable as the API allows.


def _error_code(exc):
    """Map an exception from the model call to one of the ERROR_MESSAGES codes."""
    # APITimeoutError is a subclass of APIConnectionError, so it is checked first.
    if isinstance(exc, groq.APITimeoutError):
        return 'timeout'
    if isinstance(exc, groq.APIConnectionError):
        return 'unavailable'
    if isinstance(exc, groq.RateLimitError):
        return 'busy'
    if isinstance(exc, groq.BadRequestError) and 'context_length' in str(exc):
        return 'too_long'
    if isinstance(exc, groq.APIStatusError) and exc.status_code >= 500:
        return 'unavailable'
    return 'unexpected'


def _failed(base, code):
    return {**base, 'status': 'failed', 'result': {'error': code, 'message': ERROR_MESSAGES[code]}}


def _finish_reason(response):
    try:
        return response.choices[0].finish_reason
    except (AttributeError, IndexError, TypeError):
        return None


def _response_text(response):
    try:
        return response.choices[0].message.content or ''
    except (AttributeError, IndexError, TypeError):
        return ''


def _run_analysis(cv, jd, title):
    """Call the model and return the analysis as a dict ready for the cache.

    Failures never raise: they return status 'failed' with a code and a
    message from ERROR_MESSAGES. The real error is logged, not shown.
    """
    base = {'job_title': title, 'cv_text': cv, 'jd_text': jd, 'match_score': None}

    if groq_client is None:
        logger.error('GROQ_API_KEY is not set; analysis is disabled')
        return _failed(base, 'not_configured')

    try:
        response = groq_client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": PROMPT.format(
                cv=extract_cv_summary(cv), jd=extract_jd_summary(jd))}],
            temperature=0,
            max_completion_tokens=MAX_COMPLETION_TOKENS,
        )
    except Exception as exc:
        code = _error_code(exc)
        # Expected service problems get a one-line warning; anything else
        # gets the full traceback, since it is probably a bug.
        if code == 'unexpected':
            logger.exception('Analysis call failed')
        else:
            logger.warning('Analysis call failed (%s): %s', code, exc)
        return _failed(base, code)

    # 'length' means the reply hit MAX_COMPLETION_TOKENS and was cut off, so
    # the JSON is incomplete. Say so in the log rather than as a parse error.
    if _finish_reason(response) == 'length':
        logger.warning('Model output truncated at %d tokens', MAX_COMPLETION_TOKENS)
        return _failed(base, 'too_long')

    try:
        data = parse_json_response(response)
    except ValueError:
        # Covers json.JSONDecodeError (a ValueError subclass) and empty replies.
        logger.warning('Model returned unparseable output: %.500s', _response_text(response))
        return _failed(base, 'bad_response')
    if not isinstance(data, dict):
        logger.warning('Model returned JSON that is not an object: %.500s', _response_text(response))
        return _failed(base, 'bad_response')

    # Any score the model includes is overwritten, so the stored result
    # and the displayed score always agree.
    score = compute_match_score(data)
    data['match_score'] = score
    return {**base, 'status': 'complete', 'result': data, 'match_score': score}


def _remember_token(request, token):
    """Record that this browser session created the analysis under `token`.

    Ownership lives in the session data rather than comparing session keys,
    because logging in rotates the session key but keeps its data. That lets
    someone run an analysis, log in, and still save it.
    """
    tokens = request.session.get(OWNED_TOKENS_SESSION_KEY, [])
    tokens.append(token)
    request.session[OWNED_TOKENS_SESSION_KEY] = tokens[-MAX_OWNED_TOKENS:]


def _owned_cached_analysis(request, token):
    """Return the cached analysis for `token` if this session created it, else None."""
    if token not in request.session.get(OWNED_TOKENS_SESSION_KEY, []):
        return None
    return cache.get(f'analysis:{token}')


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
        # Only requests that would reach the model count against the limit.
        allowed, retry_after = check_and_consume(request)
        if not allowed:
            minutes = max(1, round(retry_after / 60))
            return _form_error(
                request,
                f'You have reached the analysis limit. Try again in about {minutes} minute{"s" if minutes != 1 else ""}.',
                values, status=429,
            )
        analysis = _run_analysis(cv, jd, title)

    token = secrets.token_urlsafe(16)
    cache.set(f'analysis:{token}', analysis, timeout=ANALYSIS_CACHE_TIMEOUT)
    _remember_token(request, token)
    return redirect('analyze_results', token=token)


def analyze_results(request, token):
    '''
    Display the results of the analysis cached under this token, only if this
    browser's session is the one that created it.'''
    analysis_data = _owned_cached_analysis(request, token)
    if not analysis_data:
        return redirect('analyze')

    analysis = SimpleNamespace(
        pk=None,
        job_title=analysis_data.get('job_title'),
        status=analysis_data.get('status'),
        result=analysis_data.get('result'),
        match_score=analysis_data.get('match_score'),
        cv_text=analysis_data.get('cv_text', ''),
        jd_text=analysis_data.get('jd_text', ''),
    )

    return render(request, 'analyzer/results.html', {'analysis': analysis, 'token': token})


@login_required
@require_POST
def save_analysis(request):
    """Persist a cached analysis for the logged-in user.

    Only the token comes from the browser. Everything stored is read from the
    server-side cache, so the saved report is exactly what the model returned.
    """
    token = request.POST.get('token', '')
    analysis_data = _owned_cached_analysis(request, token)
    if not analysis_data or analysis_data.get('status') != 'complete':
        return redirect('analyze')

    obj = GapAnalysis.objects.create(
        user=request.user,
        cv_text=analysis_data.get('cv_text', ''),
        jd_text=analysis_data.get('jd_text', ''),
        job_title=analysis_data.get('job_title', ''),
        status='complete',
        result=analysis_data.get('result'),
        match_score=analysis_data.get('match_score'),
    )

    # One save per analysis: drop it from the cache so a double-click or a
    # resubmitted form can't create duplicate rows.
    cache.delete(f'analysis:{token}')
    tokens = request.session.get(OWNED_TOKENS_SESSION_KEY, [])
    request.session[OWNED_TOKENS_SESSION_KEY] = [t for t in tokens if t != token]

    return redirect('results', pk=obj.pk)


@login_required
def results(request, pk):
    obj = get_object_or_404(GapAnalysis, pk=pk, user=request.user)
    return render(request, 'analyzer/results.html', {'analysis': obj})


@login_required
@require_POST
def delete_analysis(request, pk):
    """Permanently delete one of the user's saved reports.

    POST only, so a link, prefetch or image tag can't delete anything, and the
    CSRF check applies. Filtering on user means another user's ID gives a 404,
    the same as a report that doesn't exist.
    """
    obj = get_object_or_404(GapAnalysis, pk=pk, user=request.user)
    obj.delete()
    messages.success(request, 'Report deleted.')
    return redirect('history')


@login_required
def history(request):
    analyses = GapAnalysis.objects.filter(user=request.user).order_by('-created_at')
    return render(request, 'analyzer/history.html', {'analyses': analyses})
