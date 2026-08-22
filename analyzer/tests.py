import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import GapAnalysis


SAMPLE_ANALYSES = [
    {
        'name': 'balanced_junior_data_analyst',
        'job_title': 'Junior Data Analyst',
        'cv_text': (
            'Alex Morgan\n'
            'Profile: Early-career analyst with 1.5 years '
            'of reporting experience.\n'
            'Skills: SQL, Excel, Tableau, basic Python, '
            'A/B testing, stakeholder communication.\n'
            'Experience: Built weekly dashboards, analyzed '
            'A/B tests, and presented findings.'
        ),
        'jd_text': (
            'Junior Data Analyst role. Requirements: 1+ year analytics, '
            'strong SQL/Excel, BI tools, stakeholder communication, '
            'A/B testing, plus Python and dbt/BigQuery '
            'as nice-to-have.'
        ),
        'expected_score': 88,
    },
    {
        'name': 'high_match_bi_analyst',
        'job_title': 'BI Analyst',
        'cv_text': (
            'Priya Shah\n'
            'Summary: BI Analyst with 3 years in SaaS reporting.\n'
            'Skills: advanced SQL, Power BI, Tableau, Python, '
            'dbt fundamentals.\n'
            'Experience: built recurring KPI dashboards and '
            'partnered with RevOps/Product.'
        ),
        'jd_text': (
            'BI Analyst for SaaS. Must have 2+ years analytics, '
            'strong SQL, Power BI or Tableau, KPI dashboards, '
            'and cross-functional communication. Preferred: Python, '
            'dbt, and subscription metrics.'
        ),
        'expected_score': 95,
    },
    {
        'name': 'low_match_ml_engineer',
        'job_title': 'Machine Learning Engineer',
        'cv_text': (
            'Jordan Lee\n'
            'Profile: Customer support specialist transitioning into tech.\n'
            'Skills: Zendesk, customer communication, basic Excel.\n'
            'Experience: support tickets, help-center documentation, '
            'spreadsheet tracking.'
        ),
        'jd_text': (
            'Machine Learning Engineer role requiring Python engineering, '
            'ML foundations, PyTorch/TensorFlow, deployment, '
            'SQL pipelines, and cloud experience.'
        ),
        'expected_score': 22,
    },
]


class _FakeResponse:
    def __init__(self, text):
        self.text = text


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeCompletionResponse:
    """Mock for Groq chat.completions.create() response"""
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _FakeClient:
    """Mock for Gemini client (legacy, kept for compatibility)"""
    class _Models:
        def __init__(self, text):
            self._text = text

        def generate_content(self, model, contents):
            return _FakeResponse(self._text)

    def __init__(self, text):
        self.models = self._Models(text)


class _FakeGroqClient:
    """Mock for Groq client"""
    class _Completions:
        def __init__(self, text):
            self._text = text

        def create(self, model, messages):
            return _FakeCompletionResponse(self._text)

    def __init__(self, text):
        self.chat = type('obj', (object,), {'completions': self._Completions(text)})()


def _fake_json_result(score, label):
    return json.dumps(
        {
            'match_score': score,
            'summary': f'{label} test summary',
            'gaps': [
                {
                    'skill': 'Example gap',
                    'severity': 'minor',
                    'jd_says': 'Needs additional tool familiarity',
                    'cv_says': None,
                    'overlap_note': 'Limited direct evidence in CV',
                    'learning': 'https://example.com/resource',
                }
            ],
            'matches': [
                {
                    'skill': 'SQL',
                    'confidence': 'strong',
                    'how': 'Prior analytics experience includes SQL usage',
                }
            ],
        }
    )


class AnalyzeViewTests(TestCase):
    def test_sample_payloads_can_be_reproduced(self):
        for sample in SAMPLE_ANALYSES:
            fake_text = _fake_json_result(
                sample['expected_score'],
                sample['name'],
            )
            with patch('analyzer.views.groq_client', _FakeGroqClient(fake_text)):
                response = self.client.post(
                    reverse('analyze'),
                    {
                        'job_title': sample['job_title'],
                        'cv_text': sample['cv_text'],
                        'jd_text': sample['jd_text'],
                    },
                    follow=True,
                )

            self.assertRedirects(response, reverse('analyze_results'))

            analysis = response.context['analysis']
            self.assertEqual(analysis.job_title, sample['job_title'])
            self.assertEqual(analysis.status, 'complete')
            self.assertEqual(analysis.match_score, sample['expected_score'])
            self.assertEqual(analysis.cv_text, sample['cv_text'])
            self.assertEqual(analysis.jd_text, sample['jd_text'])
            self.assertIn('summary', analysis.result)

    def test_analyze_results_redirects_when_session_is_empty(self):
        response = self.client.get(reverse('analyze_results'))
        self.assertRedirects(response, reverse('analyze'))

    def test_refresh_of_results_page_does_not_call_llm_again(self):
        sample = SAMPLE_ANALYSES[0]
        fake_text = _fake_json_result(sample['expected_score'], sample['name'])
        fake_client = _FakeGroqClient(fake_text)

        with patch('analyzer.views.groq_client', fake_client) as mock_client, \
                patch.object(mock_client.chat.completions, 'create', wraps=mock_client.chat.completions.create) as create_spy:
            self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample['job_title'],
                    'cv_text': sample['cv_text'],
                    'jd_text': sample['jd_text'],
                },
            )
            self.client.get(reverse('analyze_results'))
            self.client.get(reverse('analyze_results'))

        self.assertEqual(create_spy.call_count, 1)

    def test_malformed_llm_response_still_reaches_results_via_session(self):
        with patch('analyzer.views.groq_client', _FakeGroqClient('not valid json')):
            response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': 'Broken JSON case',
                    'cv_text': 'cv',
                    'jd_text': 'jd',
                },
                follow=True,
            )

        self.assertRedirects(response, reverse('analyze_results'))
        analysis = response.context['analysis']
        self.assertEqual(analysis.status, 'failed')
        self.assertEqual(analysis.result['error'], 'json_decode_error')
        self.assertFalse(GapAnalysis.objects.exists())


class SaveAnalysisViewTests(TestCase):
    def test_save_persists_the_session_backed_result_for_logged_in_user(self):
        user = User.objects.create_user(username='tester', password='pw12345')
        self.client.force_login(user)

        sample = SAMPLE_ANALYSES[0]
        fake_text = _fake_json_result(sample['expected_score'], sample['name'])
        with patch('analyzer.views.groq_client', _FakeGroqClient(fake_text)):
            self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample['job_title'],
                    'cv_text': sample['cv_text'],
                    'jd_text': sample['jd_text'],
                },
            )

        session_analysis = self.client.session['analysis']

        response = self.client.post(
            reverse('save_analysis'),
            {
                'job_title': session_analysis['job_title'],
                'cv_text': session_analysis['cv_text'],
                'jd_text': session_analysis['jd_text'],
                'result_json': json.dumps(session_analysis['result']),
                'match_score': session_analysis['match_score'],
            },
        )

        obj = GapAnalysis.objects.latest('id')
        self.assertRedirects(response, reverse('results', kwargs={'pk': obj.pk}))
        self.assertEqual(obj.user, user)
        self.assertEqual(obj.cv_text, sample['cv_text'])
        self.assertEqual(obj.jd_text, sample['jd_text'])
        self.assertEqual(obj.match_score, sample['expected_score'])
