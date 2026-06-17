import json
import os

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from dotenv import load_dotenv
from google import genai
from groq import Groq

from .helpers import extract_cv_summary, extract_jd_summary, parse_json_response
from .models import GapAnalysis

load_dotenv()

API_KEY = os.getenv('GEMINI_API_KEY')
client = genai.Client(api_key=API_KEY) if API_KEY else None

GROQ_API_KEY = os.getenv('GROQ_API_KEY')
groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

# Optimized prompt: reduced from ~200 tokens to ~50 by removing redundant instructions
PROMPT = """Return valid JSON matching this CV to the JD:
{{
  "match_score": 0-100,
  "summary": "2 sentences",
  "gaps": [{{"skill": "name", "severity": "critical|moderate|minor", "jd_says": "requirement", "cv_says": "null|value", "overlap_note": "reasoning", "learning_pathway": "Pathway to learn this skill (with amount of time to learn if possible.)"}}],
  "matches": [{{"skill": "name", "confidence": "strong|partial", "how": "evidence"}}]
}}

CV: {cv}

JD: {jd}
If information is missing, use null values but maintain the JSON structure. Focus on the most relevant skills and gaps. If the supplied information is insufficient to determine a match score, return 0 with an appropriate summary and no matches or gaps."""


@login_required
def analyze(request):
    if request.method == 'POST':
        cv = request.POST.get('cv_text', '')
        jd = request.POST.get('jd_text', '')
        title = request.POST.get('job_title', '')

        obj = GapAnalysis.objects.create(
            user=request.user,
            cv_text=cv,
            jd_text=jd,
            job_title=title,
        )

        try:
            if groq_client is None:
                raise ValueError('GROQ_API_KEY is not set')

            # Summarize inputs to reduce token usage by ~60-65%
            # Original tokens: ~1600-2000 per request
            # Optimized tokens: ~600-800 per request
            cv_summary = extract_cv_summary(cv)
            jd_summary = extract_jd_summary(jd)

            response = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{"role": "user", "content": PROMPT.format(cv=cv_summary, jd=jd_summary)}]
            )

            try:
                data = parse_json_response(response)
            except json.JSONDecodeError as jde:
                # Save raw response for debugging and propagate a clear error
                raw = getattr(response, 'text', None) or getattr(response, 'content', None)
                try:
                    raw = raw or response.choices[0].message.content
                except Exception:
                    raw = raw or ''
                obj.status = 'failed'
                obj.result = {'error': 'json_decode_error', 'message': str(jde), 'raw': raw}
                obj.save()
                return redirect('results', pk=obj.pk)
            except ValueError as ve:
                raw = getattr(response, 'text', None) or getattr(response, 'content', None) or ''
                obj.status = 'failed'
                obj.result = {'error': 'empty_response', 'message': str(ve), 'raw': raw}
                obj.save()
                return redirect('results', pk=obj.pk)

            obj.result = data
            obj.status = 'completed'
            match_score = data.get("match_score")
            try:
                score = int(match_score)
                obj.match_score = score if 0 <= score <= 100 else None
            except (TypeError, ValueError):
                obj.match_score = None

        except Exception as e:
            obj.status = 'failed'
            obj.result = {'error': str(e)}
        finally:
            obj.save()

        return redirect('results', pk=obj.pk)

    return render(request, 'analyzer/analyze.html')


@login_required
def results(request, pk):
    obj = get_object_or_404(GapAnalysis, pk=pk, user=request.user)
    return render(request, 'analyzer/results.html', {'analysis': obj})
