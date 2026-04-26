import json
import os

from django.shortcuts import get_object_or_404, redirect, render
from dotenv import load_dotenv
from google import genai

from .models import GapAnalysis

load_dotenv()

API_KEY = os.getenv('GEMINI_API_KEY')
client = genai.Client(api_key=API_KEY) if API_KEY else None

PROMPT = """You are a precise technical recruiter. Return ONLY valid JSON.

Compare this CV against this job description and return:
{{
  "match_score": 0-100,
  "summary": "2 honest sentences",
  "gaps": [
    {{
      "skill": "name",
      "severity": "critical|moderate|minor",
      "jd_says": "exact requirement",
      "cv_says": "what CV has or null",
      "overlap_note": "reasoning",
      "learning": "one specific free resource URL"
    }}
  ],
  "matches": [
    {{"skill": "name", "confidence": "strong|partial", "how": "evidence"}}
  ]
}}

CV:
{cv}

Job Description:
{jd}"""


def _parse_json_response(text):
    cleaned = text.strip()
    if cleaned.startswith('```json'):
        cleaned = cleaned[len('```json'):].strip()
    if cleaned.startswith('```'):
        cleaned = cleaned[len('```'):].strip()
    if cleaned.endswith('```'):
        cleaned = cleaned[:-3].strip()
    return json.loads(cleaned)


def analyze(request):
    if request.method == 'POST':
        cv = request.POST.get('cv_text', '')
        jd = request.POST.get('jd_text', '')
        title = request.POST.get('job_title', '')

        obj = GapAnalysis.objects.create(
            cv_text=cv,
            jd_text=jd,
            job_title=title,
        )

        try:
            if client is None:
                raise ValueError('GEMINI_API_KEY is not set')

            response = client.models.generate_content(
                model='gemini-2.5-flash',
                contents=PROMPT.format(cv=cv, jd=jd),
            )
            data = _parse_json_response(response.text)

            obj.result = data
            obj.match_score = data.get('match_score')
            obj.status = 'complete'
        except Exception as e:
            obj.status = 'failed'
            obj.result = {'error': str(e)}
        finally:
            obj.save()

        return redirect('results', pk=obj.pk)

    return render(request, 'analyzer/analyze.html')


def results(request, pk):
    obj = get_object_or_404(GapAnalysis, pk=pk)
    return render(request, 'analyzer/results.html', {'analysis': obj})
