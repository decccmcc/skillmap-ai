import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from .helpers import extract_cv_summary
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

        def create(self, model, messages, **kwargs):
            return _FakeCompletionResponse(self._text)

    def __init__(self, text):
        self.chat = type('obj', (object,), {'completions': self._Completions(text)})()


def _token_from_redirect_url(url):
    """Pull the token out of a '/result/<token>/' redirect location."""
    return url.rstrip('/').rsplit('/', 1)[-1]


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

            self.assertEqual(response.redirect_chain[0][1], 302)
            self.assertTrue(response.redirect_chain[0][0].startswith('/result/'))

            analysis = response.context['analysis']
            self.assertEqual(analysis.job_title, sample['job_title'])
            self.assertEqual(analysis.status, 'complete')
            self.assertEqual(analysis.match_score, sample['expected_score'])
            self.assertEqual(analysis.cv_text, sample['cv_text'])
            self.assertEqual(analysis.jd_text, sample['jd_text'])
            self.assertIn('summary', analysis.result)

    def test_analyze_results_redirects_when_cache_is_empty(self):
        response = self.client.get(reverse('analyze_results', kwargs={'token': 'does-not-exist'}))
        self.assertRedirects(response, reverse('analyze'))

    def test_results_page_is_not_viewable_from_a_different_browser_session(self):
        sample = SAMPLE_ANALYSES[0]
        fake_text = _fake_json_result(sample['expected_score'], sample['name'])
        with patch('analyzer.views.groq_client', _FakeGroqClient(fake_text)):
            post_response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample['job_title'],
                    'cv_text': sample['cv_text'],
                    'jd_text': sample['jd_text'],
                },
            )

        other_browser = Client()
        response = other_browser.get(post_response.url)
        self.assertRedirects(response, reverse('analyze'))

    def test_refresh_of_results_page_does_not_call_llm_again(self):
        sample = SAMPLE_ANALYSES[0]
        fake_text = _fake_json_result(sample['expected_score'], sample['name'])
        fake_client = _FakeGroqClient(fake_text)

        with patch('analyzer.views.groq_client', fake_client) as mock_client, \
                patch.object(mock_client.chat.completions, 'create', wraps=mock_client.chat.completions.create) as create_spy:
            post_response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample['job_title'],
                    'cv_text': sample['cv_text'],
                    'jd_text': sample['jd_text'],
                },
            )
            results_url = post_response.url
            self.client.get(results_url)
            self.client.get(results_url)

        self.assertEqual(create_spy.call_count, 1)

    def test_malformed_llm_response_still_reaches_results_via_cache(self):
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

        self.assertEqual(response.redirect_chain[0][1], 302)
        analysis = response.context['analysis']
        self.assertEqual(analysis.status, 'failed')
        self.assertEqual(analysis.result['error'], 'json_decode_error')
        self.assertFalse(GapAnalysis.objects.exists())

    def test_oversized_input_is_rejected_without_calling_llm(self):
        from analyzer.views import MAX_INPUT_CHARS

        with patch('analyzer.views.groq_client', _FakeGroqClient('')) as mock_client, \
                patch.object(mock_client.chat.completions, 'create', wraps=mock_client.chat.completions.create) as create_spy:
            response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': 'Too long',
                    'cv_text': 'x' * (MAX_INPUT_CHARS + 1),
                    'jd_text': 'jd',
                },
                follow=True,
            )

        self.assertEqual(create_spy.call_count, 0)
        analysis = response.context['analysis']
        self.assertEqual(analysis.status, 'failed')
        self.assertEqual(analysis.result['error'], 'input_too_long')
        self.assertEqual(len(analysis.cv_text), MAX_INPUT_CHARS)

    def test_concurrent_submissions_do_not_overwrite_each_other(self):
        sample_a, sample_b = SAMPLE_ANALYSES[0], SAMPLE_ANALYSES[1]

        with patch('analyzer.views.groq_client', _FakeGroqClient(_fake_json_result(sample_a['expected_score'], sample_a['name']))):
            response_a = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample_a['job_title'],
                    'cv_text': sample_a['cv_text'],
                    'jd_text': sample_a['jd_text'],
                },
            )

        with patch('analyzer.views.groq_client', _FakeGroqClient(_fake_json_result(sample_b['expected_score'], sample_b['name']))):
            response_b = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample_b['job_title'],
                    'cv_text': sample_b['cv_text'],
                    'jd_text': sample_b['jd_text'],
                },
            )

        self.assertNotEqual(response_a.url, response_b.url)

        page_a = self.client.get(response_a.url)
        page_b = self.client.get(response_b.url)

        self.assertEqual(page_a.context['analysis'].job_title, sample_a['job_title'])
        self.assertEqual(page_a.context['analysis'].match_score, sample_a['expected_score'])
        self.assertEqual(page_b.context['analysis'].job_title, sample_b['job_title'])
        self.assertEqual(page_b.context['analysis'].match_score, sample_b['expected_score'])


class SaveAnalysisViewTests(TestCase):
    def test_save_persists_the_cache_backed_result_for_logged_in_user(self):
        user = User.objects.create_user(username='tester', password='pw12345')
        self.client.force_login(user)

        sample = SAMPLE_ANALYSES[0]
        fake_text = _fake_json_result(sample['expected_score'], sample['name'])
        with patch('analyzer.views.groq_client', _FakeGroqClient(fake_text)):
            post_response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample['job_title'],
                    'cv_text': sample['cv_text'],
                    'jd_text': sample['jd_text'],
                },
            )

        token = _token_from_redirect_url(post_response.url)
        cached_analysis = cache.get(f'analysis:{token}')

        response = self.client.post(
            reverse('save_analysis'),
            {
                'job_title': cached_analysis['job_title'],
                'cv_text': cached_analysis['cv_text'],
                'jd_text': cached_analysis['jd_text'],
                'result_json': json.dumps(cached_analysis['result']),
                'match_score': cached_analysis['match_score'],
            },
        )

        obj = GapAnalysis.objects.latest('id')
        self.assertRedirects(response, reverse('results', kwargs={'pk': obj.pk}))
        self.assertEqual(obj.user, user)
        self.assertEqual(obj.cv_text, sample['cv_text'])
        self.assertEqual(obj.jd_text, sample['jd_text'])
        self.assertEqual(obj.match_score, sample['expected_score'])


def _extraction_report(cv, extracted, missing):
    """Show the input beside what the model would actually receive.

    Everything the extractor drops is invisible to the analysis, so a failure
    here is only useful if it shows what got through.
    """
    lines = cv.strip().split('\n')
    kept = round(100 * len(extracted) / len(cv)) if cv else 0
    numbered = '\n'.join(f'  {i:>2} | {line}' for i, line in enumerate(lines, 1))
    dropped = '\n'.join(f'  - {fragment!r}' for fragment in missing)
    return (
        f'\n\nThe CV extractor dropped content the model needs.\n'
        f"{'=' * 72}\n"
        f'INPUT ({len(lines)} lines, {len(cv)} chars)\n'
        f'{numbered}\n'
        f"{'-' * 72}\n"
        f'SENT TO THE MODEL ({len(extracted)} chars, {kept}% of input)\n'
        f"  {extracted or '(nothing survived)'}\n"
        f"{'-' * 72}\n"
        f'MISSING ({len(missing)})\n'
        f'{dropped}\n'
        f"{'=' * 72}"
    )


class ExtractCvSummaryTests(SimpleTestCase):
    """`extract_cv_summary` trims the CV before the model call, so anything it
    drops can never be matched against the JD. These pin what has to survive."""

    def assertSurvives(self, cv, *fragments):
        extracted = extract_cv_summary(cv)
        missing = [f for f in fragments if f.lower() not in extracted.lower()]
        if missing:
            self.fail(_extraction_report(cv, extracted, missing))
        return extracted

    def test_prose_sentence_is_not_mistaken_for_a_section_header(self):
        """A sentence that mentions 'experience' is content, not a header."""
        cv = (
            'Jane Doe\n'
            'Senior Data Analyst with 5 years of experience building dashboards.\n'
            'Cut reporting time by 40%.'
        )
        self.assertSurvives(cv, '5 years', 'Senior Data Analyst')

    def test_words_merely_containing_a_header_pattern_survive(self):
        """'framework' and 'network' contain 'work' but are not headers."""
        cv = (
            'Jane Doe\n'
            'Built reporting frameworks used by 200+ staff.\n'
            'Designed network monitoring dashboards.\n'
            'Worked with stakeholders across three business units.'
        )
        self.assertSurvives(cv, 'frameworks', 'network', 'stakeholders')

    def test_skip_patterns_do_not_match_inside_longer_words(self):
        """'applying' contains 'apply', but is not application boilerplate."""
        cv = (
            'Jane Doe\n'
            'Applying machine learning to demand forecasting.\n'
            'Owned the churn model end to end.'
        )
        self.assertSurvives(cv, 'machine learning')

    def test_a_cv_without_section_headers_keeps_more_than_six_lines(self):
        """Unsectioned CVs fall in the default bucket, which is capped short."""
        cv = (
            'Reduced monthly close from 10 days to 4.\n'
            'Automated the weekly KPI pack in Python.\n'
            'Migrated legacy reports to Power BI.\n'
            'Introduced dbt tests across 40 models.\n'
            'Cut cloud spend by 18% through query tuning.\n'
            'Mentored two junior analysts.\n'
            'Presented quarterly results to the exec team.\n'
            'Owned the customer churn model end to end.'
        )
        self.assertSurvives(cv, 'quarterly results', 'churn model')

    def test_real_section_headers_still_route_their_contents(self):
        """The behaviour the extractor was written for must keep working."""
        cv = (
            'PROFILE\n'
            'Analyst delivering commercial insight.\n'
            'SKILLS\n'
            'SQL\n'
            'Python\n'
            'Tableau'
        )
        extracted = self.assertSurvives(cv, 'SQL', 'Python', 'Tableau')
        self.assertIn('Skills:', extracted)
